"""O filtro de saída das ferramentas no portão: o resultado grande de uma ferramenta (um log de teste, um `cat` de arquivo
enorme, um `git log`) vai ao modelo com o começo, o fim e um resumo do meio, em vez de inteiro.

A saída de uma ferramenta entra na conversa e vai de novo em todo turno seguinte (do cache, mas vai). No benchmark de
mecanismos, os resultados acima de 10K tokens eram poucos e pesavam muito; o corte é o do RTK e do SWE-agent (a janela
com começo e fim): o erro de um teste costuma estar no fim, e o comando e o contexto, no começo.

    LIMITE_CHARS  acima disto (10K tokens a 3,5 caracteres) o resultado é cortado
    CABECA/CAUDA  40% do limite do começo e 40% do fim, em linhas inteiras
    o meio        uma nota com as linhas que saíram e até MEIO_LINHAS linhas do meio com cara de erro

Determinístico: o mesmo resultado vira sempre o mesmo texto, então a conversa reenviada em cada turno continua igual e o
prefixo do cache não quebra. Só mexe nos resultados de ferramenta (Anthropic tool_result, OpenAI role "tool" e
function_call_output da Responses API); o resto do corpo passa como veio. Só os jobs ligados aqui (ligar, pelo mecanismo
"filtro_saida" do passo, sandbox.py) são filtrados; o portão conta o que cortou em cada um (desligar devolve a conta).
"""

from __future__ import annotations

import json
import re
import threading

LIMITE_CHARS = 35_000
CABECA = 0.4
CAUDA = 0.4
MEIO_LINHAS = 20
MEIO_LARGURA = 200
_ERRO = re.compile(r"error|erro|fail|falh|exception|traceback|assert|panic|fatal|warn", re.I)

_lock = threading.Lock()
_jobs: dict[int, dict[str, int]] = {}
_refs: dict[int, int] = {}


def ligar(job_id: int) -> None:
    with _lock:
        _refs[job_id] = _refs.get(job_id, 0) + 1
        _jobs.setdefault(job_id, {"corpos": 0, "cortes": 0, "chars_antes": 0, "chars_depois": 0})


def ligado(job_id: int | None) -> bool:
    with _lock:
        return job_id in _jobs


def desligar(job_id: int) -> dict[str, int]:
    """A conta do job até aqui; o job sai do filtro quando o último passo dele que o ligou termina."""
    with _lock:
        conta = dict(_jobs.get(job_id) or {})
        _refs[job_id] = _refs.get(job_id, 1) - 1
        if _refs[job_id] <= 0:
            _refs.pop(job_id, None)
            _jobs.pop(job_id, None)
        return conta


def cortar(texto: str, limite: int = LIMITE_CHARS) -> str | None:
    """O texto cortado, ou None quando ele cabe."""
    if len(texto) <= limite:
        return None
    linhas = texto.splitlines(keepends=True)
    cabeca, n = [], 0
    for ln in linhas:
        if n + len(ln) > limite * CABECA:
            break
        cabeca.append(ln)
        n += len(ln)
    cauda, n = [], 0
    for ln in reversed(linhas[len(cabeca):]):
        if n + len(ln) > limite * CAUDA:
            break
        cauda.append(ln)
        n += len(ln)
    cauda.reverse()
    if not cabeca and not cauda:  # uma linha só, enorme
        a, b = int(limite * CABECA), int(limite * CAUDA)
        return f"{texto[:a]}\n[vvbuilder: {len(texto) - a - b} caracteres do meio cortados]\n{texto[-b:]}"
    meio = linhas[len(cabeca):len(linhas) - len(cauda)]
    erros = [ln.rstrip()[:MEIO_LARGURA] for ln in meio if _ERRO.search(ln)][:MEIO_LINHAS]
    nota = f"\n[vvbuilder: {len(meio)} linhas do meio cortadas ({sum(map(len, meio))} caracteres)"
    nota += ("; as com cara de erro:]\n" + "\n".join(erros) + "\n[fim do meio]\n") if erros else "]\n"
    return "".join(cabeca) + nota + "".join(cauda)


def _texto(c, conta: dict) -> object:
    """O conteúdo de um resultado (texto, ou lista de partes {type: text}) com as partes grandes cortadas."""
    if isinstance(c, str):
        novo = cortar(c)
        if novo is None:
            return c
        conta["cortes"] += 1
        conta["chars_antes"] += len(c)
        conta["chars_depois"] += len(novo)
        return novo
    if isinstance(c, list):
        return [{**p, "text": _texto(p["text"], conta)} if isinstance(p, dict) and isinstance(p.get("text"), str) else p for p in c]
    return c


def filtrar_dados(data: dict) -> dict[str, int]:
    """Corta, no lugar, os resultados de ferramenta do corpo de uma chamada. Devolve a conta."""
    conta = {"cortes": 0, "chars_antes": 0, "chars_depois": 0}
    for m in data.get("messages") or []:
        if not isinstance(m, dict):
            continue
        if m.get("role") == "tool" and "content" in m:  # OpenAI chat
            m["content"] = _texto(m["content"], conta)
        elif isinstance(m.get("content"), list):  # Anthropic: tool_result dentro da mensagem do usuário
            for b in m["content"]:
                if isinstance(b, dict) and b.get("type") == "tool_result" and "content" in b:
                    b["content"] = _texto(b["content"], conta)
    entrada = data.get("input")
    for it in entrada if isinstance(entrada, list) else []:  # OpenAI Responses
        if isinstance(it, dict) and it.get("type") == "function_call_output" and "output" in it:
            it["output"] = _texto(it["output"], conta)
    return conta


def filtrar(corpo: bytes) -> tuple[bytes, dict[str, int]]:
    """O corpo com os resultados grandes cortados (o mesmo corpo, intacto, quando nada passa do limite ou não é JSON)."""
    vazio = {"cortes": 0, "chars_antes": 0, "chars_depois": 0}
    if len(corpo) <= LIMITE_CHARS:
        return corpo, vazio
    try:
        data = json.loads(corpo)
    except ValueError:
        return corpo, vazio
    if not isinstance(data, dict):
        return corpo, vazio
    conta = filtrar_dados(data)
    if not conta["cortes"]:
        return corpo, conta
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), conta


def aplicar(job_id: int, corpo: bytes) -> bytes:
    """O portão chama em cada chamada de um job ligado: filtra e soma a conta do job."""
    novo, conta = filtrar(corpo)
    with _lock:
        total = _jobs.get(job_id)
        if total is not None:
            total["corpos"] += 1
            for k in ("cortes", "chars_antes", "chars_depois"):
                total[k] += conta[k]
    return novo

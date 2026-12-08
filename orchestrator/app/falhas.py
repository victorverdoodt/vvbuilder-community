"""A falha dos gates que vai para o Fixer, enxuta: só o que ajuda a corrigir.

A saída crua de um gate é o começo e o fim do terminal (worker/steps.py guarda 4000 caracteres e a inteira em
.vvbuilder/gates/<gate>.log, no repositório do job), com cores, barras de
progresso, testes que passaram, avisos do npm e pilhas inteiras dentro de node_modules. O relatório do VVPost vinha
como o JSON inteiro, com os cenários que passaram. Aqui fica:

    saída     sem cor nem progresso, sem as linhas de teste que passou, com a pilha das bibliotecas resumida numa linha
              e as linhas repetidas contadas; corta no meio (a causa costuma estar no começo e o resumo no fim)
    contrato  um item por cenário ou nó de fluxo que falhou: requisição, status, asserções e um trecho do corpo

O Fixer recebe menos tokens e a mesma informação; o painel continua com a saída inteira do gate.
"""

import json
import re
from typing import Any

# Teto por gate e do texto todo (caracteres). A saída do worker já vem com no máximo 4000.
GATE_MAX = 3000
TOTAL_MAX = 8000
# Cenários do contrato listados, e o trecho do corpo de cada um.
CONTRACT_MAX = 12
# Linhas do índice do log (worker passo_gates.indice_log) que vão ao Fixer.
INDICE_MAX = 30
BODY_MAX = 300
MORTO = (-9, 137)
MORTO_NOTA = ("(o processo foi morto pelo tempo, não reprovado: se os testes passaram, algo ficou aberto e impediu a saída, "
              "como um servidor, um processo filho, um timer ou uma conexão. Feche no fim do teste que o abriu, com "
              "finally ou t.after, em vez de mudar o código que o teste confere. kill() no processo que o teste abriu mata "
              "só ele: o servidor que um npm run sobe é neto e segue vivo. Suba com detached e mate o grupo "
              "(process.kill(-pid)), esperando a saída. O caso: o job 648 matava só o npm, o vite seguia na porta e "
              "o node --test nunca saiu.)")

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")
# Linhas de teste que passou nos executores comuns (node:test, vitest, jest, pytest, dotnet, go) e ruído de instalação.
_PASSED = re.compile(r"^\s*(✓|✔|√|ok \d|PASS\b|Passed\b|passed\b.*\d+ms|--- PASS|=== RUN|.*\bPASSED\b\s*(\[\s*\d+%\])?$)")
_NOISE = re.compile(r"^\s*(npm (warn|notice)|yarn warn|Progress:|Downloading|Resolving|\[#+\.*\]|\.+$)", re.I)
# Quadro da pilha que não é do repositório: bibliotecas e o próprio runtime.
_LIB_FRAME = re.compile(r"^\s*at .*(node_modules/|\(node:|\(internal/)|^\s*at System\.|^\s*File \".*(site-packages|/lib/python)")


def lean_output(text: str, limit: int = GATE_MAX) -> str:
    lines: list[str] = []
    lib = 0
    for raw in _ANSI.sub("", text or "").splitlines():
        line = raw.rsplit("\r", 1)[-1].rstrip()  # barra de progresso: vale o último quadro da linha
        if _LIB_FRAME.match(line):
            lib += 1
            continue
        if lib:
            lines.append(f"    ({lib} linha(s) de pilha das bibliotecas)")
            lib = 0
        if not line.strip() or _PASSED.match(line) or _NOISE.match(line):
            continue
        lines.append(line)
    if lib:
        lines.append(f"    ({lib} linha(s) de pilha das bibliotecas)")
    out: list[str] = []
    repeat = 0
    for line in lines:
        if out and line == out[-1]:
            repeat += 1
            continue
        if repeat:
            out.append(f"    (a linha acima mais {repeat} vez(es))")
            repeat = 0
        out.append(line)
    if repeat:
        out.append(f"    (a linha acima mais {repeat} vez(es))")
    text = "\n".join(out)
    if len(text) <= limit:
        return text
    # O começo (o primeiro erro, a causa) e o fim (o resumo do executor), em linhas inteiras.
    head = text[: limit // 3].rsplit("\n", 1)[0]
    tail = text[-(limit - len(head) - 60):]
    tail = tail[tail.find("\n") + 1:] if "\n" in tail else tail
    gone = text.count("\n") - head.count("\n") - tail.count("\n") - 1
    return f"{head}\n    (… {max(gone, 1)} linha(s) cortada(s) …)\n{tail}"


# O runner do VVPost codifica os pathParams: o "%" do valor sai "%25" na URL, e o servidor recebe o texto "%E0", não o
# byte. Na R15 (job 509), o Fixer trocou o valor três vezes atrás de um 400 que nenhum pathParam manda; o caminho cru vai
# no "rawPathParams" do cenário (vvpost-community #149) ou no path do endpoint.
_DUPLO = re.compile(r"%25[0-9A-Fa-f]{2}")
DUPLO_NOTA = ("  (o runner codificou o \"%\" do pathParam como %25: o servidor recebe o texto, não o byte. Para mandar o "
              "valor cru, liste o parâmetro em \"rawPathParams\" no cenário, ou escreva o caminho no path do endpoint)")


def _request(r: dict) -> str:
    req = r.get("request") or {}
    status = f" → {r['status']}" if r.get("status") is not None else ""
    return f"{req.get('method', '?')} {req.get('url', '?')}{status}" if req else ""


def _duplo(r: dict) -> bool:
    return bool(_DUPLO.search(str((r.get("request") or {}).get("url") or "")))


def _scenario(connector: str, r: dict) -> str | None:
    if r.get("outcome") not in ("failed", "error"):
        return None
    env = f" [{r['environmentId']}]" if r.get("environmentId") else ""
    head = f"- {connector}/{r.get('endpointId', '?')} › {r.get('scenarioId', '?')}{env}: {_request(r)}"
    if r.get("outcome") == "error":
        e = r.get("error") or {}
        return f"{head}\n  erro {e.get('code', '')}: {e.get('message', '')}".rstrip()
    lines = [head] + [f"  {a.get('target')} {a.get('operator')}: {a.get('message')}" for a in r.get("assertions") or [] if not a.get("passed")]
    if _duplo(r):
        lines.append(DUPLO_NOTA)
    if r.get("bodyPreview"):
        lines.append("  corpo: " + str(r["bodyPreview"])[:BODY_MAX].replace("\n", " "))
    return "\n".join(lines)


def _node(flow: str, env: str, n: dict) -> str | None:
    if n.get("status") != "error":
        return None
    e = n.get("error") or {}
    req = n.get("request") or {}
    where = f" ({req.get('method')} {req.get('url')})" if req else ""
    return f"- fluxo {flow}{f' [{env}]' if env else ''} › {n.get('name', '?')}{where}: {e.get('code', '')}: {e.get('message', '')}"


def contract_failures(report: dict) -> str:
    """Os cenários e nós de fluxo que falharam no relatório do `vvpost run --json`. Vazio se o formato não for esse."""
    items: list[str] = []
    for s in report.get("scenarios") or []:
        connector = s.get("connectorId", "?")
        if s.get("error"):
            items.append(f"- {connector}: {s['error']}")
        items += [x for r in s.get("results") or [] if (x := _scenario(connector, r))]
    for f in report.get("flows") or []:
        rep = f.get("report") or {}
        flow, env = rep.get("flowId", "?"), f.get("environmentId", "")
        if rep.get("error"):
            items.append(f"- fluxo {flow}: {rep['error']}")
        items += [x for n in rep.get("results") or [] if (x := _node(flow, env, n))]
    for i in report.get("issues") or []:
        items.append(f"- arquivo ignorado {i.get('file') or i.get('path') or ''}: {i.get('message') or i.get('error') or i}")
    if len(items) > CONTRACT_MAX:
        items = items[:CONTRACT_MAX] + [f"- e mais {len(items) - CONTRACT_MAX} falha(s) no relatório"]
    return "\n".join(items)


def gate_text(name: str, g: dict[str, Any]) -> str:
    parts = []
    if g.get("exitCode") not in (None, 0):
        parts.append(f"(saiu com código {g['exitCode']})")
    if g.get("exitCode") in MORTO or any(isinstance(v, dict) and v.get("exitCode") in MORTO for v in (g.get("grupos") or {}).values()):
        parts.append(MORTO_NOTA)
    if g.get("failed"):  # gates que já listam o que falhou (as capturas de tela, por exemplo)
        parts.append("Falharam: " + ", ".join(map(str, g["failed"])))
    # O índice do log vai antes do trecho da saída: é a parte mais densa, e o corte de TOTAL_MAX é pelo fim.
    indice = [str(x) for x in (g.get("indice") or [])][:INDICE_MAX] if g.get("log") else []
    if indice:
        parts.append(f"(a saída inteira do gate está em {g['log']}, no repositório; as linhas com cara de falha, pelo número, "
                     "para ler só o trecho com sed -n:)\n" + "\n".join(indice))
    output = lean_output(g.get("output") or "")
    if output:
        parts.append(output)
    if g.get("log") and not indice:
        parts.append(f"(a saída inteira do gate está em {g['log']}, no repositório)")
    report = g.get("report")
    if report:
        failures = contract_failures(report) if isinstance(report, dict) else ""
        parts.append("Cenários do VVPost que falharam:\n" + failures if failures
                     else "Relatório do VVPost:\n" + json.dumps(report, ensure_ascii=False)[:GATE_MAX])
    return f"### {name}\n" + ("\n".join(parts) or "(sem detalhes)")


def failures_text(gates_result: dict) -> str:
    parts = [gate_text(name, g) for name, g in (gates_result.get("gates") or {}).items() if not g.get("ok")]
    text = "\n\n".join(parts)
    if len(text) > TOTAL_MAX:
        text = text[:TOTAL_MAX].rsplit("\n", 1)[0] + "\n(mais falhas cortadas pelo limite de tamanho)"
    return text or "(sem detalhes)"

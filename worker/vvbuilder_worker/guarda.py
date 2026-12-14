"""Guarda contra o agente que anda em círculo: a mesma chamada de ferramenta, o mesmo erro ou o mesmo arquivo editado de
novo e de novo, gastando turnos sem avançar.

A ideia é a do SpiralState do TokenEconomizer (Microsoft Research): um envelope aprendido das execuções que terminaram
bem e um portão de graça, sem modelo, que só dispara fora dele. Aqui:

    medir    o que a execução fez até agora (metricas): a chamada mais repetida, o erro mais repetido, o arquivo mais
             editado (pela ferramenta de edição ou pelo shell: sed -i, > arquivo, tee) e quantas edições foram pelo shell.
    envelope o maior valor de cada medida nas execuções do mesmo repositório e passo cujo job foi entregue (o
             orquestrador manda no passo, mecanismos.envelope); sem histórico, os limites padrão.
    portão   uma medida passou do envelope com folga e do limite padrão: a CLI para (stop do util.run) e o worker
             retoma a sessão uma vez com uma nota que só repete o que o próprio agente fez (nota). Na segunda vez, deixa
             seguir: o teto de turnos do passo é a última barreira.

O juiz pago do TokenEconomizer (um modelo que decide se a espiral é real) não existe aqui: o portão de graça erra para
o lado de deixar seguir.
"""

from __future__ import annotations

import json
import re
from collections import Counter

from . import fatos

# Limites padrão, sem histórico do repositório; com histórico, o envelope mais a folga, o que for maior.
REPETE = 4
ERRO = 4
ARQUIVO = 10
FOLGA = {"repeticoes": 2, "erros": 2, "edicoes_arquivo": 3}
BASE = {"repeticoes": REPETE, "erros": ERRO, "edicoes_arquivo": ARQUIVO}
# No modo gancho (ganchos.py, guarda_gancho): quantas notas a guarda entrega pelo PreToolUse numa execução.
GANCHO_VEZES = 2

EDICAO = {"Edit", "Write", "MultiEdit", "NotebookEdit", "edit", "write", "patch", "replace", "write_file"}
SHELL_ESCRITA = (re.compile(r"\bsed\s+-i\S*\s+(?:(?:-e\s+)?(?:'[^']*'|\"[^\"]*\"|\S+)\s+)+?([\w./@-]+\.\w+)\s*$"),
                 re.compile(r"(?<![0-9&])>>?\s*([\w./@-]+\.\w+)"),
                 re.compile(r"\btee\s+(?:-a\s+)?([\w./@-]+\.\w+)"))


def _arquivo(name: str, raw) -> str | None:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        m = re.search(r'"(?:file_path|filePath|path|notebook_path)"\s*:\s*"([^"]+)"', str(raw))
        return m.group(1) if m else None
    if isinstance(value, dict):
        for k in ("file_path", "filePath", "path", "notebook_path"):
            if isinstance(value.get(k), str):
                return value[k]
    return None


def _escritas_shell(comando: str) -> list[str]:
    achados = []
    for seg in re.split(r"&&|\|\||;", comando):
        for rx in SHELL_ESCRITA:
            for m in rx.finditer(seg):
                if not m.group(1).startswith("/dev/"):
                    achados.append(m.group(1))
    return achados


def _assinatura_erro(text: str) -> str:
    return re.sub(r"\d+", "#", " ".join(str(text).split()))[:160]


def _chamada(e: dict) -> str:
    name = str(e.get("name") or "?")
    if name in fatos.SHELL:
        return f"{name}:{' '.join(fatos._comando(e.get('input') or '').split())}"
    return f"{name}:{e.get('input')}"


def metricas(events: list[dict]) -> dict:
    """O que a execução fez, medido nos eventos do stream (observe.py). Os nomes vão para o registro da execução."""
    usos = [e for e in events if e.get("kind") == "tool_use" and not e.get("parent")]
    chamadas = Counter(_chamada(e) for e in usos)
    erros = Counter(_assinatura_erro(e.get("output") or "") for e in events if e.get("kind") == "tool_result" and e.get("error") and not e.get("parent"))
    arquivos: Counter = Counter()
    shell = 0
    for e in usos:
        name = str(e.get("name") or "")
        if name in EDICAO and (path := _arquivo(name, e.get("input"))):
            arquivos[path] += 1
        elif name in fatos.SHELL:
            escritos = _escritas_shell(fatos._comando(e.get("input") or ""))
            shell += len(escritos)
            arquivos.update(escritos)
    top = lambda c: c.most_common(1)[0] if c else ("", 0)  # noqa: E731
    return {"chamadas": len(usos), "repeticoes": top(chamadas)[1], "erros": top(erros)[1], "edicoes_arquivo": top(arquivos)[1],
            "edicoes_shell": shell, "_chamada": top(chamadas)[0], "_arquivo": top(arquivos)[0]}


def limites(envelope: dict | None) -> dict:
    env = envelope or {}
    return {k: max(BASE[k], int(env.get(k) or 0) + FOLGA[k]) for k in BASE}


def _descreve(chamada: str) -> str:
    name, _, resto = chamada.partition(":")
    if name in fatos.SHELL:
        achado = fatos._segmento(resto)
        return f"rodou `{fatos.forma(achado[1] if achado else resto)[:80]}`"
    return f"chamou `{name}` com os mesmos argumentos"


class Guarda:
    """O portão de uma execução: check() é o stop do util.run."""

    def __init__(self, stream, envelope: dict | None, arquivo: str | None = None) -> None:
        self.stream = stream
        self.limites = limites(envelope)
        # Modo gancho: a nota vai para o arquivo que o PreToolUse lê (ganchos.guarda), e a CLI não para.
        self.arquivo = arquivo
        self.entregas = 0
        self.motivo: str | None = None
        self.nota: str | None = None
        self._vistos = -1
        self.session: str | None = None  # a sessão da execução parada, para a retomada (agents.run_agent)

    def check(self) -> str | None:
        # O util.run confere a cada 0,2 s: só mede de novo quando chegou evento.
        if self.motivo or len(self.stream.events) == self._vistos:
            return self.motivo
        self._vistos = len(self.stream.events)
        m = metricas(self.stream.events)
        if m["repeticoes"] >= self.limites["repeticoes"]:
            feito = f"{_descreve(m['_chamada'])} {m['repeticoes']} vezes"
        elif m["erros"] >= self.limites["erros"]:
            feito = f"recebeu o mesmo erro {m['erros']} vezes"
        elif m["edicoes_arquivo"] >= self.limites["edicoes_arquivo"]:
            feito = f"editou `{m['_arquivo'][-120:]}` {m['edicoes_arquivo']} vezes"
        else:
            return None
        if self.arquivo:
            return self._ao_gancho(feito, m)
        self.motivo = f"espiral: o agente {feito}"
        self.nota = nota(feito)
        return self.motivo

    def _ao_gancho(self, feito: str, m: dict) -> None:
        """Grava a nota para o gancho negar a próxima chamada, e sobe o portão acima do que já foi medido (a mesma espiral
        não dispara de novo a cada evento). Depois de GANCHO_VEZES notas, só o teto de turnos."""
        if self.entregas >= GANCHO_VEZES:
            return None
        self.entregas += 1
        self.limites = {k: max(v, int(m[k]) + FOLGA[k]) for k, v in self.limites.items()}
        with open(self.arquivo, "w") as f:  # type: ignore[arg-type]
            json.dump({"motivo": f"espiral: o agente {feito}", "nota": nota_gancho(feito)}, f)
        return None


def nota_gancho(feito: str) -> str:
    """O motivo da recusa da ferramenta no modo gancho: o mesmo pedido da nota, dentro do turno."""
    return ("A esteira recusou esta chamada porque você " + feito + " sem avançar. Antes da próxima ação, releia o que "
            "já tentou e mude a abordagem: outro comando, outro arquivo, ou ler o código em volta do erro. Se não há como "
            "avançar, termine e explique o que impede.")


def nota(feito: str) -> str:
    """O que vai na retomada: só o que o próprio agente fez, sem saída de comando nem palpite sobre a causa."""
    return ("\n\n## Pausa da esteira\n\nA esteira parou esta execução porque você " + feito + " sem avançar. "
            "Antes da próxima ação, releia o que já tentou e mude a abordagem: outro comando, outro arquivo, ou ler o "
            "código em volta do erro. Se não há como avançar, termine e explique o que impede.\n")

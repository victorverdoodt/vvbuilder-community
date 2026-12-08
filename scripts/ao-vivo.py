#!/usr/bin/env python3
"""A esteira do VVBuilder ao vivo no terminal: o mesmo retrato do painel (GET /api/ao-vivo/stream, orchestrator/app/
ao_vivo.py) desenhado em ANSI, com o passo que roda, o laço de correção e o log da sessão. Só biblioteca padrão.

    python3 scripts/ao-vivo.py                         segue o job que roda no orquestrador local
    python3 scripts/ao-vivo.py --job 42 --url https://builder.exemplo.com

VVBUILDER_URL troca o endereço padrão; NO_COLOR tira as cores. Ctrl+C sai.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.request
from datetime import datetime

LINHA = ["plan", "code", "gates", "evidence", "critique", "score", "review", "deliver", "release", "production"]
MARCA = {"pendente": "○", "fila": "◌", "rodando": "◐", "ok": "✓", "falhou": "✗", "aguardando": "⏸", "pulado": "–"}
COR = {"pendente": 244, "fila": 75, "rodando": 44, "ok": 78, "falhou": 203, "aguardando": 179, "pulado": 240}
GIRO = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
SITUACAO = {"queued": "na fila", "running": "rodando", "awaiting_approval": "aguardando aprovação", "awaiting_production": "aguardando produção",
            "paused": "pausado", "delivered": "entregue", "released": "em produção", "rejected": "recusado", "failed": "falhou",
            "gates_failed": "gates falharam", "release_failed": "deploy falhou", "release_rejected": "produção recusada", "cancelled": "cancelado",
            "budget_exceeded": "teto de gasto"}
SEM_COR = bool(os.environ.get("NO_COLOR"))
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def c(texto: str, cor: int | None, negrito: bool = False) -> str:
    if SEM_COR or cor is None:
        return texto
    return f"\x1b[{'1;' if negrito else ''}38;5;{cor}m{texto}\x1b[0m"


def relogio(s: int) -> str:
    return f"{s // 60}:{s % 60:02d}" if s < 3600 else f"{s // 3600} h {s % 3600 // 60:02d}"


def desde(inicio: str | None) -> int:
    try:
        return max(0, int(time.time() - datetime.fromisoformat(inicio).timestamp())) if inicio else 0
    except ValueError:
        return 0


def tempo(n: dict, ativo: bool) -> str:
    """O tempo da etapa: as rodadas que terminaram (duracao_s) mais a que corre agora, desde o inicio dela."""
    if ativo and n.get("status") in ("rodando", "fila", "aguardando") and n.get("inicio"):
        return relogio((n.get("duracao_s") or 0) + desde(n["inicio"]))
    return relogio(n["duracao_s"]) if n.get("duracao_s") is not None else ""


def visivel(texto: str) -> int:
    return len(ANSI.sub("", texto))


def corta(texto: str, n: int) -> str:
    texto = " ".join(str(texto).split())
    return texto if len(texto) <= n else texto[: max(0, n - 1)] + "…"


def quadro(estado: dict | None, log: list[dict], t: float, largura: int = 100, conectado: bool = True, comando: str = "--seguir") -> list[str]:
    """As linhas da tela no instante t (segundos): o retrato do stream vira a esteira em pé, com a animação do passo ativo."""
    out = []
    f = (estado or {}).get("fluxo") or {}
    j = f.get("job") or {}
    vivo = c("● ao vivo", 78) if conectado else c("● reconectando", 203)
    titulo = f"#{j['id']} {j.get('title', '')} · {j.get('repo', '')} · {j.get('agent', '')}" if j else "nenhum job ainda"
    if j.get("score") is not None:
        titulo += f" · score {j['score']}"
    if j.get("created_at"):
        fim = time.time() if j.get("status") in ("queued", "running", "awaiting_approval", "awaiting_production", "paused") else datetime.fromisoformat(j["updated_at"]).timestamp()
        titulo += f" · {relogio(max(0, int(fim - datetime.fromisoformat(j['created_at']).timestamp())))} no total"
    out.append(f" {c('ESTEIRA AO VIVO', 141, True)}  {corta(titulo, largura - 32)}  {vivo}")
    out.append(c(" " + "─" * (largura - 2), 238))
    nos = {n["id"]: n for n in f.get("nos") or []}
    ativo, trilha = f.get("ativo"), f.get("trilha") or []
    ultima = (trilha[-2], trilha[-1]) if len(trilha) > 1 and ativo == trilha[-1] else None
    feitas = {(a, b) for a, b in zip(trilha, trilha[1:])}
    quadro_n = int(t * 10)

    def no(n_id: str) -> str:
        n = nos.get(n_id) or {"status": "pendente", "nome": n_id}
        st = n["status"]
        marca = GIRO[quadro_n % len(GIRO)] if n_id == ativo and st == "rodando" else MARCA.get(st, "?")
        det = n.get("detalhe") or {"pendente": "pendente", "fila": "na fila", "rodando": "rodando", "ok": "ok", "falhou": "falhou",
                                   "aguardando": "aguardando", "pulado": "pulado"}.get(st, st)
        if tempo(n, n_id == ativo):
            det += " · " + tempo(n, n_id == ativo)
        if n_id == ativo and st == "rodando":
            pos = int((1 - abs((t * 0.8) % 2 - 1)) * 7)
            det += "  " + c("▰" * pos + "▱" + "▱" * (7 - pos), 44)
        nome = c(f"{marca} {n.get('nome', n_id):<11}", COR.get(st), n_id == ativo)
        return f"{nome} {c(det, 250 if n_id == ativo else 244)}"

    def conector(a: str, b: str) -> str:
        if ultima == (a, b):
            return c("●" if quadro_n % 4 < 2 else "┊", 179 if (nos.get(b) or {}).get("status") == "aguardando" else 44)
        return c("│", 78 if (a, b) in feitas else 238)

    linha_nos = ["external"] if "external" in nos else LINHA  # a rodada externa tem um nó só
    for i, n_id in enumerate(linha_nos):
        if i:
            out.append("   " + conector(linha_nos[i - 1], n_id))
        linha = "   " + no(n_id)
        if n_id == "gates":
            # O laço de correção ao lado dos gates: a seta anda para o Fixer ou volta dele.
            ida, volta, bloq = ultima == ("gates", "fix"), ultima == ("fix", "gates"), ultima == ("critique", "fix")
            seta = "──────▶" if not (ida or bloq) else "".join("●" if k == quadro_n % 7 else "─" for k in range(6)) + "▶"
            if volta:
                seta = "◀" + "".join("●" if k == 5 - quadro_n % 6 else "─" for k in range(6))
            elif not ida and not bloq:
                seta = "◀─────▶"
            usado = ("gates", "fix") in feitas or ("fix", "gates") in feitas or ida or volta or bloq
            linha += " " * max(1, 32 - visivel(linha))
            linha += "  " + c(seta, 44 if (ida or volta or bloq) else 78 if usado else 238) + " " + no("fix")
            if bloq:
                linha += c("  ← bloqueante do Revisor", 179)
        out.append(linha)
    linha_agente = (f.get("ultima_linha") or {}).get("text") if ativo else None
    cursor = c("█", 78) if quadro_n % 10 < 5 else " "
    out.append("")
    resumo = f"job #{j['id']} {SITUACAO.get(j.get('status'), j.get('status'))}" if j else "esperando um job"
    out.append(f" {c('›', 44)} {corta(linha_agente or resumo, largura - 6)} {cursor}")
    out.append(c(" ── log da sessão " + "─" * (largura - 19), 238))
    for e in log[-8:]:
        hora = (e.get("at") or "")[11:19]
        cor = 203 if e.get("kind") == "error" else 244 if e.get("kind") == "log" else 252
        out.append(f" {c(hora, 240)} {c('#' + str(e.get('job_id')), 141):>4} {c(corta(e.get('step') or '', 10).ljust(10), 75)} {c(corta(e.get('text', ''), largura - 34), cor)}")
    fr = (estado or {}).get("frota") or {}
    out.append(c(" " + "─" * (largura - 2), 238))
    out.append(f" {c('~/vvbuilder $', 141)} ao-vivo {comando}   workers {c('[' + str(len(fr.get('workers') or [])) + ']', 78)}"
               f"  rodando {c('[' + str(fr.get('rodando', 0)) + ']', 75)}  fila {c('[' + str(fr.get('fila', 0)) + ']', 179)}"
               f"  réplicas {c('[' + str(fr.get('replicas', 0)) + ']', 141)}")
    return out


class Stream(threading.Thread):
    """Lê o SSE do orquestrador e guarda o último retrato e o log; reconecta sozinho."""

    def __init__(self, url: str):
        super().__init__(daemon=True)
        self.url, self.estado, self.log, self.conectado = url, None, [], False

    def run(self) -> None:
        while True:
            try:
                req = urllib.request.Request(self.url, headers={"Accept": "text/event-stream"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    self.conectado, evento, dados = True, None, []
                    for cru in r:
                        linha = cru.decode("utf-8").rstrip("\n")
                        if linha.startswith("event:"):
                            evento = linha[6:].strip()
                        elif linha.startswith("data:"):
                            dados.append(linha[5:].strip())
                        elif not linha and evento:
                            valor = json.loads("\n".join(dados))
                            if evento == "estado":
                                self.estado = valor
                            elif evento == "log":
                                self.log = (self.log + valor)[-200:]
                            evento, dados = None, []
            except Exception:
                pass
            self.conectado = False
            time.sleep(2)


def main() -> None:
    ap = argparse.ArgumentParser(description="A esteira do VVBuilder ao vivo no terminal.")
    ap.add_argument("--url", default=os.environ.get("VVBUILDER_URL", "http://localhost:8090"))
    ap.add_argument("--job", type=int)
    a = ap.parse_args()
    s = Stream(f"{a.url.rstrip('/')}/api/ao-vivo/stream" + (f"?job={a.job}" if a.job else ""))
    s.start()
    sys.stdout.write("\x1b[?1049h\x1b[?25l")
    try:
        inicio = time.time()
        while True:
            largura = min(shutil.get_terminal_size((100, 40)).columns, 140)
            linhas = quadro(s.estado, s.log, time.time() - inicio, largura, s.conectado, f"--job {a.job}" if a.job else "--seguir")
            sys.stdout.write("\x1b[H" + "\n".join(l + "\x1b[K" for l in linhas) + "\x1b[J")
            sys.stdout.flush()
            time.sleep(0.1)
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\x1b[?25h\x1b[?1049l")


if __name__ == "__main__":
    main()

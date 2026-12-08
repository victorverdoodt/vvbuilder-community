#!/usr/bin/env python3
"""As decisões da esteira ao vivo no terminal: o grafo dos passos com os pontos de decisão pendurados em cada um, o que
a regra fez, o que a sombra faria e a recompensa das que fecharam. Lê GET /api/decisoes/grafo/stream
(orchestrator/app/decisoes_ao_vivo.py) e redesenha quando uma decisão é gravada ou fecha. Só biblioteca padrão.

    python3 scripts/decisoes.py                        o orquestrador local, últimos 7 dias
    python3 scripts/decisoes.py --projeto 12            só o projeto 12 (cada projeto aprende a sua esteira)
    python3 scripts/decisoes.py --repo acme-api --dias 30 --url https://builder.exemplo.com

    ◆ ponto com decisões     ◈ ponto que já registra, esperando a primeira     ◇ ponto planejado (a fase em que entra)
    ≠ a sombra discordou da regra na decisão mais nova; ✦ a decisão acabou de chegar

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
import urllib.parse
import urllib.request

SEM_COR = bool(os.environ.get("NO_COLOR"))
ANSI = re.compile(r"\x1b\[[0-9;]*m")
MARCA = {"ativo": "◆", "registrando": "◈", "planejado": "◇"}
COR_PONTO = {"ativo": 44, "registrando": 75, "planejado": 240}
NOVO_S = 4.0


def c(texto: str, cor: int | None, negrito: bool = False) -> str:
    if SEM_COR or cor is None:
        return texto
    return f"\x1b[{'1;' if negrito else ''}38;5;{cor}m{texto}\x1b[0m"


def visivel(texto: str) -> int:
    return len(ANSI.sub("", texto))


def corta(texto: str, n: int) -> str:
    texto = " ".join(str(texto).split())
    return texto if len(texto) <= n else texto[: max(0, n - 1)] + "…"


def cor_recompensa(r: float | None) -> int:
    return 240 if r is None else 78 if r >= 0.7 else 179 if r >= 0.4 else 203


def escolha(d: dict) -> str:
    """regra fix · sombra medir ≠ (a sombra só aparece quando existe; "fez" quando um trilho mudou a escolha da regra)."""
    s = f"regra {c(d.get('regra') or d.get('escolha') or '?', 252)}"
    if d.get("regra") and d.get("escolha") and d["escolha"] != d["regra"]:
        s += f" · fez {c(d['escolha'], 179)}"
    if d.get("sombra"):
        diferente = d["sombra"] != (d.get("regra") or d.get("escolha"))
        s += f" · sombra {c(d['sombra'], 213 if diferente else 252)}" + (c(" ≠", 213, True) if diferente else "")
    return s


def ponto(p: dict, t: float, novos: dict[str, float], largura: int) -> str:
    situacao = p.get("situacao") or "planejado"
    novo = t - novos.get(p["id"], -1e9) < NOVO_S
    marca = ("✦" if int(t * 4) % 2 else "◆") if novo else MARCA.get(situacao, "◇")
    nome = c(f"{marca} {corta(p.get('nome') or p['id'], 20):<20}", 220 if novo else COR_PONTO.get(situacao), novo)
    if situacao == "planejado":
        return f"{nome} {c('fase ' + str(p.get('fase')) if p.get('fase') else 'sem mapa', 240)}"
    if situacao == "registrando":
        return f"{nome} {c('esperando a primeira decisão', 244)}"
    det = f"{p['total']:>4} · fechadas {p.get('fechadas', 0)}"
    if p.get("discordou"):
        det += " · " + c(f"sombra discorda {p['discordou']}", 213)
    if p.get("recompensa") is not None:
        det += " · " + c(f"r {p['recompensa']:.2f}", cor_recompensa(p["recompensa"]))
    u = p.get("ultima")
    if u:
        det += "  " + c("←", 240) + " " + escolha(u)
    return f"{nome} {c(det, 250)}" if visivel(det) < largura else f"{nome} {corta(det, largura)}"


def quadro(estado: dict | None, t: float, largura: int = 100, conectado: bool = True, novos: dict[str, float] | None = None) -> list[str]:
    """As linhas da tela no instante t: os passos em pé e, à direita de cada um, os pontos de decisão como ramos."""
    novos = novos or {}
    e = estado or {}
    pontos = e.get("pontos") or []
    total = sum(p.get("total") or 0 for p in pontos)
    discordou = sum(p.get("discordou") or 0 for p in pontos)
    vivo = c("● ao vivo", 78) if conectado else c("● reconectando", 203)
    escopo = f"projeto #{e['projeto']} · " if e.get("projeto") else f"{e['repo']} · " if e.get("repo") else "todos os projetos · "
    titulo = escopo + f"últimos {e.get('dias', '?')} dias · {total} decisões · sombra discordou {discordou}" if estado else "esperando o orquestrador"
    out = [f" {c('DECISÕES DA ESTEIRA', 141, True)}  {titulo}  {vivo}", c(" " + "─" * (largura - 2), 238)]
    passos = e.get("passos") or []
    for i, s in enumerate(passos):
        ramos = [p for p in pontos if p.get("no") == s["id"]]
        ativo = any(t - novos.get(p["id"], -1e9) < NOVO_S for p in ramos)
        tem = any(p.get("situacao") == "ativo" for p in ramos)
        caixa = c(f"▣ {s['nome']:<9}", 220 if ativo else 44 if tem else 246, ativo)
        if i:
            out.append("   " + c("│", 44 if tem else 238))
        if not ramos:
            out.append(f"   {caixa}")
            continue
        for k, p in enumerate(ramos):
            if k == 0:
                galho = "───" if len(ramos) == 1 else "─┬─"
                prefixo = f"   {caixa} "
            else:
                galho = " └─" if k == len(ramos) - 1 else " ├─"
                prefixo = "   " + c("│", 44 if tem else 238) + " " * 11 if i < len(passos) - 1 else " " * 15
            cor = 220 if t - novos.get(p["id"], -1e9) < NOVO_S else COR_PONTO.get(p.get("situacao"), 240)
            out.append(prefixo + c(galho, cor) + " " + ponto(p, t, novos, largura - 24))
    out.append("")
    out.append(c(" ── decisões mais novas " + "─" * max(0, largura - 24), 238))
    for d in (e.get("feed") or [])[:10]:
        hora = str(d.get("criada") or "")[11:19]
        onde = f"#{d['job_id']} {d.get('task_key') or ''}" if d.get("job_id") else f"item {d.get('item') or '?'}"
        extra = f" {c(d['classe'], 75)}" if d.get("classe") else ""
        fim = ""
        if d.get("status") == "fechada":
            fim = " " + c(f"✓ {d['recompensa']:.1f}" if d.get("recompensa") is not None else "✓", cor_recompensa(d.get("recompensa")))
        elif d.get("status") == "sem_dado":
            fim = " " + c("sem dado", 240)
        linha = f" {c(hora, 240)} {c(corta(d['ponto'], 8).ljust(8), 44)} {c(corta(onde, 18).ljust(18), 141)}{extra} {escolha(d)}{fim}"
        out.append(linha if visivel(linha) <= largura else corta(ANSI.sub("", linha), largura))
    if not e.get("feed"):
        out.append(c("  nenhuma decisão gravada ainda", 244))
    out.append(c(" " + "─" * (largura - 2), 238))
    out.append(f" {c('◆', 44)} com decisões  {c('◈', 75)} registrando, esperando  {c('◇', 240)} planejado  {c('≠', 213)} sombra discorda  "
               f"{c('✦', 220)} acabou de chegar")
    return out


class Stream(threading.Thread):
    """Lê o SSE do orquestrador, guarda o último retrato e marca o ponto cuja decisão mais nova mudou; reconecta sozinho."""

    def __init__(self, url: str):
        super().__init__(daemon=True)
        self.url, self.estado, self.conectado = url, None, False
        self.novos: dict[str, float] = {}
        self._vistas: dict[str, int] = {}
        self.inicio = time.time()

    def receber(self, estado: dict) -> None:
        agora = time.time() - self.inicio
        primeira = self.estado is None
        for p in estado.get("pontos") or []:
            uid = (p.get("ultima") or {}).get("id")
            if uid and self._vistas.get(p["id"]) != uid and not primeira:
                self.novos[p["id"]] = agora
            if uid:
                self._vistas[p["id"]] = uid
        self.estado = estado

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
                            if evento == "estado":
                                self.receber(json.loads("\n".join(dados)))
                            evento, dados = None, []
            except Exception:
                pass
            self.conectado = False
            time.sleep(2)


def main() -> None:
    ap = argparse.ArgumentParser(description="As decisões da esteira do VVBuilder ao vivo no terminal.")
    ap.add_argument("--url", default=os.environ.get("VVBUILDER_URL", "http://localhost:8090"))
    ap.add_argument("--dias", type=int, default=7)
    ap.add_argument("--projeto", type=int, help="só as decisões deste projeto")
    ap.add_argument("--repo", help="só as decisões deste repo")
    a = ap.parse_args()
    filtro = {"dias": a.dias, **({"projeto": a.projeto} if a.projeto else {}), **({"repo": a.repo} if a.repo else {})}
    s = Stream(f"{a.url.rstrip('/')}/api/decisoes/grafo/stream?" + urllib.parse.urlencode(filtro))
    s.start()
    sys.stdout.write("\x1b[?1049h\x1b[?25l")
    try:
        while True:
            largura = min(shutil.get_terminal_size((110, 40)).columns, 160)
            linhas = quadro(s.estado, time.time() - s.inicio, largura, s.conectado, s.novos)
            sys.stdout.write("\x1b[H" + "\n".join(l + "\x1b[K" for l in linhas) + "\x1b[J")
            sys.stdout.flush()
            time.sleep(0.1)
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\x1b[?25h\x1b[?1049l")


if __name__ == "__main__":
    main()

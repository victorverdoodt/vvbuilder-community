"""O critério de pronto vira teste já no plano (esteira nova criterio_no_plano).

O caso é o job 421 do DW3 (item 62): o Coder escreveu o código e a prova ao mesmo tempo, e a prova forçava a jogada por
um hook (uma variável de ambiente) e comparava o servidor com ele mesmo. A auditoria da prova (criterio_auditado) pega
isso depois; aqui, o Planner fixa antes do código, para cada frase do critério, o teste que a prova, a fonte de onde a
medida sai (a entrada da rota, a RAM ou a tela de cada instância, o servidor) e o que ele confere. O Coder escreve esses
testes primeiro e não troca a fonte; o Auditor confere a fonte de cada um contra a tabela do plano.

A tabela vem no fim do plano (## Testes do critério). Faltando frase, teste ou fonte, ou com uma fonte que só a prova
controla (hook, variável de ambiente, escrita no estado, literal), o Planner reescreve só a tabela uma vez; se ainda
faltar, o job segue com o aviso no log e a auditoria pega o resto.
"""

from __future__ import annotations

import re

from . import db, esteira_nova, graph, regua

TITULO = "Testes do critério"
_FRASE = re.compile(r"(?<=[.;!?])\s+")
# A fonte que só a prova controla: não mede o sistema sob teste.
PROIBIDAS = re.compile(r"\b(hook|vari[áa]vel de ambiente|env\b|VVBUILDER_\w+|atalho|mock|stub|literal|valor esperado|"
                       r"escrita direta|escreve(r)? (na|a) ram|poke|for[çc]a(do|r)?)\b", re.I)
REESCRITAS = 1


def item(job: dict, ticket: dict) -> dict | None:
    """O item com critério, quando a esteira nova criterio_no_plano está ligada (fora da resolução de conflito)."""
    if not esteira_nova.ligada(ticket, "criterio_no_plano") or ticket.get("resolver_conflito"):
        return None
    it = regua.item_do_job(ticket)
    return it if it and str(it.get("criterio") or "").strip() else None


def frases(criterio: str) -> list[str]:
    return [f.strip() for f in _FRASE.split(str(criterio or "").strip()) if len(f.strip()) > 3]


def pedido(it: dict) -> str:
    """O que vai no fim da issue do Planner: cada frase do critério, numerada, e a tabela pedida."""
    lista = "\n".join(f"{n}. {f}" for n, f in enumerate(frases(it["criterio"]), start=1))
    return (f"\n\n## Critério como teste, antes do código (pedido da esteira)\n\nCada frase do critério de pronto vira um teste, decidido agora, "
            "antes do código. Termine o plano (antes da linha Turnos e da Confirmação) com a seção abaixo, uma linha por frase:\n\n"
            f"## {TITULO}\n\n| # | frase | teste (arquivo e nome) | fonte da medida | confere |\n|---|---|---|---|---|\n"
            "| 1 | ... | tests/x_test.py::test_y | entrada: o pad pela rota do cenário | ... |\n\n"
            "A fonte da medida diz de onde sai cada valor que o teste compara: a entrada que o usuário também usa (a rota da "
            "API, o pad, a tela, o roteiro de cenário), a RAM ou a tela de cada instância que a frase cita (uma linha por "
            "instância), o servidor, um arquivo gerado. Nunca um hook, uma variável de ambiente, uma flag que só a prova liga, "
            "uma escrita direta no estado nem o valor esperado escrito pela própria prova. O Coder escreve esses testes primeiro "
            f"e não troca a fonte.\n\nAs frases do critério:\n{lista}\n")


def ler(plano: str) -> list[dict]:
    """As linhas da tabela do plano: n, frase, teste, fonte, confere."""
    m = re.search(rf"^#+\s*{TITULO}\s*$(.*?)(?=^#+\s|\Z)", str(plano or ""), re.M | re.S | re.I)
    linhas = []
    for linha in (m.group(1) if m else "").splitlines():
        cols = [c.strip() for c in linha.strip().strip("|").split("|")]
        if len(cols) < 5 or not re.fullmatch(r"\d+", cols[0]):
            continue
        linhas.append({"n": int(cols[0]), "frase": cols[1], "teste": cols[2].strip("`"), "fonte": cols[3], "confere": cols[4]})
    return linhas


def problemas(linhas: list[dict], n_frases: int) -> list[str]:
    out = []
    faltam = sorted(set(range(1, n_frases + 1)) - {l["n"] for l in linhas})
    if faltam:
        out.append("faltam as frases " + ", ".join(map(str, faltam)))
    for l in linhas:
        if not l["teste"] or l["teste"] in ("...", "-"):
            out.append(f"a frase {l['n']} não diz o teste")
        if not l["fonte"] or l["fonte"] in ("...", "-"):
            out.append(f"a frase {l['n']} não diz a fonte da medida")
        elif PROIBIDAS.search(l["fonte"]):
            out.append(f"a fonte da frase {l['n']} ({l['fonte'][:120]}) é controlada pela prova, não medida no sistema")
    return out


def tabela(linhas: list[dict]) -> str:
    return "\n".join(f"| {l['n']} | {l['frase']} | {l['teste']} | {l['fonte']} | {l['confere']} |" for l in linhas)


def no_plano(job: dict, plano: str, issue: str) -> str:
    """Confere a tabela do plano; faltando algo, o Planner reescreve só a tabela (REESCRITAS vezes). Devolve o plano."""
    ticket = graph._ticket(job)
    it = item(job, ticket)
    if it is None:
        return plano
    n = len(frases(it["criterio"]))
    linhas = ler(plano)
    prob = problemas(linhas, n)
    for k in range(1, REESCRITAS + 1):
        if not prob:
            break
        db.event(job["id"], "warn", f"Testes do critério no plano: {'; '.join(prob)[:600]}. O Planner reescreve a tabela.", f"plan-criterio-{k}")
        try:
            r = graph.dispatch(job, f"plan-criterio-{k}", "plan", {"prompt": graph.prompt(
                "criterio", title=job["title"], issue=issue, plano=str(plano or "")[-8000:],
                problemas="\n".join(f"- {p}" for p in prob)) + pedido(it)})
        except graph.StepFailed as e:
            db.event(job["id"], "error", f"A reescrita dos testes do critério não rodou ({e}).", f"plan-criterio-{k}")
            break
        novas = ler(str(r.get("plan") or ""))
        if novas:
            bloco = f"## {TITULO}\n\n| # | frase | teste (arquivo e nome) | fonte da medida | confere |\n|---|---|---|---|---|\n{tabela(novas)}\n"
            # A seção é o título e as linhas da tabela (e as em branco) logo abaixo: o Turnos e a Confirmação ficam.
            plano = (re.sub(rf"^#+\s*{TITULO}[ \t]*\n(?:[ \t]*(?:\|.*)?(?:\n|\Z))*", lambda _: bloco + "\n", plano, count=1, flags=re.M | re.I)
                     if ler(plano) else f"{plano.rstrip()}\n\n{bloco}")
            linhas, prob = novas, problemas(novas, n)
    if prob:
        db.event(job["id"], "error", f"Testes do critério ainda incompletos no plano ({'; '.join(prob)[:600]}): o Coder segue, "
                 "e a auditoria da prova confere o resto.", "plan")
    else:
        db.event(job["id"], "info", f"Testes do critério no plano: {len(linhas)} frase(s), cada uma com teste e fonte da medida.", "plan")
    db.merge_result(job["id"], {"plan": plano, "testes_criterio": {"linhas": linhas, "problemas": prob}})
    return plano


def para_auditoria(job_id: int) -> str:
    """A tabela do plano, para o Auditor conferir que a fonte de cada teste é a declarada."""
    r = (db.one("SELECT result FROM jobs WHERE id = %s", job_id) or {}).get("result") or {}
    linhas = (r.get("testes_criterio") or {}).get("linhas") or []
    return tabela(linhas) if linhas else ""

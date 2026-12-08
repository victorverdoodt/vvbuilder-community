"""A triagem da falha dos gates, em sombra: que tipo de falha é, e o que a esteira faria se a triagem mandasse.

Hoje toda falha de gates vai ao Fixer (até max_fixes). No DW3 (423, 05/11), três tipos de rodada não dependiam do código:
o smoke parado pela regra de tempo enquanto o jogo recompilava (gates-14), o teste esperando o que tinha saído do
critério (gates-15 a 17) e o fix sobre uma hipótese não medida (fix-15). A triagem dá nome à falha pelos sinais que o
worker já devolve, e grava a decisão (decisoes.py, ponto "triagem") com o que a regra fez (fix ou parar) e o que a
sombra sugere. Não muda nada no grafo: é o dado para o modelo do ponto aprender, e para ver no painel quantas rodadas a
sombra teria poupado.

    classe          sinal                                                        sugestão
    infra           a saída casa com as falhas da máquina (projetos.POR_TEMPO)   corrigir_infra (não é do Fixer)
    parado          o smoke parou por falta de progresso (smoke.parado_s)        medir (o limite ou o progresso)
    tempo           o gate morreu pelo tempo (saiu com -9 ou 137)                medir
    nao_alcancado   a evidência do smoke diz que o critério não foi alcançado    fix
    revisor         os gates passaram e o Revisor junto pediu mudança            fix
    codigo          o resto: teste, build, lint, contrato                        fix
    e repetida      a mesma lista de gates falhou nas duas rodadas anteriores    replanejar (o Fixer não está saindo do lugar),
                    sem nota nova do gerente desde a rodada anterior             salvo se chegou nota nova (aí o fix tem o que usar)

Quando o núcleo põe o ponto em guarda (nucleo_decisoes.py: o replay e o sintético concordam que a sombra erra menos), a
sugestão age (acao): infra refaz os gates uma vez sem o Fixer, medir vai ao Fixer com o pedido de medir antes de mudar
código, replanejar passa pelo Planner antes do Fixer. Sem o núcleo, nada muda.

Um classificador aprendido (GLiClass, SetFit) entra depois pelo mesmo registro, com o log inteiro; esta regra é a base
com que ele vai ser comparado.
"""

from __future__ import annotations

import re
from typing import Any

from . import db, decisoes

SUGESTAO = {"infra": "corrigir_infra", "parado": "medir", "tempo": "medir", "nao_alcancado": "fix", "revisor": "fix", "codigo": "fix"}
OPCOES = ["fix", "medir", "corrigir_infra", "replanejar", "parar"]
_MORTO = (-9, 137)
_TEMPO = re.compile(r"tempo esgotado|timed? ?out", re.I)


def _falhos(r: dict) -> dict[str, dict]:
    """Os gates que falharam, com os grupos do gate de testes no lugar dele (tests:<grupo>)."""
    out: dict[str, dict] = {}
    for nome, g in (r.get("gates") or {}).items():
        if not isinstance(g, dict) or g.get("ok"):
            continue
        grupos = {k: v for k, v in (g.get("grupos") or {}).items() if isinstance(v, dict) and not v.get("ok")}
        if grupos:
            out.update({f"{nome}:{k}": {**v, "output": g.get("output")} for k, v in grupos.items()})
        else:
            out[nome] = g
    return out


def classificar(r: dict, historia: list[dict], por_tempo: re.Pattern | None = None, nota_nova: bool = False) -> dict[str, Any]:
    """A classe da falha, a sugestão da sombra e os sinais que a decidiram. Puro: r é o resultado dos gates, historia o
    gate_history do job com esta rodada no fim, nota_nova se o gerente escreveu depois da rodada anterior (o caso 04
    do replay: a falha repetida com nota medida nova pede fix, não replanejar)."""
    falhos = _falhos(r)
    sinais: list[str] = []
    classe = "codigo"
    textos = {k: str(g.get("output") or "") + " " + str(g.get("parado") or "") for k, g in falhos.items()}
    if not falhos:
        classe = "revisor" if not r.get("ok") else "codigo"
    elif por_tempo is not None and any(por_tempo.search(t) for t in textos.values()):
        classe = "infra"
        sinais.append("falha da máquina na saída")
    elif any(g.get("parado") for g in falhos.values()):
        classe = "parado"
        sinais.append("smoke sem progresso")
    elif any(g.get("exitCode") in _MORTO or _TEMPO.search(textos[k]) for k, g in falhos.items()):
        classe = "tempo"
        sinais.append("morto pelo tempo")
    elif any(g.get("nao_alcancado") for g in falhos.values()):
        classe = "nao_alcancado"
        sinais.append("evidência: critério não alcançado")
    sugestao = SUGESTAO[classe]
    falharam = sorted(k for k, ok in ((historia[-1] if historia else {}).get("gates") or {}).items() if not ok)
    anteriores = [sorted(k for k, ok in (h.get("gates") or {}).items() if not ok) for h in historia[-3:-1]]
    repetida = bool(falharam) and len(anteriores) == 2 and all(a == falharam for a in anteriores)
    if repetida:
        sinais.append("mesma falha em 3 rodadas")
        if nota_nova:
            sinais.append("nota nova do gerente")
        elif sugestao == "fix":
            sugestao = "replanejar"
    return {"classe": classe, "sugestao": sugestao, "sinais": sinais, "falharam": falharam, "repetida": repetida,
            "falhos": sorted(falhos), "nota_nova": nota_nova}


def _nota_nova(job_id: int, n: int) -> bool:
    """O gerente escreveu neste job depois que a rodada de gates anterior terminou."""
    from . import db

    try:
        r = db.one("""SELECT EXISTS (SELECT 1 FROM notas_gerente WHERE job_id = %s AND criado >
                        coalesce((SELECT max(finished_at) FROM tasks WHERE job_id = %s AND key = %s), '-infinity')) AS nova""",
                   job_id, job_id, f"gates-{n - 1}")
        return bool((r or {}).get("nova"))
    except Exception:
        return False  # sem como medir, a triagem segue como se não houvesse nota


def projeto_do(job: dict) -> int | None:
    """O projeto do job (o ticket de item de projeto); o job avulso fica só com o repo. O job do grafo (graph.job_of) vem
    sem o ticket: ele é lido do banco, senão a triagem e os recursos do DW3 ficavam com projeto nulo (05/11)."""
    ticket = job.get("ticket")
    if ticket is None and job.get("id"):
        ticket = (db.one("SELECT ticket FROM jobs WHERE id = %s", job["id"]) or {}).get("ticket")
    try:
        return int((ticket or {}).get("projeto"))
    except (TypeError, ValueError):
        return None


def regra_de_hoje(n: int, max_fixes: int | None) -> str:
    """O que o grafo faz hoje com a falha da rodada n: o Fixer enquanto há correção, senão parar."""
    return "fix" if n < int(max_fixes or 0) else "parar"


AGE = ("corrigir_infra", "medir", "replanejar")  # o que a triagem faz no lugar do fix
APRENDIZ = ["fix", *AGE]  # as opções do aprendiz: sem parar (a entrega vale tudo; no teto, o grafo diagnostica, teto.py)


def acao(job: dict, n: int, r: dict, historia: list[dict]) -> str | None:
    """O que a sombra da triagem (o classificador) faz com a falha quando o núcleo a deixou agir (corrigir_infra, medir,
    replanejar), ou None: sem o núcleo, quando a regra já pararia, ou quando a sugestão é o próprio fix."""
    from . import nucleo_decisoes, projetos

    if not nucleo_decisoes.age("triagem") or regra_de_hoje(n, job.get("max_fixes")) != "fix":
        return None
    try:
        t = classificar(r, historia, projetos.POR_TEMPO, nota_nova=n > 0 and _nota_nova(job["id"], n))
    except Exception:
        return None
    return t["sugestao"] if t["sugestao"] in AGE else None


MEDIR = ("A triagem leu esta falha como limite de tempo ou de progresso (o gate parado ou morto pelo tempo), não como defeito "
         "do código. Antes de mudar código, meça: o progresso do smoke, o tempo de cada etapa do gate, o que a máquina fazia. "
         "Corrija só o que a medida mostrar; se for o limite, diga isso no resumo.\n\n")


def decidir(job: dict, n: int, r: dict, historia: list[dict]) -> tuple[str | None, int | None]:
    """A triagem da rodada n que falhou: o que fazer no lugar do fix (corrigir_infra, medir, replanejar) ou None, e o id
    da decisão gravada. Nunca derruba os gates.

    No teto (a regra de hoje para), a decisão só é gravada: o grafo diagnostica (teto.py). Antes dele, decide o
    aprendiz do ponto (aprendiz.decidir, alvo aprendiz:triagem), sem a opção de parar, partindo do que a esteira faz
    hoje: a sugestão do classificador quando o núcleo a deixou agir (decisao:triagem), senão o fix. Na sombra o aprendiz
    só grava o que escolheria (contexto.aprendiz); na guarda explora; no aplicado decide. O sintético com essa escada
    (sintetico_peso, as linhas escada_sem_parar) sobe ao aplicado no dw3 e fica na guarda, sem perda, no operador e no
    uniforme; com o critério de produção (o SNIPS do aprendiz, sintetico_snips.py), o mesmo. A recompensa é a de decisoes.resultado_triagem: os gates seguintes passaram, ou, sem eles, a entrega do
    job (a entrega perdida entra como 0)."""
    from . import aprendiz, nucleo_decisoes, projetos  # projetos importa o grafo

    try:
        t = classificar(r, historia, projetos.POR_TEMPO, nota_nova=n > 0 and _nota_nova(job["id"], n))
    except Exception as e:  # a triagem nunca derruba os gates
        from . import db

        db.log("decisoes", f"job #{job['id']}: triagem não classificou: {e}", "warn")
        return None, None
    regra = regra_de_hoje(n, job.get("max_fixes"))
    registro = {"job_id": job["id"], "projeto": projeto_do(job), "task_key": f"gates-{n}", "repo": job.get("repo"),
                "contexto": {"rodada": n, "max_fixes": job.get("max_fixes"), "classe": t["classe"], "sinais": t["sinais"],
                             "falharam": t["falharam"], "falhos": t["falhos"], "repetida": t["repetida"],
                             "nota_nova": t["nota_nova"]}}
    if regra != "fix":
        return None, decisoes.registrar("triagem", regra, regra=regra, modelo=t["sugestao"], opcoes=OPCOES, **registro)
    hoje = t["sugestao"] if t["sugestao"] in AGE and nucleo_decisoes.age("triagem") else "fix"
    escolha, did = aprendiz.decidir("triagem", hoje, APRENDIZ, modelo=t["sugestao"], **registro)
    return (escolha if escolha in AGE else None), did


def registrar(job: dict, n: int, r: dict, historia: list[dict]) -> int | None:
    """Grava a triagem da rodada n que falhou (decidir, sem usar a escolha). O id da decisão."""
    return decidir(job, n, r, historia)[1]

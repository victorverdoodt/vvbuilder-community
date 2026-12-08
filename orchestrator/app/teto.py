"""O teto de rodadas de correção vira diagnóstico, não parada (a entrega vale tudo: decisão do Victor, 07/11).

Antes, os gates que ainda falhavam depois de max_fixes correções paravam o job (gates_failed). Pela moeda de entrega.py,
custo e tempo não compram a desistência: a tarefa que demora pede um diagnóstico (quebrar mais a tarefa, a ferramenta
que falta, a infra com defeito, o critério impossível), e só a impossibilidade real para o job. No teto:

    1. a divisão (grafo_dividir.desviar) segue primeiro, como antes
    2. senão, o job ganha RODADAS correções a mais e o próximo fix espera a nota do gerente (espera_nota.py): o job fica
       "paused" com o motivo, e o painel e a esteira mostram por quê. Com a nota, o Fixer segue com ela. A nota pode
       mandar dividir, corrigir a infra, apontar a ferramenta, mudar o critério, ou declarar a tarefa impossível (aí o
       gerente cancela o job). Sem nota em espera_nota.PRAZO_S, entra a nota que a esteira escreve pela causa (AUTO):
       medir, trocar de abordagem, achar o que falta, ou entregar a menor parte que passa. A entrega vale tudo: o job
       não fica parado esperando quem não vai responder
    3. o job que a esteira cria sozinha (benchmark, autoajuste: AUTOMATICOS) para como antes, porque ninguém escreve
       a nota dele; e a aresta reavaliada ao retomar do checkpoint não diagnostica duas vezes o mesmo teto
    4. depois de DIAGNOSTICOS_MAX diagnósticos sem entrega, o job para (gates_failed) com a conta dos diagnósticos: a
       esteira não sabe mais o que mudar sem a mão de alguém

A causa que a esteira já sabe ler (triagem.classificar: infra, parado, tempo, nao_alcancado, revisor, código) vai junto
no pedido, para o gerente começar por ela.
"""

from __future__ import annotations

from . import db

RODADAS = 2           # correções a mais a cada diagnóstico
DIAGNOSTICOS_MAX = 3  # diagnósticos sem entrega antes de o job parar
# Os jobs que a própria esteira cria (condutancia.FORA): ninguém escreve a nota deles, e o teto para como antes.
AUTOMATICOS = ("benchmark", "bench", "log_analysis", "externo", "autoajuste")
CAUSA = {"infra": "a máquina ou a imagem do worker (corrigir a infra, não o código)",
         "parado": "o agente parou sem progresso (trocar de abordagem, de modelo ou dividir)",
         "tempo": "o limite de tempo (medir antes de mudar, ou a tarefa é grande demais: dividir)",
         "nao_alcancado": "a evidência não alcançada (a ferramenta ou o dado que falta para provar)",
         "revisor": "os achados do Revisor (aceitar, refutar ou mudar o critério)",
         "codigo": "o código (a nota diz o que o Fixer não está vendo)"}
# A nota que a esteira escreve quando ninguém responde ao diagnóstico, pela causa. Genérica: vale para qualquer repo.
AUTO = {"tempo": "a falha é o limite de tempo. Meça antes de mudar: rode o comando do gate que estoura com o tempo de cada "
                 "teste ou etapa, ache o que passa do limite e corte, paralelize ou divida o que for lento. Se a tarefa "
                 "for grande demais para o limite, entregue a menor parte que passa nos gates e diga o que ficou de fora.",
        "infra": "a falha é da máquina ou da imagem, não do código. Confira se a ferramenta, a dependência ou o caminho que "
                 "falta existe no ambiente dos gates; use o que existe ou instale pelo preparo do repo, sem contornar no código.",
        "parado": "as últimas correções não mudaram o resultado. Troque de abordagem: releia a falha do gate do começo, "
                  "reproduza com o comando dele e faça a menor mudança que muda a saída.",
        "nao_alcancado": "a evidência pedida não foi alcançada. Ache a ferramenta ou o dado que falta para provar, produza-o, "
                         "e mostre a prova na saída do gate.",
        "revisor": "o que segura são os achados do Revisor. Para cada um, corrija ou refute com evidência (um teste, a saída "
                   "de um comando), sem reescrever o que já passou.",
        "codigo": "a falha é do código. Leia a saída inteira do gate que falha, reproduza com o comando dele e corrija a "
                  "causa, não o sintoma; se a tarefa for grande demais, entregue a menor parte que passa e diga o que ficou."}


def diagnosticar(job: dict, state: dict) -> bool:
    """No teto de rodadas: True quando o job ganhou rodadas e espera a nota (vai ao fix); False quando já se esgotaram
    os diagnósticos (para). Nunca derruba o grafo: no erro, o caminho de antes."""
    try:
        row = db.one("SELECT result, ticket FROM jobs WHERE id = %s", job["id"]) or {}
        result, ticket = row.get("result") or {}, row.get("ticket") or {}
        if ticket.get("kind") in AUTOMATICOS:
            return False  # ninguém escreve a nota de um job do benchmark: ele fecha como antes
        feitos = int(result.get("teto_rodadas") or 0)
        fixes = int(state.get("fixes") or 0)
        if feitos and result.get("teto_rodadas_em") == fixes:
            return True  # a aresta reavaliada ao retomar do checkpoint: este teto já foi diagnosticado
        if feitos >= DIAGNOSTICOS_MAX:
            db.event(job["id"], "error", f"Gates ainda falham depois de {fixes} correção(ões) e {feitos} diagnóstico(s) com a nota "
                     "do gerente: a esteira para. Retome com mais correções e uma nota nova quando souber o que mudar.")
            return False
        from . import espera_nota, triagem
        classe = triagem.classificar(state.get("gates") or {}, state.get("gate_history") or [])["classe"]
        db.q("UPDATE jobs SET max_fixes = GREATEST(max_fixes, %s) + %s WHERE id = %s", fixes, RODADAS, job["id"])
        job["max_fixes"] = max(int(job.get("max_fixes") or 0), fixes) + RODADAS
        it = ((state.get("gate_history") or [{}])[-1] or {}).get("iteration")
        db.merge_result(job["id"], {"teto_rodadas": feitos + 1, "teto_rodadas_em": fixes,
                                    "teto_iteracoes": [*(result.get("teto_iteracoes") or []), *([it] if it is not None else [])]})
        auto = (f"Nota automática da esteira: ninguém respondeu ao diagnóstico do teto de {fixes} rodadas, então a esteira "
                f"decide. {AUTO.get(classe, AUTO['codigo'])}")
        espera_nota.esperar(job["id"], espera_nota.Esperar(by=f"o teto de {fixes} rodadas de correção", agora=False, auto=auto))
        db.event(job["id"], "warn", f"{fixes} correções e os gates ainda falham: a esteira não desiste, diagnostica "
                 f"({feitos + 1} de {DIAGNOSTICOS_MAX}). A falha parece ser {CAUSA.get(classe, classe)}. O próximo fix espera a "
                 f"nota do gerente, com {RODADAS} correções a mais: dividir, corrigir a infra, apontar a ferramenta que falta, "
                 "mudar o critério ou declarar a tarefa impossível (cancelar o job). Sem nota em "
                 f"{int(espera_nota.PRAZO_S // 60)} min, a esteira escreve a dela e segue.")
        return True
    except Exception as e:  # noqa: BLE001
        db.log("teto", f"job #{job['id']}: diagnóstico no teto falhou ({e}); o job para como antes", "warn")
        return False

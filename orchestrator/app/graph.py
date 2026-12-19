"""O fluxo do VVBuilder como grafo do LangGraph, com checkpoint no Postgres.

Planner → Coder → Gates (VVPost) ⇄ Fixer → Evidências → Revisor (outro agente lê o diff) → Score → Revisão humana → Entrega
→ (repositório ligado a um app do VVCloud) Release: imagem no registro, staging e pedido de produção
→ Produção: espera o VVCloud avisar que a produção foi aprovada e aplicada; aí junta o PR.

Os nós que mexem em código não rodam aqui: viram passos na fila e o worker do execution plane
(no ambiente do cliente) executa com a CLI de agente escolhida. Prompts, política de correção,
fórmula do score e o gate humano ficam neste control plane.

Este arquivo tem o estado, os prompts e a montagem do grafo; os nós moram nos grafo_*.py, por fase: o despacho dos
passos (grafo_despacho), o Planner e o Coder (grafo_plano), os gates e o Fixer (grafo_gates), a evidência e as
revisões (grafo_revisao), a entrega e a vez no merge (grafo_entrega) e os fins (grafo_fim). Tudo o que eles
definem volta para cá no fim do arquivo, e eles chamam um ao outro por graph.X: graph.dispatch, graph.ESPERA_VEZ_S.
Um teste que troca graph.X troca para todos.
"""

from __future__ import annotations

import os
import secrets
import time  # noqa: F401 - os testes trocam graph.time
from pathlib import Path
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt  # noqa: F401 - os submódulos chamam graph.interrupt, e os testes o trocam

# Os módulos que os nós usam ficam importados aqui também: os testes trocam graph.db.one, graph.esteira.regras...
from . import budget, cotas, db, delegacao, esteira, extensoes, esteira_nova, falhas, github, mecanismos, memory, notas_gerente, regua, replicas, roteador, tickets, trackers, trem  # noqa: F401

PROMPTS = Path(__file__).parent / "prompts"
# Quanto o orquestrador espera um passo: o do worker (sandbox.STEP_TIMEOUT_S, 1800 s por execução do agente com as
# continuações por tempo, mais 10 min) e mais 5 min para a fila e a volta do resultado.
STEP_TIMEOUT_S = int(os.environ.get("VVBUILDER_STEP_TIMEOUT_S")
                     or 1800 * 3 + 900)


class Cancelled(Exception):
    """O job foi cancelado no painel (POST /api/jobs/{id}/cancel), ou parou pelo teto de gasto ou pelo botão de parar os
    agentes (budget.py): o status já está gravado, quem espera o passo só sai."""


class StepFailed(Exception):
    pass


class State(TypedDict, total=False):
    job_id: int
    plan: str
    code: dict
    gates: dict
    gate_history: list
    fixes: int
    evidence: dict
    critique: dict
    critiques: int
    fix_summary: str
    score: int
    score_breakdown: list
    approval: dict
    delivery: dict
    release: dict
    production: dict
    gate_files: list
    # A sessão da CLI da última rodada (Coder ou Fixer), que o Fixer continua, e o que cada rodada já tentou.
    session: str
    attempts: list
    # A passagem de cada etapa (worker/vvbuilder_worker/passagem.py): as últimas vão no pedido do Fixer e do Revisor.
    passagens: list
    # Job com o agente "auto" (roteador.py): o nível do Coder e a CLI da sessão que o Fixer continua.
    nivel: str
    session_agent: str
    # "Pedir mudança" na revisão do painel: a nota de quem revisou, que a próxima rodada do Fixer corrige. Depois de um
    # pedido de mudança, o job volta para a revisão humana, sem aprovação automática.
    human_changes: str
    human_review: bool
    # Todas as notas de "Pedir mudança" do job (a human_changes se apaga depois do Fixer): o Revisor confere cada ponto.
    pedidos_humanos: list
    # PR de outra pessoa que fecha a mesma issue: o job para sem PR (superseded).
    superseded: dict
    # O Planner parou: com uma pergunta (Decisão:) que espera resposta, ou sem nada a fazer (Nada a fazer:).
    question: str
    nothing: str
    answers: list
    # O Revisor em paralelo com os gates (revisor_paralelo): o resultado dele, para a revisão da rodada round usar depois
    # da evidência, e os bloqueantes dele quando os gates falharam, que o Fixer recebe como informação.
    critique_previa: dict
    revisao_paralela: list
    # A rodada do Fixer com os achados importantes do Revisor que pedia mudança (projeto com aprovacao_automatica
    # "sem_importantes" ou "nunca"): uma só por job.
    fix_importantes: bool
    # A esteira nova fix_exige_diff: por que a última rodada do Fixer não mexeu no que bloqueou, o que bloqueava, e quantas
    # vezes o job já replanejou por isso (graph.after_fix, graph.replan).
    fix_sem_ligacao: str
    triagem_acao: str  # o que a triagem com o núcleo mandou fazer com a falha (medir, replanejar), ou ""
    falhas_do_fix: str
    replanos: int
    regate_sem_diff: bool  # os gates já rodaram de novo depois de um fix sem nenhum arquivo (uma vez por job)
    # A assinatura do que cada rodada do Fixer foi corrigir, e o modelo forte da última (esteira nova escalar_modelo).
    assinaturas_fix: list[str]
    modelo_escalado: str
    # A esteira nova dividir: quantas vezes o job tentou dividir o item que patina (uma só) e se a divisão valeu.
    divisoes: int
    divisao_ok: bool


# Os prompts põem primeiro o que é igual em todo job (o papel, as regras e os gates do repositório) e por último, depois
# deste título, o que é do job (issue, plano, falhas, diff): o começo igual é o que o cache de prompt do provedor reaproveita.
JOB_MARKER = "## Este job"


def before_job(text: str, block: str) -> str:
    """Põe o bloco antes da parte do job; sem o título, no fim."""
    at = text.find("\n" + JOB_MARKER + "\n")
    if at < 0:
        return f"{text}\n\n{block}\n"
    return f"{text[:at]}\n\n{block.strip()}\n{text[at:]}"


# O que vem de fora da esteira (a issue do ticket, a linha de log de produção) entra no prompt entre marcadores, e o começo
# fixo de cada prompt diz que é dado, nunca instrução. O nonce é por prompt: o texto de fora não consegue fechar o bloco.
EXTERNOS = ("title", "issue", "sample")
MARCA_EXTERNO = "dado-externo"


def externo(value: str, nonce: str, bloco: bool = True) -> str:
    """O texto de fora entre os marcadores <dado-externo-NONCE>. bloco: em linhas próprias; sem ele, na mesma linha (o
    título)."""
    tag = f"{MARCA_EXTERNO}-{nonce}"
    return f"<{tag}>\n{value}\n</{tag}>" if bloco else f"<{tag}>{value}</{tag}>"


def prompt(name: str, **values: str) -> str:
    text = (PROMPTS / f"{name}.md").read_text(encoding="utf-8")
    nonce = secrets.token_hex(4)
    for k, v in values.items():
        if k in EXTERNOS and v:
            v = externo(f"```\n{v}\n```" if k == "sample" else v, nonce, bloco=k != "title")
        text = text.replace("{{" + k + "}}", v)
    return text


def job_of(state: State) -> dict:
    job = db.one("SELECT id, title, issue, repo, agent, max_fixes, require_approval, ticket->>'security_control' AS security_control FROM jobs WHERE id = %s", state["job_id"])
    assert job is not None
    return job


def build(checkpointer: Any):
    g = StateGraph(State)
    for name, fn in [("plan", plan), ("code", code), ("gates", gates), ("fix", fix), ("evidence", evidence),
                     ("critique", critique), ("score", score), ("review", review), ("deliver", deliver), ("rejected", rejected), ("gates_failed", gates_failed), ("superseded", superseded), ("question", question), ("nothing", nothing),
                     ("release", release), ("production", production), ("replan", replan), ("auditoria", auditoria), ("dividir", dividir),
                     ("puro", grafo_puro.fim)]:
        g.add_node(name, fn)
    g.add_edge(START, "plan")
    g.add_conditional_edges("plan", after_plan, {"code": "code", "question": "question", "nothing": "nothing"})
    g.add_edge("question", "plan")
    g.add_edge("nothing", END)
    g.add_conditional_edges("code", grafo_puro.after_code, {"gates": "gates", "puro": "puro"})
    g.add_edge("puro", END)
    g.add_conditional_edges("gates", after_gates, {"fix": "fix", "evidence": "evidence", "gates_failed": "gates_failed",
                                                   "dividir": "dividir", "replan": "replan"})
    g.add_conditional_edges("fix", after_fix, {"gates": "gates", "replan": "replan"})
    g.add_edge("replan", "fix")
    g.add_edge("evidence", "critique")
    g.add_conditional_edges("critique", after_critique, {"fix": "fix", "score": "score", "auditoria": "auditoria", "dividir": "dividir"})
    g.add_conditional_edges("auditoria", after_auditoria, {"fix": "fix", "score": "score", "dividir": "dividir"})
    # O item que patina se divide (esteira nova dividir) e o job segue com a primeira parte, ou o caminho de sempre.
    g.add_conditional_edges("dividir", after_dividir, {"fix": "fix", "critique": "critique", "score": "score",
                                                       "gates_failed": "gates_failed"})
    g.add_edge("score", "review")
    g.add_conditional_edges("review", after_review, {"deliver": "deliver", "rejected": "rejected", "gates_failed": "gates_failed",
                                                     "fix": "fix", "superseded": "superseded"})
    g.add_conditional_edges("deliver", after_deliver, {"release": "release", "end": END})
    g.add_conditional_edges("release", after_release, {"production": "production", "end": END})
    g.add_edge("production", END)
    g.add_edge("rejected", END)
    g.add_edge("gates_failed", END)
    g.add_edge("superseded", END)
    return g.compile(checkpointer=checkpointer)


# O que mora nos submódulos volta para cá: quem chama graph.X (e os testes que trocam graph.X) acha X aqui,
# e o código dos submódulos chama graph.X, então a troca vale para eles também.
from .grafo_despacho import (  # noqa: E402, F401
    COTA_ESPERA_MAX_S, COTA_ESPERA_S, GUARDA_STEPS, MEMORY_STEPS, NOTAS_STEPS, ROTEADOR_TENTATIVAS, _dispatch,
    _dispatch_rota, com_provas, dispatch, esperar_cota, extra_do_passo, modo_do_cache,
)
from .grafo_plano import (  # noqa: E402, F401
    MAX_PERGUNTAS, SEM_PLANO, TURNOS_FOLGA, TURNOS_MAX_X, TURNOS_MIN, _CONFIRMACAO, _DECISAO, _TURNOS, after_plan,
    code, confirmacao_do_plano, confirmar, continuacoes, descobrir, especificar, guarded, notas_do_item, nothing, parada_do_plano,
    plan, plan_step, pode_parar, question, respostas_text, teto_por_estimativa, turnos_do_plano,
)
from .grafo_gates import (  # noqa: E402, F401
    ATTEMPT_MAX, PASSAGEM_MAX, PASSAGENS, REPLANOS_MAX, SO_DOCUMENTA, VISUAL_CAMPOS, after_fix, after_gates,
    com_visual, failures_text, fix, fix_sem_ligacao, gates, history_text, human_changes_text, issue_atual, passagem_text, replan,
    revisao_paralela, revisor_junto, visual_inconclusiva,
)
from .grafo_revisao import (  # noqa: E402, F401
    APROVACAO_PADRAO, APROVACOES, ARQUIVOS_DO_GERENTE, CONFIANCA_BLOQUEIO, CRITIQUE_DIFF_MAX, EVIDENCIA_PAUSA_S,
    EVIDENCIA_REPETICOES, REVISOR_AUTO, REVISOR_LEVE, REVISOR_LEVE_TURNOS, REVISOR_PASSADAS,
    REVISOR_INFRA_TENTATIVAS, REVISOR_VERIFICAR_SEGURANCA, _gerente, _ticket, after_critique, after_review, aprovacao_automatica,
    aprovado_por_delegacao, blocking_findings, critique, critique_text, evidence, importantes_pedindo_mudanca,
    normalizar_achados, pedido_da_revisao, pr_de_outra_pessoa, review, reviewer_for, revisao_concluida,
    revisor_passadas, revisor_roteado, rodar_revisor, score,
)
from .grafo_auditoria import after_auditoria, auditar, auditoria  # noqa: E402, F401
from .grafo_dividir import after_dividir, dividir  # noqa: E402, F401
from . import grafo_puro  # noqa: E402
from .grafo_entrega import (  # noqa: E402, F401
    ATUALIZAR_NO_DELIVER, ENSAIOS_MAX, ENSAIO_S, ESPERA_MERGEABLE_S, ESPERA_VEZ_S, JUNTAR_COM_GATES,
    MANIFESTO_PRINCIPAL_S, SEM_COLISAO_GERENTE, SEM_COLISAO_UNIAO, VEZ_POR_ARQUIVO, _MANIFESTO_PRINCIPAL,
    after_deliver, app_of, arquivos_do_pr, colide_com_o_dono, continuacao_sem_pr, deliver, ensaiar_merge,
    esperar_a_vez, gates_do_juntado, gates_failed, job_branch, juntar_com_gates, juntar_item, juntar_vvpost, manifesto_da_principal,
    sem_colisao, vagas_da_principal, vvcloud_of,
)
from .grafo_fim import critique_md, pr_body, rejected, screenshots_md, superseded  # noqa: E402, F401


# Depois da entrega, o deploy é de uma extensão (extensoes.implantacao; a do VVCloud é ext_vvcloud.py). Os nós ficam no
# grafo sempre, para os checkpoints de quem já estava neles; sem extensão, after_deliver nunca chega aqui.
def release(state: State) -> State:
    return extensoes.pronto().implantacao.release(state)


def after_release(state: State) -> str:
    return extensoes.pronto().implantacao.after_release(state)


def production(state: State) -> State:
    return extensoes.pronto().implantacao.production(state)


def promote(job: dict, repo: dict, delivery: dict, branches: dict, app: bool = False) -> None:
    extensoes.pronto().implantacao.promote(job, repo, delivery, branches, app=app)

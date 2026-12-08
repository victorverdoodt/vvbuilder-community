"""Mecanismo "compactar": o Fixer só continua a sessão anterior enquanto o contexto dela couber num limite, e começa uma
sessão nova quando o modelo muda. A sessão nova leva o que já ia junto: a passagem entre etapas, o caderno do item, o
plano, as falhas e o histórico das rodadas.

Por quê: a sessão retomada relê o histórico inteiro em todo turno. No job 186, o fix-1 leu 423K tokens do cache e o
fix-2 em Opus leu 676K e custou US$ 0,91; os itens do DW3 com 15 rodadas acumulam bem mais. A estimativa (não medida) é
de 25 a 40 % a menos no custo dos fix longos. O risco é perder um detalhe que só estava no histórico, por isso o
mecanismo entrou desligado até ganhar no benchmark sintético (a única receita sem regressão em nenhum tipo, vvbuilder#279):
ligado por padrão desde 06/11, com a aprovação do Victor; a regra "mecanismos": {"compactar": false} desliga por repositório.

O contexto vem do worker (agent_runs.data.contexto, os tokens de entrada com o cache do último pedido ao modelo, no
Claude Code e no OpenCode). Sem ele (Codex, Gemini, execução antiga), a conta é 2 x entrada total / turnos: numa sessão
que cresce em linha reta, a média dos pedidos é metade do último. O limite é a regra "compactar_limite" (o padrão,
LIMITE). Antes, a sessão só era descartada quando mudava a CLI (grafo_despacho.dispatch).
"""

from __future__ import annotations

import re

from . import db, esteira

# 300K desde 10/11 (era 60K). Com 60K, abaixo do p25 do contexto do Fixer do DW3 (109K), nenhum dos 81 fix depois de
# 07/11 retomou a sessão, e o fix_delta nunca valeu lá. Nos 14 dias até 10/11, a sessão nova por compactar (n=52) bateu
# no teto de turnos em 50 % (a retomada, em 3 %), passou nos gates seguintes em 39 % (71 %) e leu o dobro de entrada (14,3M
# contra 7,0M de mediana), em todas as faixas de contexto da rodada anterior. Não é experimento (as retomadas são quase
# todas de antes de 06/11, com outros modelos), mas a direção é a mesma em toda faixa. Com 300K, cerca de metade dos fix
# do DW3 retoma; a sessão que passou disso (a retomada termina perto de 445K) começa nova. Por faixa do contexto da rodada
# anterior (n; gates seguintes passaram), retomou x compactou: 60-120K 19, 78 % x 10, 50 %; 120-200K 22, 82 % x 9, 44 %;
# acima de 200K 146, 65 % x 27, 35 %. Parte da diferença é dificuldade (a sessão que estoura é a do item difícil): a lente
# retomada x nova (sessao.py) acompanha teto, gates seguintes e custo nas duas semanas depois de 10/11, e se a entrega não
# subir com menos sessões novas, o limite volta. O sintético conta o recomeço na entrega desde 10/11 (sintetico.CAUSAL,
# Q_SESSAO_NOVA): nas receitas compactar_60k, 150k e 300k, com metade da diferença do DW3 atribuída ao recomeço, 300K tem
# o maior valor no DW3 e no operador, e 60K (sessão nova toda rodada) perde entrega; com 25 a 100 %, 300K segue à frente.
LIMITE = 300_000
FAMILIAS = ("opus", "sonnet", "haiku", "fable", "deepseek", "gpt", "gemini", "kimi", "glm", "qwen")
# O contexto medido nunca passa da janela do modelo: num de 200K, 300K não dispararia e a CLI compactaria sozinha, sem
# medida. O limite vale até FRACAO_JANELA da janela da família (o "[1m]" no nome é a janela de 1M); sem a família
# conhecida, JANELA_PADRAO.
JANELAS = {"opus": 200_000, "sonnet": 200_000, "haiku": 200_000, "fable": 200_000, "deepseek": 1_000_000,
           "gpt": 400_000, "gemini": 1_000_000, "kimi": 256_000, "glm": 200_000, "qwen": 256_000}
JANELA_PADRAO = 200_000
FRACAO_JANELA = 0.7


def janela(modelo: str | None) -> int:
    if modelo and re.search(r"\[1m\]|-1m\b", modelo.lower()):
        return 1_000_000
    return JANELAS.get(familia(modelo), JANELA_PADRAO) if modelo else JANELA_PADRAO


def limite(repo: str | None, modelo: str | None = None) -> int:
    try:
        base = max(1000, int(esteira.regras(repo).get("compactar_limite") or LIMITE))
    except (TypeError, ValueError):
        base = LIMITE
    return min(base, int(janela(modelo) * FRACAO_JANELA))


def contexto(run: dict) -> int | None:
    """Os tokens que o próximo turno da sessão relê: o medido pelo worker ou a estimativa pelos totais."""
    medido = (run.get("data") or {}).get("contexto") if isinstance(run.get("data"), dict) else None
    if isinstance(medido, (int, float)) and medido > 0:
        return int(medido)
    total = sum(int(run.get(k) or 0) for k in ("input_tokens", "cache_read_tokens", "cache_creation_tokens"))
    turnos = int(run.get("turns") or 0)
    return 2 * total // turnos if total and turnos else None


def familia(modelo: str | None) -> str:
    m = (modelo or "").lower().rsplit("/", 1)[-1]
    return next((f for f in FAMILIAS if f in m), re.sub(r"[-_.:]?(\d{6,}|latest)$", "", m))


def motivo(run: dict | None, modelo: str | None, teto: int) -> str | None:
    """Por que a sessão não continua (None: continua). run é a última execução da sessão; modelo, o deste passo."""
    if not run:
        return None
    if modelo and run.get("model") and familia(modelo) != familia(run["model"]):
        return f"o modelo mudou ({run['model']} para {modelo})"
    c = contexto(run)
    if c is not None and c > teto:
        return f"o contexto da sessão chegou a {c // 1000}K tokens (limite {teto // 1000}K)"
    return None


def ultima_execucao(job_id: int, sessao: str) -> dict | None:
    return db.one("""SELECT model, turns, input_tokens, cache_read_tokens, cache_creation_tokens, data FROM agent_runs
                     WHERE job_id = %s AND data->>'session' = %s ORDER BY id DESC LIMIT 1""", job_id, sessao)


def aplicar(job: dict, key: str, extra: dict, modelo: str | None) -> dict:
    """O payload do Fixer sem o "resume" quando a sessão não deve continuar, com o evento do porquê."""
    sessao = extra.get("resume")
    if not sessao:
        return extra
    try:
        ultima = ultima_execucao(job["id"], str(sessao))
        porque = motivo(ultima, modelo, limite(job.get("repo"), modelo or (ultima or {}).get("model")))
    except Exception as e:  # noqa: BLE001 (a conta ajuda, mas não segura o passo: sem ela, a sessão continua como antes)
        db.log("compactar", f"job #{job['id']}: {key}: contexto da sessão não lido: {e}", "warn")
        return extra
    if not porque:
        return extra
    db.event(job["id"], "info", f"{key}: sessão nova em vez de continuar a anterior: {porque}. Vão a passagem, o caderno "
                                "e o histórico das rodadas.", key)
    return {**extra, "resume": None, "compactado": porque}

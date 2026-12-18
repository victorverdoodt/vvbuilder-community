"""Só o relay opera: com o relay ativo, toda etapa com LLM cuja escolha é automática vai para o chat (acp-relay).

Decisão do Victor (Relay v2): quem conduz pelo chat não quer que um passo escape para outra CLI só porque ninguém
escolheu agente. A regra relay_modo (tabela de regras do painel, como default_agent) diz quando:

    auto       (o padrão) ativo enquanto alguém usa o relay: uma chamada do lado do painel em /api/relay/* nos últimos
               RELAY_OCIOSO_S (a conferência agendada do chat chama /api/relay/estado; relay_api grava a hora), ou
               enquanto a campainha do VVPost está ligada e o agente respondeu ao teste dela (a vigia diz isso a cada
               leitura de /api/relay/vigia com campainha=1, que vale por CAMPAINHA_S)
    ligado     sempre ativo
    desligado  nunca

Ativo, e com a capacidade acp-relay pronta num worker online, a escolha automática vira "acp-relay": o agente de um
trabalho novo sem agente (esteira.agente_padrao: o job, a conversa e o projeto sem agente, com o default_agent de
fábrica), o Revisor "auto" (graph.reviewer_for) e o roteador "auto" em todas as etapas (roteador.escolher). Escolha
explícita continua valendo: o agente do job, do projeto ou da esteira, o default_agent gravado diferente do "simulado",
o Revisor nomeado. Sem o worker com o relay pronto, tudo fica como antes.

A última chamada fica numa linha só (relay_visto), gravada no máximo a cada VISTO_INTERVALO_S: as réplicas do
orquestrador leem a mesma hora, e a espera longa do chat não vira uma escrita por pedido.

A vigia do VVPost (GET /api/relay/vigia) não conta como uso: ela lê a fila para tocar a campainha, não conduz nada. Com
a campainha ligada, ela grava a hora em relay_visto.campainha: um agente que a campainha acorda vai pegar a etapa, então
o trabalho sem agente vai ao relay mesmo sem nenhuma chamada do chat nas últimas horas.
"""

from __future__ import annotations

from . import db

RELAY = "acp-relay"
MODOS = ("auto", "ligado", "desligado")
# O relay sem nenhuma chamada do painel por tanto tempo deixa de contar como ativo no modo auto (2 h, como o
# RELAY_OCIOSO_S do kit cli-relay: o chat parado por esse tempo também encerra o passo).
RELAY_OCIOSO_S = 7200
# De quanto em quanto tempo a hora da última chamada se grava de novo.
VISTO_INTERVALO_S = 30
# A campainha conta como ativa por tanto tempo depois da última leitura da vigia com campainha=1 (a vigia lê a cada
# poucos segundos; o VVPost fechado ou a campainha desligada param de renovar).
CAMPAINHA_S = 180

SCHEMA = """
CREATE TABLE IF NOT EXISTS relay_visto (
  id smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  em timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE relay_visto ADD COLUMN IF NOT EXISTS campainha timestamptz;
"""


def init() -> None:
    db.script(SCHEMA)


def visto() -> None:
    """Uma chamada do lado do painel em /api/relay/*: o relay está em uso. Falhar aqui não derruba o pedido."""
    try:
        db.q("""INSERT INTO relay_visto (id, em) VALUES (1, now()) ON CONFLICT (id) DO UPDATE SET em = now()
                WHERE relay_visto.em < now() - make_interval(secs => %s)""", VISTO_INTERVALO_S)
    except Exception:  # noqa: BLE001 - a tabela ainda não existe (orquestrador velho no meio da troca) ou o banco piscou
        pass


def campainha() -> None:
    """A vigia do VVPost com a campainha ligada e o agente que respondeu ao teste: o relay conta como ativo no auto por
    CAMPAINHA_S. Sem tocar em `em` (a hora do uso do chat). Falhar aqui não derruba a leitura."""
    try:
        db.q("""INSERT INTO relay_visto (id, em, campainha) VALUES (1, now() - make_interval(secs => %s), now())
                ON CONFLICT (id) DO UPDATE SET campainha = now()
                WHERE relay_visto.campainha IS NULL OR relay_visto.campainha < now() - make_interval(secs => %s)""",
             RELAY_OCIOSO_S + 1, VISTO_INTERVALO_S)
    except Exception:  # noqa: BLE001 - a coluna ainda não existe (orquestrador velho no meio da troca) ou o banco piscou
        pass


def modo(s: dict | None = None) -> str:
    m = (s if s is not None else db.settings()).get("relay_modo") or "auto"
    return m if m in MODOS else "auto"


def ativo(s: dict | None = None) -> bool:
    m = modo(s)
    if m != "auto":
        return m == "ligado"
    try:
        return db.one("""SELECT 1 AS ok FROM relay_visto WHERE em > now() - make_interval(secs => %s)
                         OR campainha > now() - make_interval(secs => %s)""", RELAY_OCIOSO_S, CAMPAINHA_S) is not None
    except Exception:  # noqa: BLE001 - sem a hora, o relay não está em uso
        return False


def pronto(caps: dict | None = None) -> bool:
    """A capacidade acp-relay pronta (instalada e configurada) num worker online (roteador.prontos)."""
    if caps is None:
        from . import roteador
        try:
            caps = roteador.prontos(None)
        except Exception:  # noqa: BLE001
            return False
    return RELAY in caps


def automatico(caps: dict | None = None) -> bool:
    """A escolha automática vai para o relay? Ativo e pronto. O pronto vem antes: sem o kit, nem lê a regra."""
    try:
        return pronto(caps) and ativo()
    except Exception:  # noqa: BLE001 - na dúvida, a escolha de antes
        return False


def estado() -> dict:
    """O que GET /api/relay/estado acrescenta: o modo gravado e se o relay está ativo agora."""
    s = db.settings()
    return {"modo": modo(s), "ativo": ativo(s)}


def gravar(m: str) -> dict:
    if m not in MODOS:
        raise ValueError(f"modo do relay: {', '.join(MODOS)}")
    db.q("INSERT INTO settings (key, value) VALUES ('relay_modo', %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", db.j(m))
    db.log("relay", f"modo do relay: {m}")
    return estado()

"""Jobs agendados: um prompt com uma expressão cron que vira job pela entrada de tickets.

Victor, 09/12, item 5 dos aprendizados do Orca. A agenda é uma fonte de tickets (ticket_sources.kind = 'agenda') de um
repositório: no horário, o líder cria o job pelo mesmo tickets.create_job_from_ticket das issues, com as regras da aba
"Agentes e regras" (agente, max_fixes, aprovação) e o mesmo grafo. Servem as tarefas que ninguém abre como issue:
atualizar as dependências à noite, varrer os testes instáveis uma vez por semana (GET /api/agendas/modelos).

O disparo respeita a recuperação só com prova (parada.py):

    disjuntor aberto     a cadeia da agenda (agenda-<id>: os jobs dela contam juntos) tem o disjuntor aberto. Só a pessoa
                         reabre (POST /api/disjuntores/{id}/reabrir ou o Retomar do job); até lá a agenda pula.
    estado desconhecido  um passo de um job da agenda está sem prova de que parou (tasks.desconhecido_em). Criar outro
                         job poria dois agentes na mesma branch de dependências; a agenda pula até a prova chegar.
    anterior rodando     o job do disparo anterior ainda não terminou: a agenda não sobrepõe execuções.

O disparo pulado fica em agenda_disparos com o motivo, e a próxima volta é a do cron seguinte. Horários perdidos (o
orquestrador fora do ar) viram um disparo só, o do horário vencido mais recente; nunca uma rajada. O horário vencido
ocupa o external_id do ticket (agenda:AAAA-MM-DDTHH:MM, no fuso da agenda), então a mesma volta não cria dois jobs nem
com duas réplicas.

    GET    /api/agendas                  as agendas, com a próxima volta, o último disparo e o disjuntor
    GET    /api/agendas/modelos          dependências à noite e varredura de testes instáveis, para começar
    POST   /api/agendas                  cria ({repo_id, nome, cron, prompt, fuso?, agent?, labels?, enabled?})
    PATCH  /api/agendas/{id}             muda os campos dados
    DELETE /api/agendas/{id}             apaga a agenda (os jobs ficam)
    POST   /api/agendas/{id}/disparar    dispara agora, com as mesmas regras
    GET    /api/agendas/{id}/disparos    os últimos disparos, com o job ou o motivo do pulo
    GET    /api/agendas/cron?expr=&fuso= as próximas voltas de uma expressão, para conferir antes de gravar

Cron de cinco campos (minuto, hora, dia do mês, mês, dia da semana; 0 e 7 são domingo), com *, listas, faixas e
passos (*/15, 1-5, 0,30), e os atalhos @hourly, @daily, @nightly (03:00), @weekly e @monthly. Com dia do mês e dia
da semana restritos, vale qualquer um dos dois, como no cron.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db

router = APIRouter()

TICK_S = 30
FUSO = "America/Sao_Paulo"
KIND = "agenda"
DIAS_BUSCA = 366 * 5     # até onde procurar a próxima volta (o 29 de fevereiro cabe; o limite só evita laço sem fim)
ATALHOS = {"@hourly": "0 * * * *", "@daily": "0 0 * * *", "@midnight": "0 0 * * *", "@nightly": "0 3 * * *",
           "@weekly": "0 0 * * 0", "@monthly": "0 0 1 * *", "@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *"}
LIMITES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
NOMES_CAMPOS = ("minuto", "hora", "dia do mês", "mês", "dia da semana")

SCHEMA = """
CREATE TABLE IF NOT EXISTS agenda_disparos (
  id bigserial PRIMARY KEY,
  source_id int NOT NULL REFERENCES ticket_sources(id) ON DELETE CASCADE,
  slot text NOT NULL,
  job_id int REFERENCES jobs(id) ON DELETE SET NULL,
  pulado text,
  por text NOT NULL DEFAULT 'cron',
  em timestamptz NOT NULL DEFAULT now(),
  UNIQUE (source_id, slot)
);
CREATE INDEX IF NOT EXISTS agenda_disparos_fonte ON agenda_disparos (source_id, id DESC);
"""

MODELOS = [
    {"id": "dependencias", "nome": "Dependências à noite", "cron": "0 3 * * 1-5",
     "prompt": "Atualize as dependências do repositório para as versões mais novas compatíveis (patch e minor; major só "
               "quando a mudança for trivial e coberta pelos testes). Rode o build e os testes depois de cada grupo e deixe "
               "de fora, com uma linha no PR, o pacote que quebrar e não tiver correção pequena. Não mude código de produto "
               "além do que a atualização pedir. Se nada estiver desatualizado, diga isso e não abra PR.",
     "labels": ["vvbuilder:simples"]},
    {"id": "testes-instaveis", "nome": "Varredura de testes instáveis", "cron": "0 4 * * 6",
     "prompt": "Rode a suíte de testes cinco vezes seguidas e liste os testes que passaram em umas rodadas e falharam em "
               "outras. Para cada um, ache a causa (ordem, tempo, fuso, rede, estado compartilhado) e corrija o teste ou o "
               "código. Nunca pule, desligue ou coloque um teste em quarentena para ficar verde. Se nenhum teste oscilar, "
               "diga isso e não abra PR.",
     "labels": []},
]


# ------------------------------------------------------------------ cron

def _campo(texto: str, i: int) -> frozenset[int]:
    lo, hi = LIMITES[i]
    out: set[int] = set()
    for parte in texto.split(","):
        base, _, passo_txt = parte.partition("/")
        passo = 1
        if passo_txt:
            if not passo_txt.isdigit() or int(passo_txt) < 1:
                raise ValueError(f"{NOMES_CAMPOS[i]}: passo inválido em '{parte}'")
            passo = int(passo_txt)
        if base == "*":
            a, b = lo, hi
        elif "-" in base:
            x, _, y = base.partition("-")
            if not (x.isdigit() and y.isdigit()):
                raise ValueError(f"{NOMES_CAMPOS[i]}: faixa inválida em '{parte}'")
            a, b = int(x), int(y)
        elif base.isdigit():
            a = int(base)
            b = hi if passo_txt else a
        else:
            raise ValueError(f"{NOMES_CAMPOS[i]}: '{parte}' não é número, faixa nem *")
        if a < lo or b > hi or a > b:
            raise ValueError(f"{NOMES_CAMPOS[i]}: '{parte}' fora de {lo}-{hi}")
        out.update(range(a, b + 1, passo))
    if i == 4 and 7 in out:  # 7 também é domingo
        out = (out - {7}) | {0}
    return frozenset(out)


def analisar(expr: str) -> dict:
    """A expressão cron em conjuntos de valores. ValueError com a frase do que está errado."""
    texto = ATALHOS.get(expr.strip().lower(), expr.strip())
    partes = texto.split()
    if len(partes) != 5:
        raise ValueError("a expressão cron tem cinco campos: minuto hora dia-do-mês mês dia-da-semana (ou @daily, @nightly...)")
    c = [_campo(p, i) for i, p in enumerate(partes)]
    return {"min": sorted(c[0]), "hora": sorted(c[1]), "dia": c[2], "mes": c[3], "sem": c[4],
            "dia_livre": partes[2] == "*", "sem_livre": partes[4] == "*"}


def _dia_vale(c: dict, d: datetime) -> bool:
    if d.month not in c["mes"]:
        return False
    no_mes, na_semana = d.day in c["dia"], (d.isoweekday() % 7) in c["sem"]
    if c["dia_livre"] or c["sem_livre"]:
        return no_mes and na_semana
    return no_mes or na_semana  # os dois restritos: vale qualquer um, como no cron


def fuso(nome: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(nome or FUSO)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(f"fuso desconhecido: {nome}") from e


def proxima(expr: str, depois: datetime, tz: str | None = None) -> datetime:
    """A primeira volta estritamente depois de `depois` (com fuso), em UTC."""
    c, z = analisar(expr), fuso(tz)
    local = depois.astimezone(z).replace(second=0, microsecond=0, tzinfo=None) + timedelta(minutes=1)
    dia = local.replace(hour=0, minute=0)
    for _ in range(DIAS_BUSCA):
        if _dia_vale(c, dia):
            for h in c["hora"]:
                for m in c["min"]:
                    t = dia.replace(hour=h, minute=m)
                    if t >= local:
                        return t.replace(tzinfo=z).astimezone(timezone.utc)
        dia += timedelta(days=1)
    raise ValueError("a expressão cron não tem volta nos próximos cinco anos")


def proximas(expr: str, depois: datetime, tz: str | None = None, n: int = 3) -> list[datetime]:
    out, t = [], depois
    for _ in range(n):
        t = proxima(expr, t, tz)
        out.append(t)
    return out


def slot(quando: datetime, tz: str | None) -> str:
    """O nome da volta no fuso da agenda: o external_id do ticket é agenda:<slot>."""
    return quando.astimezone(fuso(tz)).strftime("%Y-%m-%dT%H:%M")


# ------------------------------------------------------------------ as regras do disparo

def cadeia(source_id: int) -> str:
    """A cadeia dos jobs da agenda no disjuntor (parada.sql_cadeia)."""
    return f"agenda-{source_id}"


def _jobs_da_agenda(source_id: int) -> str:
    return f"j.ticket->>'kind' = '{KIND}' AND j.ticket->>'source_id' = '{int(source_id)}'"


def bloqueio(source_id: int) -> str | None:
    """Por que a agenda não pode criar job agora, ou None. A ordem é a da gravidade: o disjuntor só a pessoa resolve."""
    from . import tickets

    d = db.one("SELECT id, key, falhas FROM disjuntores WHERE cadeia = %s AND reaberto_em IS NULL", cadeia(source_id))
    if d:
        return (f"disjuntor aberto na cadeia {cadeia(source_id)} ({d['falhas']} falhas de início em {d['key']}); só uma pessoa "
                f"reabre (POST /api/disjuntores/{d['id']}/reabrir ou o Retomar do job)")
    t = db.one(f"""SELECT t.id, t.key, t.job_id FROM tasks t JOIN jobs j ON j.id = t.job_id
                   WHERE {_jobs_da_agenda(source_id)} AND t.desconhecido_em IS NOT NULL ORDER BY t.id LIMIT 1""")
    if t:
        return (f"o passo {t['key']} do job #{t['job_id']} está em estado desconhecido (sem prova de que o agente parou); "
                f"a agenda espera a prova ou a confirmação em POST /api/tasks/{t['id']}/parou")
    j = db.one(f"SELECT j.id, j.status FROM jobs j WHERE {_jobs_da_agenda(source_id)} AND NOT (j.status = ANY(%s)) ORDER BY j.id DESC LIMIT 1",
               list(tickets.FINISHED))
    if j:
        return f"o job #{j['id']} do disparo anterior ainda não terminou ({j['status']}); a agenda não sobrepõe execuções"
    return None


def disparar(fonte: dict, quando: datetime, start: Callable[[int], None], por: str = "cron") -> dict:
    """Uma volta da agenda: cria o job pela entrada de tickets ou registra o pulo. fonte: a linha de ticket_sources com
    o nome do repositório (name). Devolve {slot, job_id} ou {slot, pulado}."""
    from . import tickets

    cfg = fonte["config"] or {}
    s = slot(quando, cfg.get("fuso"))
    if por != "cron":
        s = f"{s}-{por[:20]}"
    ja = db.one("SELECT job_id, pulado FROM agenda_disparos WHERE source_id = %s AND slot = %s", fonte["id"], s)
    if ja:
        return {"slot": s, "job_id": ja["job_id"], "pulado": ja["pulado"], "repetido": True}
    motivo = bloqueio(fonte["id"])
    if motivo:
        db.q("INSERT INTO agenda_disparos (source_id, slot, pulado, por) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
             fonte["id"], s, motivo, por)
        db.log("agenda", f"agenda {fonte['id']} ({cfg.get('nome')}) pulou {s}: {motivo}", "warn")
        return {"slot": s, "pulado": motivo}
    nome = cfg.get("nome") or f"agenda {fonte['id']}"
    corpo = (f"{cfg.get('prompt') or ''}\n\nJob agendado: {nome} (cron `{cfg.get('cron')}`, {cfg.get('fuso') or FUSO}), "
             f"volta {s.replace('T', ' ')}.")
    job_id = tickets.create_job_from_ticket({"id": fonte["id"], "kind": KIND, "config": cfg}, {"name": fonte["name"]},
                                            f"agenda:{s}", None, f"{nome} ({s.replace('T', ' ')})", corpo, start,
                                            labels=list(cfg.get("labels") or []) or None)
    db.q("INSERT INTO agenda_disparos (source_id, slot, job_id, por) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
         fonte["id"], s, job_id, por)
    return {"slot": s, "job_id": job_id}


def _fontes(source_id: int | None = None) -> list[dict]:
    return db.q(f"""SELECT s.id, s.config, s.enabled, s.last_poll_at, s.last_error, s.repo_id, r.name FROM ticket_sources s
                    JOIN repos r ON r.id = s.repo_id WHERE s.kind = '{KIND}' AND (%s::int IS NULL OR s.id = %s::int)
                    ORDER BY s.id""", source_id, source_id)


def tick(start: Callable[[int], None], agora: datetime | None = None) -> list[dict]:
    """A volta do líder: cada agenda ligada cuja próxima volta venceu dispara (ou pula) uma vez e marca a seguinte."""
    agora = agora or datetime.now(timezone.utc)
    feitos = []
    for f in _fontes():
        if not f["enabled"]:
            continue
        cfg = f["config"] or {}
        try:
            prox = datetime.fromisoformat(cfg["proxima"]) if cfg.get("proxima") else None
            if prox is None:  # agenda sem próxima (criada à mão no banco): começa da próxima volta, sem disparar
                db.q("UPDATE ticket_sources SET config = config || %s WHERE id = %s",
                     db.j({"proxima": proxima(cfg["cron"], agora, cfg.get("fuso")).isoformat()}), f["id"])
                continue
            if prox > agora:
                continue
            r = disparar(f, prox, start)
            # A seguinte conta de agora: as voltas perdidas com o orquestrador fora viraram esta só.
            db.q("UPDATE ticket_sources SET config = config || %s, last_poll_at = now(), last_error = NULL WHERE id = %s",
                 db.j({"proxima": proxima(cfg["cron"], agora, cfg.get("fuso")).isoformat()}), f["id"])
            feitos.append({"source_id": f["id"], **r})
        except Exception as e:  # noqa: BLE001
            db.q("UPDATE ticket_sources SET last_poll_at = now(), last_error = %s WHERE id = %s", str(e)[:1000], f["id"])
            db.log("agenda", f"agenda {f['id']}: {e}", "error")
    return feitos


# ------------------------------------------------------------------ API

class AgendaInput(BaseModel):
    repo_id: int
    nome: str = Field(min_length=1, max_length=120)
    cron: str = Field(min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=20000)
    fuso: str = Field(default=FUSO, max_length=60)
    agent: str | None = Field(default=None, max_length=60)
    labels: list[str] = Field(default_factory=list, max_length=10)
    enabled: bool = True


class AgendaPatch(BaseModel):
    nome: str | None = Field(default=None, min_length=1, max_length=120)
    cron: str | None = Field(default=None, min_length=1, max_length=120)
    prompt: str | None = Field(default=None, min_length=1, max_length=20000)
    fuso: str | None = Field(default=None, max_length=60)
    agent: str | None = Field(default=None, max_length=60)
    labels: list[str] | None = Field(default=None, max_length=10)
    enabled: bool | None = None


def _validar(cron: str, tz: str) -> datetime:
    try:
        return proxima(cron, datetime.now(timezone.utc), tz)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _vista(f: dict) -> dict:
    cfg = f["config"] or {}
    ultimo = db.one("SELECT slot, job_id, pulado, por, em FROM agenda_disparos WHERE source_id = %s ORDER BY id DESC LIMIT 1", f["id"])
    d = db.one("SELECT id, key, falhas, aberto_em FROM disjuntores WHERE cadeia = %s AND reaberto_em IS NULL", cadeia(f["id"]))
    return {"id": f["id"], "repo_id": f["repo_id"], "repo": f["name"], "enabled": f["enabled"], "nome": cfg.get("nome"),
            "cron": cfg.get("cron"), "fuso": cfg.get("fuso") or FUSO, "prompt": cfg.get("prompt"), "agent": cfg.get("agent"),
            "labels": cfg.get("labels") or [], "proxima": cfg.get("proxima") if f["enabled"] else None,
            "ultimo": ultimo, "disjuntor": d, "last_error": f["last_error"], "cadeia": cadeia(f["id"])}


def _uma(source_id: int) -> dict:
    rows = _fontes(source_id)
    if not rows:
        raise HTTPException(404, "Agenda não encontrada.")
    return rows[0]


@router.get("/api/agendas")
def listar_agendas():
    """As agendas, com a próxima volta, o último disparo e o disjuntor aberto da cadeia delas."""
    return [_vista(f) for f in _fontes()]


@router.get("/api/agendas/modelos")
def modelos_agenda():
    """Modelos para começar: dependências à noite e varredura de testes instáveis."""
    return MODELOS


@router.get("/api/agendas/cron")
def conferir_cron(expr: str, fuso: str = FUSO):
    """As três próximas voltas da expressão, em UTC e no fuso dado."""
    try:
        vs = proximas(expr, datetime.now(timezone.utc), fuso)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"proximas": [v.isoformat() for v in vs], "local": [slot(v, fuso).replace("T", " ") for v in vs]}


@router.post("/api/agendas", status_code=201)
def criar_agenda(body: AgendaInput):
    """Cria a agenda no repositório; a primeira volta é a próxima do cron, sem disparar o que já passou."""
    if db.one("SELECT id FROM repos WHERE id = %s", body.repo_id) is None:
        raise HTTPException(400, "Repositório não encontrado.")
    prox = _validar(body.cron, body.fuso)
    cfg = {"nome": body.nome, "cron": body.cron.strip(), "fuso": body.fuso, "prompt": body.prompt,
           "labels": [l.strip() for l in body.labels if l.strip()], "proxima": prox.isoformat(),
           **({"agent": body.agent} if body.agent else {})}
    row = db.one("INSERT INTO ticket_sources (kind, repo_id, config, enabled) VALUES (%s, %s, %s, %s) RETURNING id",
                 KIND, body.repo_id, db.j(cfg), body.enabled)
    db.log("agenda", f"agenda {row['id']} ({body.nome}) criada: {body.cron} ({body.fuso})")
    return _vista(_uma(row["id"]))


@router.patch("/api/agendas/{source_id}")
def mudar_agenda(source_id: int, body: AgendaPatch):
    """Muda os campos dados; mudar o cron ou o fuso, ou religar, recalcula a próxima volta a partir de agora."""
    f = _uma(source_id)
    cfg = f["config"] or {}
    patch = {k: v for k, v in body.model_dump(exclude={"enabled"}).items() if v is not None}
    if "labels" in patch:
        patch["labels"] = [l.strip() for l in patch["labels"] if l.strip()]
    if "cron" in patch or "fuso" in patch or (body.enabled and not f["enabled"]):
        # A próxima volta recomeça de agora: ligar de novo não dispara o que venceu desligado.
        patch["proxima"] = _validar(patch.get("cron", cfg.get("cron")), patch.get("fuso", cfg.get("fuso"))).isoformat()
    if patch:
        db.q("UPDATE ticket_sources SET config = config || %s WHERE id = %s", db.j(patch), source_id)
    if body.enabled is not None:
        db.q("UPDATE ticket_sources SET enabled = %s WHERE id = %s", body.enabled, source_id)
    return _vista(_uma(source_id))


@router.delete("/api/agendas/{source_id}")
def apagar_agenda(source_id: int):
    """Apaga a agenda e o histórico de disparos; os jobs que ela criou ficam."""
    _uma(source_id)
    # Os jobs ficam; os tickets e os disparos saem com a fonte (ON DELETE CASCADE).
    db.q("UPDATE jobs SET ticket = ticket || '{\"agenda_apagada\": true}'::jsonb WHERE ticket->>'kind' = %s AND ticket->>'source_id' = %s",
         KIND, str(source_id))
    db.q("DELETE FROM tickets WHERE source_id = %s", source_id)
    db.q("DELETE FROM ticket_sources WHERE id = %s AND kind = %s", source_id, KIND)
    return {"ok": True}


class QuemDispara(BaseModel):
    por: str = Field(default="manual", max_length=120)


@router.post("/api/agendas/{source_id}/disparar")
def disparar_agenda(source_id: int, body: QuemDispara | None = None):
    """Dispara fora do horário, com as mesmas regras (o disjuntor e o desconhecido valem)."""
    from . import conducao

    f = _uma(source_id)
    r = disparar(f, datetime.now(timezone.utc), lambda job_id: conducao.start(job_id, None),
                 por=(body or QuemDispara()).por.strip() or "manual")
    if r.get("pulado") and not r.get("repetido"):
        raise HTTPException(409, f"A agenda não disparou: {r['pulado']}.")
    return r


@router.get("/api/agendas/{source_id}/disparos")
def disparos_agenda(source_id: int, limite: int = 50):
    """Os últimos disparos: o job criado ou o motivo do pulo (disjuntor, estado desconhecido, anterior rodando)."""
    _uma(source_id)
    return db.q("""SELECT d.slot, d.job_id, d.pulado, d.por, d.em, j.status AS job_status FROM agenda_disparos d
                   LEFT JOIN jobs j ON j.id = d.job_id WHERE d.source_id = %s ORDER BY d.id DESC LIMIT %s""",
                source_id, max(1, min(limite, 200)))


def init(start: Callable[[int], None]) -> None:
    from . import replicas

    db.script(SCHEMA)
    replicas.leader_loop("agenda", lambda: tick(start), TICK_S)

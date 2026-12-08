"""A recuperação do worker que sumiu, antes de chamar o dono (alerta_parado.py). Victor, 28/11: "Não podemos tentar uma
recuperação do worker antes de me acionar".

O orquestrador (na VM) não alcança a máquina do worker (o PC): ele só devolve os passos presos para a fila e pede o
reinício, e quem reinicia é o vigia local da máquina (scripts/vigia-worker.sh), que consulta o pedido e faz
`docker restart` do mesmo contêiner, com a mesma imagem. Nada aqui atualiza imagem, apaga imagem ou volume, nem mexe no
Docker, no WSL ou na máquina: o reinício do contêiner é o mesmo que a política --restart unless-stopped faria se o
processo tivesse caído.

A escada, por episódio de job parado sem worker no ar (alerta_parado.plano):

    1. esperar o sinal voltar por alerta_worker_espera_min minutos (padrão 5): uma rede que piscou volta sozinha;
    2. devolver_fila: os passos que constam rodando num worker sem sinal voltam para a fila (api_worker.requeue_worker,
       o mesmo do boot do worker), para a própria máquina quando voltar ou para outra que a regra "workers" da esteira do
       repositório deixe pegar (o claim é o de sempre: nada passa por cima da regra);
    3. liberar_drenagem: a drenagem deixada por um script automático (AUTOMATICOS, como o atualizar.sh cujo DELETE não
       chegou) sai; a de uma pessoa (painel ou outro autor) e a fixa ficam;
    4. pedir_reinicio: o pedido de reinício dos workers que sumiram há menos de um dia, no máximo
       alerta_worker_reinicios_max vezes (padrão 2), com alerta_espaco_min minutos entre um e outro;
    5. se nenhum worker voltou, o dono é chamado, com o que foi tentado.

    GET  /api/worker/recuperacao?name=<nome>      o que o vigia local lê: o sinal, se há pedido de reinício e o número
    POST /api/worker/recuperacao/feito            o vigia local conta que reiniciou ({"name", "pedido", "por"})
    GET  /api/workers/{nome}/recuperacao          o mesmo, para o painel
    POST /api/workers/{nome}/recuperacao/feito    o mesmo, para o painel

As duas primeiras são da API dos workers, com a autenticação de sempre (worker_auth): o certificado mTLS da máquina
pareada, que só lê e marca o próprio pedido (o nome do certificado tem de ser o do pedido, como no heartbeat), ou o
token do worker do Compose. O vigia local as chama de dentro do contêiner do worker, com a credencial que já está lá
(docker exec), porque o painel público fica atrás do login (oauth2-proxy) e o vigia não guarda segredo nenhum.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from . import db, extensoes
from .api_worker import worker_auth

router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS worker_recuperacao (
  name text PRIMARY KEY,
  pedido int NOT NULL DEFAULT 0,
  pedido_em timestamptz,
  feito int NOT NULL DEFAULT 0,
  feito_em timestamptz,
  feito_por text
);
"""

# Quem drena sozinho: a drenagem deles que ficou para trás pode sair sem uma pessoa. A de qualquer outro autor (o
# painel, um nome de pessoa) fica.
AUTOMATICOS = ("atualizar.sh",)
SUMIU_H = 24  # o worker sem sinal há mais que isto não ganha pedido de reinício (máquina desligada de propósito)


def init() -> None:
    db.script(SCHEMA)


def _lease() -> int:
    from . import leases
    return leases.LEASE_S


def mortos() -> list[str]:
    """Os workers sem sinal dentro do lease que deram sinal no último dia, fora os de drenagem fixa (a máquina parada de
    propósito: o reinício a traria de volta)."""
    return [r["name"] for r in db.q(f"""SELECT name FROM workers w WHERE last_seen <= now() - make_interval(secs => {_lease()})
                                         AND last_seen > now() - make_interval(hours => %s)
                                         AND NOT EXISTS (SELECT 1 FROM drenagem d WHERE d.name = w.name AND d.fixa)
                                       ORDER BY name""", SUMIU_H)]


def drenados_auto() -> list[str]:
    """Os workers vivos parados só por uma drenagem automática que não é fixa."""
    from . import drenagem
    return [r["name"] for r in db.q(f"""SELECT w.name FROM workers w JOIN drenagem d ON d.name = w.name
                                         WHERE w.last_seen > now() - make_interval(secs => {_lease()})
                                           AND NOT d.fixa AND d.autor = ANY(%s) AND {drenagem.sql_drenando('w.name')}""",
                                     list(AUTOMATICOS))]


def presos() -> bool:
    return bool(db.one(f"""SELECT EXISTS (SELECT 1 FROM tasks t JOIN workers w ON w.name = t.worker WHERE t.status = 'running'
                                          AND w.last_seen <= now() - make_interval(secs => {_lease()})) AS x""")["x"])


def devolver_fila() -> list[str]:
    """Os passos que constam rodando nos workers sem sinal voltam para a fila (o requeue do boot do worker)."""
    from . import api_worker
    nomes = [r["name"] for r in db.q(f"""SELECT DISTINCT w.name FROM tasks t JOIN workers w ON w.name = t.worker
                                          WHERE t.status = 'running' AND w.last_seen <= now() - make_interval(secs => {_lease()})""")]
    for n in nomes:
        api_worker.requeue_worker(n)
        db.log("workers", f"{n} sem sinal: os passos que rodavam nele voltaram para a fila (job parado)", "warn")
    if not nomes:
        raise RuntimeError("nenhum passo preso num worker sem sinal")
    return nomes


def liberar_drenagem() -> list[str]:
    """Tira só a drenagem automática (AUTOMATICOS, não fixa) dos workers vivos parados por ela."""
    nomes = drenados_auto()
    for n in nomes:
        db.q("DELETE FROM drenagem WHERE name = %s AND NOT fixa AND autor = ANY(%s)", n, list(AUTOMATICOS))
        db.log("workers", f"{n}: a drenagem automática que ficou para trás saiu (job parado); volta a pegar task", "warn")
    if not nomes:
        raise RuntimeError("nenhuma drenagem automática para tirar")
    return nomes


def pedir_reinicio() -> list[str]:
    """Pede ao vigia local de cada worker sem sinal o reinício do contêiner (a mesma imagem). Devolve os pedidos."""
    nomes = mortos()
    for n in nomes:
        db.q("""INSERT INTO worker_recuperacao (name, pedido, pedido_em) VALUES (%s, 1, now())
                ON CONFLICT (name) DO UPDATE SET pedido = worker_recuperacao.pedido + 1, pedido_em = now()""", n)
        db.log("workers", f"{n} sem sinal: pedido o reinício do contêiner ao vigia local (job parado)", "warn")
    if not nomes:
        raise RuntimeError("nenhum worker sumido no último dia para reiniciar")
    return nomes


def consultar(name: str) -> dict:
    """O pedido de reinício do worker como o vigia local lê: reiniciar só quando há pedido novo e o worker segue sem sinal."""
    w = db.one("SELECT extract(epoch FROM now() - last_seen)::float AS s FROM workers WHERE name = %s", name)
    if w is None:
        raise HTTPException(404, "Worker desconhecido.")
    r = db.one("SELECT pedido, pedido_em, feito, feito_em FROM worker_recuperacao WHERE name = %s", name) or {}
    pedido, feito = int(r.get("pedido") or 0), int(r.get("feito") or 0)
    return {"worker": name, "sem_sinal_s": round(w["s"]), "no_ar": w["s"] < _lease(), "pedido": pedido, "feito": feito,
            "reiniciar": pedido > feito and w["s"] >= _lease(), "pedido_em": r.get("pedido_em")}


class Feito(BaseModel):
    pedido: int = Field(ge=1)
    por: str = Field(default="vigia-worker", max_length=120)


def feito(name: str, body: Feito) -> dict:
    """O vigia local reiniciou o contêiner pelo pedido `body.pedido` (vale só para um pedido que existe)."""
    r = db.one("""UPDATE worker_recuperacao SET feito = GREATEST(feito, %s), feito_em = now(), feito_por = %s
                  WHERE name = %s AND pedido >= %s RETURNING feito""", body.pedido, body.por[:120], name, body.pedido)
    if r is None:
        raise HTTPException(409, "Não há esse pedido de reinício para o worker.")
    db.log("workers", f"{name}: {body.por} reiniciou o contêiner (pedido {body.pedido})")
    return {"ok": True, "feito": r["feito"]}


@router.get("/api/workers/{name}/recuperacao")
def painel_consultar(name: str):
    return consultar(name)


@router.post("/api/workers/{name}/recuperacao/feito")
def painel_feito(name: str, body: Feito):
    return feito(name, body)


@router.get("/api/worker/recuperacao")
def worker_consultar(name: str, who: str | None = Depends(worker_auth)):
    extensoes.conferir_nome(who, name)
    return consultar(name)


class FeitoDoWorker(Feito):
    name: str = Field(max_length=200)


@router.post("/api/worker/recuperacao/feito")
def worker_feito(body: FeitoDoWorker, who: str | None = Depends(worker_auth)):
    extensoes.conferir_nome(who, body.name)
    return feito(body.name, body)

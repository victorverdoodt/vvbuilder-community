"""O registro das decisões da esteira: cada escolha vira dado, com o estado, as opções, quem escolheu e o resultado.

É a camada 1 da esteira que decide sozinha (o plano está no repositório privado do VVPost Enterprise). Cada ponto em que a
esteira escolhe alguma coisa (repetir depois de uma falha, o que fazer com uma falha de gates, e depois dividir, modelo,
CPUs, tempo limite, próximo item) grava aqui:

    contexto        as variáveis do ponto, com a versão do esquema (variável nova não quebra o histórico). Só números,
                    categorias e nomes: nada de texto de issue, de log ou de segredo
    opcoes          as opções que sobraram depois dos trilhos
    escolha_regra   o que a regra de hoje escolhe
    escolha_modelo  o que o modelo do ponto escolheria (a sombra); vazio enquanto o ponto não tem modelo
    escolha         o que foi feito, e politica (regra, modelo, exploracao, humano) e propensao (a probabilidade da
                    escolha sob a política que agiu, para avaliar outra política com estes dados)
    resultado       preenchido pelo fechamento (tick), quando o horizonte do ponto chega

Cada decisão leva o projeto (o job de projeto, ou o item) e o repo: a esteira aprende por projeto, porque o desafio do
ACME não é o do DW3. O modelo de cada ponto parte do que a frota inteira já viu e se ajusta com o histórico do projeto
(o mesmo ponto pode escolher diferente em projetos diferentes), e a forma da esteira (D11: etapas a mais, a menos, em
outra ordem) é escolhida por projeto. O resumo, o grafo e o terminal filtram por projeto ou por repo.

Por enquanto toda decisão é da regra (politica "regra", propensao 1): o modelo só observa. GET /api/decisoes resume por
ponto: quantas, quantas a sombra discordou da regra e, das fechadas, a recompensa de cada lado.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from fastapi import APIRouter

from . import db

router = APIRouter()

TICK_S = 300.0
# Fechar: a decisão que não fecha em HORIZONTE_DIAS vira sem_dado.
HORIZONTE_DIAS = 7
PONTOS = {
    "repetir": "repetir o item que parou por tempo ou pela máquina (D1)",
    "triagem": "o que fazer com a falha dos gates (a triagem que alimenta D1, D2 e D8)",
    "recursos": "os núcleos dos gates: os de hoje contra os da camada global, com o erro da curva (D4)",
    "falhar_cedo": "a nota do gerente com os gates rodando depois de uma falha: esperar a rodada ou cortar e abrir o fix",
    "fila": "a próxima task da fila: a ordem de hoje contra a camada global (piso, enchimento justo e rho) (D4)",
    "vagas": "as vagas de um grupo pesado de gates num worker: o teto do vvbuilder.json contra a camada global (D4)",
    "contexto": "os blocos do prompt do passo dentro do orçamento de contexto, em sombra (D13)",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS decisoes (
  id bigserial PRIMARY KEY,
  ponto text NOT NULL,
  projeto int,
  job_id int,
  task_key text,
  repo text,
  item text,
  contexto jsonb NOT NULL DEFAULT '{}',
  opcoes jsonb NOT NULL DEFAULT '[]',
  escolha_regra text,
  escolha_modelo text,
  escolha text NOT NULL,
  politica text NOT NULL DEFAULT 'regra',
  propensao double precision NOT NULL DEFAULT 1,
  trilhos jsonb NOT NULL DEFAULT '[]',
  status text NOT NULL DEFAULT 'aberta',
  resultado jsonb,
  recompensa double precision,
  criada timestamptz NOT NULL DEFAULT now(),
  fechada timestamptz
);
ALTER TABLE decisoes ADD COLUMN IF NOT EXISTS projeto int;
CREATE INDEX IF NOT EXISTS decisoes_ponto ON decisoes (ponto, id);
CREATE INDEX IF NOT EXISTS decisoes_projeto ON decisoes (projeto, ponto, id);
CREATE INDEX IF NOT EXISTS decisoes_abertas ON decisoes (status) WHERE status = 'aberta';
-- A triagem e os recursos gravados sem o projeto (o job do grafo vinha sem o ticket, até 06/11): o do job.
UPDATE decisoes d SET projeto = (j.ticket->>'projeto')::int FROM jobs j
 WHERE d.projeto IS NULL AND d.job_id = j.id AND j.ticket->>'projeto' ~ '^[0-9]+$';
"""


def init() -> None:
    db.script(SCHEMA)
    from . import replicas

    replicas.leader_loop("decisoes", fechar_abertas, TICK_S)
    from . import vagas_sombra
    replicas.leader_loop("vagas", vagas_sombra.tick, TICK_S)  # as vagas de gates como recurso, em sombra
    # O fechamento por evento (revisão do núcleo, 3.5): o passo que terminou antecipa a volta, que junta a rajada.
    from . import tique
    replicas.on("vvb_task", lambda _p: tique.acordar("decisoes", tique.ESPERA_EVENTO_S))


def registrar(ponto: str, escolha: str, *, contexto: dict | None = None, opcoes: list[str] | None = None,
              regra: str | None = None, modelo: str | None = None, politica: str = "regra", propensao: float = 1.0,
              trilhos: list[str] | None = None, job_id: int | None = None, task_key: str | None = None,
              repo: str | None = None, item: str | None = None, projeto: int | None = None) -> int | None:
    """Grava uma decisão. Nunca derruba quem chama: o registro que falha vira um log e a esteira segue. O ponto sem
    modelo próprio grava na sombra o que o aprendiz escolheria (aprendiz.py)."""
    if modelo is None and opcoes and len(opcoes) > 1:
        from . import aprendiz

        modelo = aprendiz.sugerir(ponto, opcoes, projeto, repo)
    try:
        r = db.one("""INSERT INTO decisoes (ponto, projeto, job_id, task_key, repo, item, contexto, opcoes, escolha_regra,
                                            escolha_modelo, escolha, politica, propensao, trilhos)
                      VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                   ponto, projeto, job_id, task_key, repo, item, db.j({"v": 1, **(contexto or {})}), db.j(opcoes or []),
                   regra if regra is not None else escolha, modelo, escolha, politica, propensao, db.j(trilhos or []))
        return r["id"] if r else None
    except Exception as e:
        db.log("decisoes", f"decisão {ponto} não gravada: {e}", "warn")
        return None


# ------------------------------------------------------------------ o estado de uma tentativa

_NUMEROS = re.compile(r"\d+")


def assinatura(erro: str | None) -> str:
    """O erro sem números (tempo, PID, linha, job): duas falhas iguais com relógios diferentes dão a mesma assinatura."""
    return _NUMEROS.sub("#", (erro or "").strip().lower())[:200]


def estado(partes: dict[str, Any]) -> str:
    """O hash do que importa numa tentativa. Duas tentativas com o mesmo hash partem do mesmo lugar."""
    return hashlib.sha256(json.dumps(partes, sort_keys=True, default=str).encode()).hexdigest()[:16]


# ------------------------------------------------------------------ fechar

def fechar(decisao_id: int, resultado: dict, recompensa: float | None, status: str = "fechada") -> None:
    db.q("UPDATE decisoes SET status = %s, resultado = %s, recompensa = %s, fechada = now() WHERE id = %s AND status = 'aberta'",
         status, db.j(resultado), recompensa, decisao_id)


def resultado_triagem(d: dict, job: dict | None) -> tuple[dict, float | None] | None:
    """A triagem fecha quando os gates seguintes do job terminam (passaram ou não, e se a falha foi a mesma), ou o job
    acaba sem eles. Recompensa: 1 se os gates seguintes passaram, 0 se não; sem gates seguintes, a do job. Quando os
    gates seguintes falharam no teto (teto.py diagnosticou ali e o job ganhou rodadas), a triagem espera o job: 0,5 se ele
    entregou depois, 0 se não. Antes, ela dava 0 mesmo ao job que entregava depois do diagnóstico."""
    if not job:
        return None  # sem job, a decisão espera o horizonte e vira sem_dado
    n = int((d.get("contexto") or {}).get("rodada") or 0)
    hist = ((job.get("result") or {}).get("gate_history")) or []
    depois = [h for h in hist if int(h.get("iteration") or 0) > n]
    if depois:
        h = depois[0]
        falhou = sorted(k for k, ok in (h.get("gates") or {}).items() if not ok)
        info = {"gates_seguintes": bool(h.get("ok")), "falharam": falhou,
                "mesma_falha": falhou == (d.get("contexto") or {}).get("falharam")}
        if not h.get("ok") and h.get("iteration") in ((job.get("result") or {}).get("teto_iteracoes") or []):
            if job["status"] in ("delivered", "released"):
                errada = "errada" in (job.get("result") or {})  # a entrega errada não vale metade
                return {**info, "teto": True, "job": job["status"], **({"errada": True} if errada else {})}, 0.0 if errada else 0.5
            if job["status"] in _FIM_SEM_ENTREGA:
                return {**info, "teto": True, "job": job["status"]}, 0.0
            return None  # o teto diagnosticou: a triagem espera o job decidir
        return info, 1.0 if h.get("ok") else 0.0
    if job["status"] in ("delivered", "released"):
        if "errada" in (job.get("result") or {}):
            return {"job": job["status"], "errada": True}, 0.0
        return {"job": job["status"]}, 1.0
    if job["status"] in _FIM_SEM_ENTREGA:
        return {"job": job["status"]}, 0.0
    return None


_FIM_SEM_ENTREGA = ("rejected", "failed", "gates_failed", "cancelled", "budget_exceeded", "release_failed", "release_rejected")


def resultado_repetir(d: dict, itens: list[dict] | None) -> tuple[dict, float | None] | None:
    """Repetir fecha quando o item anda: entrou (1), falhou (0), ou a tentativa seguinte terminou (1 se não parou de
    novo pela máquina). Parar fecha quando o item volta a andar ou entra."""
    it = next((i for i in itens or [] if i.get("id") == d.get("item")), None)
    if it is None:
        return {"item": "sumiu"}, None
    if it.get("status") == "feito":
        return {"item": "feito"}, 1.0
    if it.get("status") == "falhou":
        return {"item": "falhou"}, 0.0
    tent = it.get("tentativas") or []
    vistas = int((d.get("contexto") or {}).get("tentativas") or 0)
    if len(tent) > vistas:
        nova = tent[vistas]
        return {"tentativa": nova.get("status"), "job_id": nova.get("job_id")}, 0.0 if nova.get("status") in ("tempo", "tempo_retomado") else 1.0
    return None


def fechar_abertas() -> int:
    n = 0
    for d in db.q("SELECT id, ponto, job_id, task_key, repo, item, contexto, criada < now() - make_interval(days => %s) AS velha "
                  "FROM decisoes WHERE status = 'aberta' ORDER BY id LIMIT 500", HORIZONTE_DIAS):
        try:
            if d["ponto"] == "triagem":
                job = db.one("SELECT status, result FROM jobs WHERE id = %s", d["job_id"]) if d["job_id"] else None
                fim = resultado_triagem(d, job)
            elif d["ponto"] == "repetir":
                p = db.one("SELECT itens FROM projetos WHERE id = %s", (d["contexto"] or {}).get("projeto"))
                fim = resultado_repetir(d, (p or {}).get("itens"))
            elif d["ponto"] == "falhar_cedo":
                from . import falhar_cedo

                fim = falhar_cedo.fechar(d)
            elif d["ponto"] == "vagas":
                from . import vagas_sombra

                fim = vagas_sombra.fechar(d)
            else:
                fim = None
            if fim is not None:
                fechar(d["id"], *fim)
                n += 1
            elif d["velha"]:
                fechar(d["id"], {}, None, "sem_dado")
        except Exception as e:
            db.log("decisoes", f"decisão #{d['id']} não fechou: {e}", "warn")
    return n


# ------------------------------------------------------------------ leitura

FILTRO = """criada > now() - make_interval(days => %s) AND (%s::text IS NULL OR ponto = %s)
            AND (%s::int IS NULL OR projeto = %s) AND (%s::text IS NULL OR repo = %s)"""


def resumo(dias: int = 30, ponto: str | None = None, projeto: int | None = None, repo: str | None = None) -> dict:
    f = (dias, ponto, ponto, projeto, projeto, repo, repo)
    linhas = db.q("""SELECT ponto, count(*) AS total,
                            count(*) FILTER (WHERE escolha_modelo IS NOT NULL AND escolha_modelo <> escolha_regra) AS discordou,
                            count(*) FILTER (WHERE status = 'fechada') AS fechadas,
                            avg(recompensa) FILTER (WHERE status = 'fechada' AND escolha_modelo IS NOT NULL
                                                    AND escolha_modelo <> escolha_regra) AS recompensa_quando_discordou,
                            avg(recompensa) FILTER (WHERE status = 'fechada') AS recompensa
                     FROM decisoes WHERE """ + FILTRO + " GROUP BY ponto ORDER BY ponto", *f)
    escolhas = db.q("SELECT ponto, escolha_regra, escolha_modelo, count(*) AS n FROM decisoes WHERE " + FILTRO
                    + " GROUP BY 1, 2, 3 ORDER BY 1, n DESC", *f)
    for linha in linhas:
        linha["descricao"] = PONTOS.get(linha["ponto"], "")
        linha["escolhas"] = [{k: e[k] for k in ("escolha_regra", "escolha_modelo", "n")} for e in escolhas if e["ponto"] == linha["ponto"]]
        for k in ("recompensa", "recompensa_quando_discordou"):
            linha[k] = round(float(linha[k]), 3) if linha[k] is not None else None
    return {"dias": dias, "projeto": projeto, "repo": repo, "pontos": linhas}


@router.get("/api/decisoes")
def listar(dias: int = 30, ponto: str | None = None, ultimas: int = 20, projeto: int | None = None, repo: str | None = None):
    ultimas = max(0, min(ultimas, 200))
    rec = recentes(ultimas, ponto, projeto, repo)
    return {**resumo(max(1, min(dias, 365)), ponto, projeto, repo), "ultimas": rec}


def recentes(n: int, ponto: str | None = None, projeto: int | None = None, repo: str | None = None) -> list[dict]:
    return db.q("""SELECT id, ponto, projeto, job_id, task_key, repo, item, contexto, escolha_regra, escolha_modelo, escolha,
                          politica, status, resultado, recompensa, criada FROM decisoes
                   WHERE (%s::text IS NULL OR ponto = %s) AND (%s::int IS NULL OR projeto = %s) AND (%s::text IS NULL OR repo = %s)
                   ORDER BY id DESC LIMIT %s""", ponto, ponto, projeto, projeto, repo, repo, n)

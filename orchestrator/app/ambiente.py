"""A falha de gate que é do ambiente do worker, não do código: o passo refaz em outra máquina, sem gastar rodada do Fixer.

O worker já para os gates quando a saída mostra o ambiente quebrado (worker/passo_gates.infra_failure: disco cheio, pasta
só leitura, imagem sem um binário). Isto pega o caso que o worker não vê sozinho: o teste que depende de uma capacidade
que aquela máquina não tem. No DW3 (job 429, item 68), os 9 testes de GPU (grupo resto-recomp-gpu) falharam nos gates-0 e
nos gates-2 do worker da VM, que não coleta GPU, com "a coleta (nao_alcancado) divergiu"; os mesmos testes passam no PC.
O Fixer gastou duas rodadas mexendo em código certo, e o job 430 caiu na mesma VM.

    classificar  a falha é do ambiente quando todo gate que falhou é o de testes com grupos e cada grupo que falhou
                 (1) traz uma linha com cara de capacidade ausente (MARCAS), ou
                 (2) passou em outro worker do mesmo repositório nos últimos DIAS dias e já tinha falhado neste worker em
                     outro job no mesmo período (o mesmo grupo, a mesma máquina, código diferente)
    lacuna       a capacidade negativa (worker, repositório, grupo) fica gravada por DIAS dias: os gates daquele
                 repositório não vão mais para essa máquina enquanto houver outra viva sem a lacuna, e o job que está
                 nela muda para a outra no passo de gates (a pasta volta do checkpoint, como na migração por memória)
    refazer      os gates rodam de novo na hora, uma vez, com outra chave (gates-N-amb), em outra máquina. Se os mesmos
                 grupos falham também na outra máquina, a falha era do código: as lacunas saem e o resultado vai para o
                 Fixer. Sem outra viva, o resultado vai para o Fixer, avisado no prompt (aviso_ao_fixer) de que a falha
                 parece da máquina, as lacunas de outra máquina nos mesmos grupos saem (duas máquinas falhando no mesmo
                 grupo é o código, como no -amb), e nenhuma lacuna é gravada: parar não entrega nada, e a "capacidade ausente" pode ser do código (no DW3, o caminho
                 fixo do SwiftShader na imagem velha do Chromium)
    limpar       o grupo que passa numa máquina tira a lacuna dela no repositório

Determinístico, sem modelo. GET /api/ambiente/lacunas lista as lacunas ativas; DELETE /api/ambiente/lacunas?worker=&repo=
(e grupo, opcional) as tira, quando a causa era do código e já foi corrigida.
"""

from __future__ import annotations

import re
from typing import Any, Callable

from fastapi import APIRouter

from . import db, leases

router = APIRouter()

DIAS = 7
MARCAS = re.compile(r"nao_alcancad|não alcançad|nao alcancad|cuda (?:is )?not available|no cuda|no gpu|gpu (?:not found|indispon)|"
                    r"nvidia-smi: (?:command )?not found|could not select device driver|vulkan.*(?:not supported|unavailable)|"
                    r"\bdisplay\b.*not set|cannot open display", re.I)

# A tabela worker_lacunas fica no esquema do db.py: o claim (api_worker.py) a consulta em todo pedido.


def grupos_que_falharam(gates: dict) -> dict[str, str] | None:
    """{grupo: saída} dos grupos que falharam, ou None quando falhou algo que não é grupo de teste (o Fixer decide)."""
    falhos = {k: v for k, v in (gates.get("gates") or {}).items() if isinstance(v, dict) and not v.get("ok")}
    if set(falhos) != {"tests"}:
        return None
    grupos = falhos["tests"].get("grupos")
    if not isinstance(grupos, dict):
        return None
    saida = str(falhos["tests"].get("output") or "")
    out = {n: _do_grupo(g, saida, n) for n, g in grupos.items() if isinstance(g, dict) and g.get("ok") is False}
    return out or None


def _do_grupo(g: dict, saida: str, grupo: str) -> str:
    """A saída do grupo que falhou: o índice e a cauda que o worker manda por grupo (a saída inteira dos gates chega
    cortada, ~4 KB, e quase nunca traz a seção do grupo: job 469), senão a seção da saída inteira."""
    if g.get("indice") or g.get("cauda"):
        return "\n".join([*(g.get("indice") or []), str(g.get("cauda") or "")])
    return secao(saida, grupo)


def secao(saida: str, grupo: str) -> str:
    """O pedaço da saída dos testes que é do grupo (o worker junta os grupos com "== <grupo> (saiu com N)"); sem a
    marca (a saída cortada no meio), a saída inteira."""
    i = saida.find(f"== {grupo} (saiu com")
    if i < 0:
        return saida
    j = saida.find("\n== ", i + 3)
    return saida[i:j if j >= 0 else None]


def marca(saida: str) -> str | None:
    for linha in reversed(saida.split("\n")):
        if MARCAS.search(linha):
            return linha.strip()[:300]
    return None


def _historico(repo: str, worker: str, job_id: int, grupo: str) -> tuple[bool, bool]:
    """(passou em outro worker, falhou neste em outro job) nos últimos DIAS dias, pelos gates gravados."""
    r = db.one(f"""SELECT bool_or(t.worker <> %s AND (t.result->'gates'->'tests'->'grupos'->%s->>'ok')::boolean) AS fora,
                          bool_or(t.worker = %s AND t.job_id <> %s AND NOT (t.result->'gates'->'tests'->'grupos'->%s->>'ok')::boolean) AS aqui
                   FROM tasks t JOIN jobs j ON j.id = t.job_id
                   WHERE j.repo = %s AND t.step = 'gates' AND t.status = 'done' AND t.worker IS NOT NULL
                     AND t.finished_at > now() - make_interval(days => {DIAS})
                     AND t.result->'gates'->'tests'->'grupos' ? %s""", worker, grupo, worker, job_id, grupo, repo, grupo) or {}
    return bool(r.get("fora")), bool(r.get("aqui"))


def classificar(job: dict, gates: dict, worker: str | None) -> dict[str, Any] | None:
    """{grupos: {grupo: motivo}} quando a falha é do ambiente de `worker`, ou None (vai para o Fixer como sempre)."""
    if not worker or gates.get("ok"):
        return None
    falhos = grupos_que_falharam(gates)
    if not falhos:
        return None
    motivos = {}
    for grupo, saida in falhos.items():
        if m := marca(saida):
            motivos[grupo] = f"capacidade ausente: {m}"
            continue
        fora, aqui = _historico(job["repo"], worker, job["id"], grupo)
        if not (fora and aqui):
            return None
        motivos[grupo] = f"passou em outro worker e já tinha falhado em {worker} em outro job (últimos {DIAS} dias)"
    return {"worker": worker, "grupos": motivos}


def gravar(job: dict, c: dict) -> None:
    for grupo, motivo in c["grupos"].items():
        db.q("""INSERT INTO worker_lacunas (worker, repo, grupo, motivo, job_id) VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (worker, repo, grupo) DO UPDATE SET motivo = EXCLUDED.motivo, job_id = EXCLUDED.job_id, em = now()""",
             c["worker"], job["repo"], grupo, motivo[:500], job["id"])


def _ativa(w: str, repo: str) -> str:
    return f"EXISTS (SELECT 1 FROM worker_lacunas la WHERE la.worker = {w} AND la.repo = {repo} AND la.em > now() - make_interval(days => {DIAS}))"


def _outro_vivo(repo: str) -> str:
    return (f"EXISTS (SELECT 1 FROM workers wo WHERE {leases.alive_sql('wo.name')} AND NOT {_ativa('wo.name', repo)})")


def sql_evita(job: str, worker_param: str = "%s", step: str = "t.step") -> str:
    """Condição do claim: este worker pode pegar o passo (não é gates de um repositório em que ele tem lacuna, ou não
    há outra máquina viva sem ela)."""
    return f"({step} <> 'gates' OR NOT {_ativa(worker_param, job + '.repo')} OR NOT {_outro_vivo(job + '.repo')})"


def sql_foge(job: str, worker_param: str = "%s", step: str = "t.step") -> str:
    """Condição do claim: o passo de gates de um job preso a uma máquina com lacuna no repositório muda para esta."""
    return f"({step} = 'gates' AND {job}.worker IS NOT NULL AND {_ativa(job + '.worker', job + '.repo')} AND NOT {_ativa(worker_param, job + '.repo')})"


def ha_outro(repo: str, worker: str) -> bool:
    return bool(db.one(f"""SELECT 1 FROM workers wo WHERE wo.name <> %s AND {leases.alive_sql('wo.name')}
                           AND NOT {_ativa('wo.name', '%s')}""", worker, repo))


def aviso_ao_fixer(gates: dict) -> str:
    """O começo das falhas no prompt do Fixer quando os gates falharam como se fosse a máquina, sem outra para refazer."""
    a = gates.get("ambiente") if isinstance(gates.get("ambiente"), dict) else None
    if not a or not a.get("grupos"):
        return ""
    grupos = "; ".join(f"{g} ({m})" for g, m in a["grupos"].items())
    return (f"Atenção: estes grupos falharam como se fosse a máquina {a.get('worker')}, não o código: {grupos}. Não há outra "
            "máquina para refazer. Antes de mexer na lógica, confira se o código ou o teste depende de algo desta máquina (um "
            "caminho fixo, um binário, uma versão, a GPU) e, se depender, faça o código achar o que existe aqui em vez de "
            "supor. Se a capacidade falta de verdade, diga isso no resumo em vez de mudar código certo.\n\n")


def limpar(job: dict, r: dict, worker: str | None) -> None:
    """O grupo que passou em `worker` tira a lacuna dele ali: a capacidade existe (ou o código que dependia da máquina
    foi corrigido). Assim a lacuna não vive os DIAS dias quando a causa era do repositório."""
    grupos = ((r.get("gates") or {}).get("tests") or {}).get("grupos")
    passou = sorted(g for g, v in (grupos or {}).items() if isinstance(v, dict) and v.get("ok") is True) if isinstance(grupos, dict) else []
    if worker and passou:
        db.q("DELETE FROM worker_lacunas WHERE worker = %s AND repo = %s AND grupo = ANY(%s)", worker, job["repo"], passou)


def worker_da_task(job_id: int, key: str) -> str | None:
    return (db.one("SELECT worker FROM tasks WHERE job_id = %s AND key = %s", job_id, key) or {}).get("worker")


def refazer(job: dict, n: int, r: dict, despachar: Callable[[str], dict]) -> dict:
    """O resultado dos gates-N, ou o dos gates refeitos em outra máquina quando a falha é do ambiente."""
    key = f"gates-{n}"
    worker = worker_da_task(job["id"], key)
    try:
        c = classificar(job, r, worker)
    except Exception as e:  # classificar nunca derruba os gates: sem ela, o Fixer como antes
        db.log("ambiente", f"job #{job['id']}: falha não classificada: {e}", "warn")
        return r
    limpar(job, r, worker)
    if c is None:
        return r
    lista = "; ".join(f"{g} ({m})" for g, m in c["grupos"].items())
    if not ha_outro(job["repo"], worker):
        # Sem outra máquina, parar não entrega nada (a entrega vale tudo, entrega.py), e a "capacidade ausente" pode ser
        # do código: no DW3 (job 465), o teste procurava o ICD do SwiftShader num caminho fixo do Chromium da imagem
        # velha. O Fixer tenta, avisado; a lacuna não é gravada, para não bloquear a máquina por DIAS dias por um defeito
        # do repositório. O teto de rodadas (teto.py) pede o diagnóstico se não andar.
        # Os mesmos grupos com lacuna ativa em outra máquina: duas máquinas falhando no mesmo grupo é o código (a regra
        # do -amb). As lacunas de lá saem, e a outra máquina volta a ser candidata nos próximos gates.
        outras = db.q(f"""DELETE FROM worker_lacunas WHERE repo = %s AND worker <> %s AND grupo = ANY(%s)
                          AND em > now() - make_interval(days => {DIAS}) RETURNING worker, grupo""",
                      job["repo"], worker, sorted(c["grupos"]))
        saiu = (f" As lacunas de {', '.join(sorted({o['worker'] for o in outras}))} nos mesmos grupos saíram: duas máquinas "
                "falhando no mesmo grupo apontam para o código.") if outras else ""
        db.event(job["id"], "warn", f"Os gates falharam como se fosse o ambiente de {worker}: {lista}. Não há outra máquina viva "
                                    "sem essa lacuna: o resultado segue para o Fixer, que deve conferir se o código depende de algo "
                                    f"desta máquina (um caminho fixo, um binário, uma versão) antes de mexer na lógica.{saiu}", key)
        return {**r, "ambiente": {"worker": worker, "grupos": c["grupos"]}}
    gravar(job, c)
    db.event(job["id"], "info", f"{key}: falha do ambiente de {worker}, não do código ({lista}). Os gates refazem em outra máquina, "
                                "sem rodada do Fixer.", key)
    novo = despachar(f"{key}-amb")
    outro = worker_da_task(job["id"], f"{key}-amb")
    de_novo = set(c["grupos"]) & set(grupos_que_falharam(novo) or {})
    if de_novo:
        db.q("DELETE FROM worker_lacunas WHERE worker = %s AND repo = %s AND grupo = ANY(%s)", worker, job["repo"], sorted(de_novo))
        db.event(job["id"], "info", f"{key}-amb: {', '.join(sorted(de_novo))} falhou também em {outro}: a falha é do código e segue para "
                                    "o Fixer (a lacuna de {worker} saiu).".replace("{worker}", str(worker)), key)
    return novo


@router.delete("/api/ambiente/lacunas")
def apagar_lacunas(worker: str, repo: str, grupo: str | None = None) -> dict:
    """Tira as lacunas de uma máquina num repositório (ou só a de um grupo): quando a causa era do código e já foi
    corrigida, para a máquina voltar a pegar os gates sem esperar os DIAS dias."""
    n = db.q("DELETE FROM worker_lacunas WHERE worker = %s AND repo = %s AND (%s::text IS NULL OR grupo = %s) RETURNING grupo",
             worker, repo, grupo, grupo)
    db.log("ambiente", f"lacunas de {worker} em {repo} apagadas: {', '.join(r['grupo'] for r in n) or 'nenhuma'}")
    return {"apagadas": [r["grupo"] for r in n]}


@router.get("/api/ambiente/lacunas")
def api_lacunas() -> list[dict]:
    return db.q(f"SELECT * FROM worker_lacunas WHERE em > now() - make_interval(days => {DIAS}) ORDER BY em DESC")

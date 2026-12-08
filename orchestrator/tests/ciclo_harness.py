"""O mundo do teste de ponta a ponta do ciclo de projeto (test_ciclo_projeto.py): o orquestrador de verdade (banco, grafo
com checkpoint no Postgres, projetos.py) com o worker, o agente e o GitHub simulados.

O worker de mentira pega os passos da tabela tasks como o de verdade e responde pelo roteiro do cenário: cada passo de
cada job pode devolver um resultado, falhar ou demorar. O GitHub de mentira abre e junta os PRs e guarda o backlog.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Callable
from unittest import mock

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from app import conducao, db, graph, projetos, replicas  # noqa: E402

_replicas_no_ar = False
_faixa_dos_jobs = 0

Roteiro = Callable[[dict, dict], Any]  # (task, job) -> resultado (dict), Exception (falha) ou None (padrão)


def resposta_padrao(task: dict) -> dict:
    step, key = task["step"], task["key"]
    if step == "plan":
        return {"plan": "o plano"}
    if step in ("code", "fix"):
        return {"summary": f"{key} feito"}
    if step == "gates":
        return {"ok": True, "gates": {"test": {"ok": True}}}
    if step == "evidence":
        return {"files": ["a.py"], "lines": 3, "contractChanged": False, "docs": True}
    if step == "critique":
        return {"veredito": "aprovado", "resumo": "ok", "achados": []}
    if step == "deliver":
        return {"branch": f"vvbuilder/job-{task['job_id']}", "commit": "abc"}
    return {}


class Mundo:
    """Um orquestrador, um worker de mentira e um GitHub de mentira, num banco limpo."""

    def __init__(self) -> None:
        self.roteiro: list[Roteiro] = []
        self.passos: list[tuple[int, str]] = []  # (job, chave) na ordem em que o worker os pegou
        self.prs: dict[int, dict] = {}
        self.recusar_merge: set[int] = set()  # números de PR que o GitHub recusa com 405 (conflito)
        self.backlog = ""
        self._parar = threading.Event()
        self._patches: list[Any] = []

    # ------------------------------------------------------------ montagem

    def subir(self) -> "Mundo":
        # Outro teste do discover pode ter importado o db antes (com o DATABASE_URL padrão) ou fechado o pool.
        if db.DATABASE_URL != DB or db.pool.closed:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            db.DATABASE_URL = DB
            db.pool = ConnectionPool(DB, min_size=1, max_size=20, open=False,
                                     kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
        if db.pool.closed:
            db.pool.open(wait=True)
        with db.pool.connection() as c:
            c.execute("DROP SCHEMA public CASCADE")
            c.execute("CREATE SCHEMA public")
        db.init()
        global _replicas_no_ar
        if not _replicas_no_ar:
            replicas.init()
            _replicas_no_ar = True
        else:
            db.script(replicas.SCHEMA)
            db.q("INSERT INTO replicas (name) VALUES (%s) ON CONFLICT (name) DO NOTHING", replicas.NAME)
        from app import agent_keys, ao_vivo, benchmark, budget, esteira, leases, memory, metrics, notas_gerente, observability, saidas, teto_turnos
        # As tabelas do lifespan do main, sem os laços (o reaper dos leases roda à mão no cenário dele).
        agent_keys.init()
        from extensao import vvcloud
        pipeline = vvcloud("pipeline")  # o deploy por branch é da extensão VVCloud
        for m in (leases, saidas, observability, metrics, ao_vivo, esteira, pipeline, benchmark, projetos, notas_gerente, teto_turnos):
            if m is not None:
                db.script(m.SCHEMA)
        budget.init(conducao.resume_job)
        memory.init()
        from langgraph.checkpoint.postgres import PostgresSaver
        saver = PostgresSaver(db.pool)
        saver.setup()
        conducao.compiled = graph.build(saver)
        projetos._start = lambda job_id: conducao.start(job_id, None)
        # Cada cenário numera os jobs numa faixa própria: um condutor que sobrou do cenário anterior (conducao.running) não
        # colide com o job de mesmo id deste (o 409 "O job já está rodando" intermitente no CI).
        global _faixa_dos_jobs
        _faixa_dos_jobs += 1
        db.q(f"ALTER SEQUENCE jobs_id_seq RESTART WITH {_faixa_dos_jobs * 1000}")
        con = db.one("INSERT INTO connections (kind, name) VALUES ('github', 'gh') RETURNING id")
        db.q("INSERT INTO repos (name, kind, connection_id, full_name, default_branch) VALUES ('d/r', 'github', %s, 'd/r', 'main')", con["id"])
        for alvo, fn in [(graph.github, "open_pull_request"), (graph.github, "merge_pull_request"), (graph.github, "pr_que_fecha"),
                         (graph.tickets, "notify"), (graph.tickets, "close"), (projetos, "backlog_do_repo")]:
            p = mock.patch.object(alvo, fn, side_effect=getattr(self, f"_gh_{fn}"))
            p.start()
            self._patches.append(p)
        threading.Thread(target=self._worker, daemon=True).start()
        return self

    def descer(self) -> None:
        self._parar.set()
        for p in self._patches:
            p.stop()
        # O job que ainda conduz (no meio da entrega, por exemplo) esperaria o worker de mentira, que parou: os passos em
        # aberto saem como cancelados, e o condutor (que confere a cada 5 s) termina antes do próximo teste reaproveitar o id do job.
        db.q("UPDATE tasks SET status = 'cancelled', finished_at = now() WHERE status IN ('queued', 'running')")
        deadline = time.time() + 40
        while conducao.running and time.time() < deadline:
            time.sleep(0.1)

    # ------------------------------------------------------------ GitHub de mentira

    def _gh_open_pull_request(self, cid, full, branch, base, title, body):
        n = len(self.prs) + 1
        self.prs[n] = {"branch": branch, "title": title, "merged": False}
        return {"number": n, "html_url": f"https://github.test/{full}/pull/{n}"}

    def _gh_merge_pull_request(self, cid, full, number, title, method="squash"):
        if number in self.recusar_merge:
            self.recusar_merge.discard(number)
            raise graph.github.GitHubError("Pull Request is not mergeable", 405)
        self.prs[number]["merged"] = True
        return {"sha": f"sha{number}"}

    def _gh_pr_que_fecha(self, *a, **k):
        return None

    def _gh_notify(self, *a, **k):
        return None

    def _gh_close(self, *a, **k):
        return None

    def _gh_backlog_do_repo(self, repo):
        return self.backlog

    # ------------------------------------------------------------ worker de mentira

    def _worker(self) -> None:
        ultimo_sinal = 0.0
        while not self._parar.is_set():
            if time.time() - ultimo_sinal > 2:
                # O ping do worker (leases.py): o passo que roda aqui não volta para a fila.
                db.q("UPDATE tasks SET heartbeat_at = now() WHERE status = 'running' AND worker = 'falso'")
                ultimo_sinal = time.time()
            t = db.one("""UPDATE tasks SET status = 'running', claimed_at = now(), heartbeat_at = now(), worker = 'falso' WHERE id = (
                              SELECT id FROM tasks WHERE status = 'queued' ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED)
                          RETURNING id, job_id, key, step, payload, claimed_at""")
            if t is None:
                time.sleep(0.05)
                continue
            threading.Thread(target=self._rodar, args=(t,), daemon=True).start()

    def _rodar(self, t: dict) -> None:
        self.passos.append((t["job_id"], t["key"]))
        r: Any = None
        for regra in self.roteiro:
            r = regra(t, t["payload"].get("job") or {})
            if r is not None:
                break
        if callable(r) and not isinstance(r, Exception):
            r = r()  # um passo que demora: a regra devolve uma função que roda no lugar do passo
        if isinstance(r, Exception):
            db.q("UPDATE tasks SET status = 'failed', error = %s, finished_at = now() WHERE id = %s AND status = 'running' AND claimed_at = %s",
                 str(r), t["id"], t["claimed_at"])
        else:
            # Só vale o resultado da mesma pegada: o passo que voltou para a fila e foi pego de novo recusa o tardio,
            # como o worker de verdade que fica sabendo pelo ping ("lost").
            db.q("UPDATE tasks SET status = 'done', result = %s, finished_at = now() WHERE id = %s AND status = 'running' AND claimed_at = %s",
                 db.j(r if r is not None else resposta_padrao(t)), t["id"], t["claimed_at"])
        replicas.notify("vvb_task", f"{t['job_id']}:{t['key']}")

    # ------------------------------------------------------------ projeto

    def projeto(self, itens: list[dict], **kw) -> int:
        itens = [{"titulo": f"item {i['id']}", "descricao": "d", "criterio": "c", **i} for i in itens]
        self.backlog = json.dumps({"itens": [{k: i[k] for k in ("id", "titulo", "descricao", "criterio", "depende_de") if k in i} for i in itens]})
        plano = db.one("""INSERT INTO jobs (title, issue, repo, agent, status, result, ticket) VALUES
                          ('plano', 'p', 'd/r', 'claude', 'delivered', %s, '{"kind": "projeto", "fase": "planejamento"}') RETURNING id""",
                       db.j({"delivery": {"merged": True}}))
        estado = [{"status": "pendente", "job_id": None, "tentativas": [], **i} for i in itens]
        p = db.one("""INSERT INTO projetos (repo, objetivo, agent, model, status, teto_usd, max_itens, plano_job, itens)
                      VALUES ('d/r', 'o', 'claude', NULL, 'executando', 100, 30, %s, %s) RETURNING id""", plano["id"], db.j(estado))
        for k, v in kw.items():
            db.q(f"UPDATE projetos SET {k} = %s WHERE id = %s", v, p["id"])
        return p["id"]

    def p(self, pid: int) -> dict:
        return db.one("SELECT * FROM projetos WHERE id = %s", pid)

    def item(self, pid: int, iid: str) -> dict:
        return next(i for i in self.p(pid)["itens"] if i["id"] == iid)

    def tick(self) -> None:
        p = self.p_ativo()
        for pr in p:
            projetos._tick_execucao(pr)

    def p_ativo(self) -> list[dict]:
        return db.q("SELECT * FROM projetos WHERE status = 'executando'")

    def ate(self, cond: Callable[[], Any], timeout: float = 30, tick: bool = True, msg: str = "") -> Any:
        """Gira o tick do projeto até a condição valer (ou falha com o estado do mundo)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if tick:
                self.tick()
            v = cond()
            if v:
                return v
            time.sleep(0.1)
        jobs = db.q("SELECT id, status, current_step, ticket->>'item' AS item FROM jobs ORDER BY id")
        raise AssertionError(f"{msg or 'condição'} não valeu em {timeout} s. Projetos: "
                             f"{[(p['status'], p['motivo'], [(i['id'], i['status'], i['job_id'], i['tentativas']) for i in p['itens']]) for p in db.q('SELECT * FROM projetos')]}; "
                             f"jobs: {jobs}; passos: {self.passos[-20:]}")

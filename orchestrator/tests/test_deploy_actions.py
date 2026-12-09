"""Deploy pelo GitHub Actions do próprio repositório (deploy_actions.py): a etapa staging com github_actions no arquivo da
esteira, o disparo do workflow no commit novo, a promoção, a aprovação pelo environment do GitHub e o Retomar. O GitHub é
um falso em memória. A parte do banco precisa de VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_deploy_actions
"""

import os
import unittest
from datetime import datetime, timezone
from unittest import mock

import yaml

from app import esteira  # noqa: F401  (carrega esteira antes de esteira_validacao)
from app import db, deploy_actions as da, github
from app import esteira_arquivo as ea
from app import esteira_validacao as ev

DB = os.environ.get("VVBUILDER_TEST_DB")
REPO = {"repo": "acme/api", "branch": "develop", "vvpost": {"projeto": "acme", "workspace": "vvpost", "ambiente": "vvbuilder"},
        "etapas": ["desenvolver", {"staging": {"github_actions": "deploy.yml"}}, {"promover": "main"},
                   {"aprovar": {"github_actions": "prod"}}, "producao"]}
PAINEL = {"max_fixes": 3, "require_approval": True, "auto_approve_score": 101, "default_agent": "claude"}


class Arquivo(unittest.TestCase):
    def test_staging_pelo_actions_vira_deploy_actions(self):
        c = ea.campos(ev.validar_repo(REPO, 0))
        self.assertEqual(c["deploy_actions"], {"workflow": "deploy.yml", "staging": "develop", "production": "main", "environment": "prod"})
        self.assertIsNone(c["vvcloud_app"])
        self.assertIsNone(c["deploy_branches"])  # a extensão do VVCloud não vê este repositório

    def test_aprovar_sem_opcoes_e_o_environment_production(self):
        r = {**REPO, "etapas": REPO["etapas"][:3] + ["aprovar", "producao"]}
        self.assertEqual(ea.campos(ev.validar_repo(r, 0))["deploy_actions"]["environment"], "production")

    def test_recusa_workflow_estranho_e_sem_promover(self):
        for st in ({"github_actions": "../x.yml"}, {"github_actions": "deploy"}, {"github_actions": "deploy.yml", "vvcloud": "a"}):
            with self.assertRaises(esteira.Invalido):
                ev.validar_repo({**REPO, "etapas": ["desenvolver", {"staging": st}, {"promover": "main"}, "aprovar", "producao"]}, 0)
        with self.assertRaises(esteira.Invalido) as e:
            ev.validar_repo({**REPO, "etapas": ["desenvolver", {"staging": {"github_actions": "deploy.yml"}}]}, 0)
        self.assertIn("promover", str(e.exception))

    def test_explica_e_volta_do_banco_e_do_yaml(self):
        with mock.patch.object(db, "settings", return_value=PAINEL):
            textos = {e["etapa"]: e["texto"] for e in esteira.explicar(ev.validar_repo(REPO, 0))["etapas"]}
            doc = ev.validar({"versao": 1, "repositorios": [REPO]})
            de_novo = ev.validar(yaml.safe_load(ea.para_yaml(doc)))
        self.assertIn("deploy.yml", textos["staging"])
        self.assertIn("prod", textos["aprovar"])
        self.assertEqual(de_novo["repositorios"][0]["etapas"], doc["repositorios"][0]["etapas"])
        row = {"id": 1, "name": "acme/api", "full_name": "acme/api", "default_branch": "develop", "esteira": {}, "vvcloud_app": None,
               "vvcloud_service": None, "deploy_branches": None, "mobile_release": None, "vvpost_project": "acme",
               "vvpost_workspace": "vvpost", "vvpost_environment": "vvbuilder",
               "deploy_actions": {"workflow": "deploy.yml", "staging": "develop", "production": "main", "environment": "prod"}}
        with mock.patch.object(esteira, "_fonte", return_value=None), mock.patch.object(esteira, "regras", return_value={}), \
                mock.patch.object(db, "settings", return_value=PAINEL):
            spec, _ = ea.de_banco(row)
        self.assertEqual(spec["etapas"][1:], doc["repositorios"][0]["etapas"][1:])


class GitHubFalso:
    """Branches, execuções e PRs em memória; responde aos caminhos que deploy_actions chama."""

    def __init__(self):
        self.heads = {"develop": "a" * 40, "main": "m" * 40}
        self.runs, self.disparos, self.aprovacoes, self.prs = {}, [], {}, []
        self.erro_disparo = None
        self.com_id = True

    def call(self, method, path, token=None, body=None):
        if "/git/ref/heads/" in path:
            return {"object": {"sha": self.heads[path.rsplit("/", 1)[1]]}}
        if path.endswith("/dispatches"):
            if self.erro_disparo:
                raise github.GitHubError(f"GitHub respondeu {self.erro_disparo}", self.erro_disparo)
            rid = 100 + len(self.disparos)
            self.disparos.append(body)
            self.runs[rid] = {"id": rid, "status": "queued", "conclusion": None, "html_url": f"https://gh/run/{rid}",
                              "created_at": datetime.now(timezone.utc).isoformat()}
            return {"workflow_run_id": rid, "html_url": f"https://gh/run/{rid}"} if self.com_id else None
        if "/runs?" in path:
            return {"workflow_runs": list(self.runs.values())}
        if path.endswith("/approvals"):
            return self.aprovacoes.get(int(path.split("/")[-2]), [])
        if "/actions/runs/" in path:
            return self.runs[int(path.rsplit("/", 1)[1])]
        raise AssertionError(f"caminho inesperado: {method} {path}")

    def open_pr(self, cid, repo, head, base, title, body):
        self.prs.append((head, base))
        return {"number": len(self.prs)}

    def merge(self, cid, repo, number, title, method="squash"):
        head, base = self.prs[number - 1]
        self.heads[base] = "p" * 40
        return {"merged": True}


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from app import replicas
        if db.DATABASE_URL != DB or db.pool.closed:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            db.DATABASE_URL = DB
            db.pool = ConnectionPool(DB, min_size=1, max_size=5, open=False,
                                     kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
        if db.pool.closed:
            db.pool.open(wait=True)
        with db.pool.connection() as c:
            c.execute("DROP SCHEMA public CASCADE")
            c.execute("CREATE SCHEMA public")
        db.init()
        db.script(replicas.SCHEMA)
        db.script(da.SCHEMA)
        conn = db.one("INSERT INTO connections (kind, name) VALUES ('github', 'gh') RETURNING id")["id"]
        self.repo = db.one("""INSERT INTO repos (name, kind, connection_id, full_name, default_branch, deploy_actions)
                              VALUES ('acme/api', 'github', %s, 'acme/api', 'develop', %s) RETURNING id""", conn,
                           db.j({"workflow": "deploy.yml", "staging": "develop", "production": "main", "environment": "prod"}))["id"]
        self.gh = GitHubFalso()
        self.patches = [mock.patch.object(github, "call", self.gh.call),
                        mock.patch.object(github, "installation_token", lambda *a: "t"),
                        mock.patch.object(github, "open_pull_request", self.gh.open_pr),
                        mock.patch.object(github, "merge_pull_request", self.gh.merge)]
        for p in self.patches:
            p.start()
        da._cabecas_em = 0.0

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def volta(self):
        da._cabecas_em = 0.0
        da.tick()

    def jobs(self):
        return db.q("SELECT id, status, agent, ticket, driver, current_step FROM jobs ORDER BY id")

    def test_primeira_ponta_so_marca_e_o_commit_novo_dispara(self):
        self.volta()
        self.assertEqual(self.jobs(), [])
        self.assertEqual(self.gh.disparos, [])
        self.gh.heads["develop"] = "b" * 40
        self.volta()
        [j] = self.jobs()
        self.assertEqual((j["status"], j["agent"], j["ticket"]["kind"], j["ticket"]["env"]), ("running", "github_actions", "deploy_actions", "staging"))
        self.assertIsNotNone(j["driver"])  # o líder conduz: a adoção e o vigia de parado não o pegam
        self.assertEqual(self.gh.disparos, [{"ref": "develop", "inputs": {"ambiente": "staging", "sha": "b" * 40}, "return_run_details": True}])
        self.volta()
        self.assertEqual(len(self.gh.disparos), 1)  # o mesmo commit não dispara de novo

    def test_staging_de_pe_promove_e_producao_espera_o_environment(self):
        self.volta()
        self.gh.heads["develop"] = "b" * 40
        self.volta()
        self.gh.runs[100].update(status="completed", conclusion="success")
        self.volta()  # staging de pé: promove (o falso move a main), e o commit novo na main dispara a produção
        self.assertEqual(self.gh.prs, [("develop", "main")])
        self.volta()
        [st, prod] = self.jobs()
        self.assertEqual(st["status"], "released")
        self.assertEqual(prod["ticket"]["env"], "production")
        self.assertEqual(self.gh.disparos[-1]["inputs"], {"ambiente": "production", "sha": "p" * 40})
        self.gh.runs[101]["status"] = "waiting"
        self.volta()
        self.assertEqual(db.one("SELECT status, driver FROM jobs WHERE id = %s", prod["id"]), {"status": "awaiting_production", "driver": None})
        ev_ = db.one("SELECT text FROM job_events WHERE job_id = %s ORDER BY id DESC LIMIT 1", prod["id"])["text"]
        self.assertIn("environment prod", ev_)
        self.assertIn("https://gh/run/101", ev_)
        self.gh.runs[101]["status"] = "in_progress"
        self.volta()
        self.assertEqual(db.one("SELECT status FROM jobs WHERE id = %s", prod["id"])["status"], "running")
        self.gh.runs[101].update(status="completed", conclusion="success")
        self.volta()
        self.assertEqual(db.one("SELECT status FROM jobs WHERE id = %s", prod["id"])["status"], "released")

    def test_producao_recusada_no_environment(self):
        self.volta()
        self.gh.heads["main"] = "n" * 40
        self.volta()
        [j] = self.jobs()
        self.gh.runs[100].update(status="completed", conclusion="failure")
        self.gh.aprovacoes[100] = [{"state": "rejected", "comment": "não hoje"}]
        self.volta()
        self.assertEqual(db.one("SELECT status FROM jobs WHERE id = %s", j["id"])["status"], "release_rejected")

    def test_sem_permissao_de_actions_falha_dizendo_o_que_fazer_e_o_retomar_dispara_de_novo(self):
        self.volta()
        self.gh.heads["develop"] = "b" * 40
        self.gh.erro_disparo = 403
        self.volta()
        [j] = self.jobs()
        self.assertEqual(j["status"], "release_failed")
        self.assertIn("permissão Actions", db.one("SELECT text FROM job_events WHERE job_id = %s ORDER BY id DESC LIMIT 1", j["id"])["text"])
        self.gh.erro_disparo = None
        job = db.one("SELECT status, result, agent, ticket FROM jobs WHERE id = %s", j["id"])
        self.assertTrue(da.refazer(j["id"], job))
        self.assertEqual(db.one("SELECT status FROM jobs WHERE id = %s", j["id"])["status"], "running")
        self.assertEqual(self.gh.disparos, [{"ref": "develop", "inputs": {"ambiente": "staging", "sha": "b" * 40}, "return_run_details": True}])
        self.assertFalse(da.refazer(j["id"], {"ticket": {"kind": "outro"}}))

    def test_sem_id_na_resposta_acha_a_execucao_na_lista(self):
        self.gh.com_id = False
        self.volta()
        self.gh.heads["develop"] = "b" * 40
        self.volta()
        self.gh.runs[100].update(status="completed", conclusion="failure")
        self.volta()
        [j] = self.jobs()
        self.assertEqual(db.one("SELECT run_id FROM deploys_actions WHERE job_id = %s", j["id"])["run_id"], 100)
        self.assertEqual(j["status"], "release_failed")

    def test_adocao_nao_conduz_pelo_grafo(self):
        from app import conducao
        self.volta()
        self.gh.heads["develop"] = "b" * 40
        self.volta()
        [j] = self.jobs()
        with mock.patch.object(conducao, "start") as start:
            conducao.adopt([{"id": j["id"], "agent": "github_actions", "ticket": j["ticket"]}])
        start.assert_not_called()


if __name__ == "__main__":
    unittest.main()

"""As regras para montar a esteira (GET /api/esteira/regras, esteira_guia.py): o formato do desenvolver, as etapas com
o papel, os perfis, os plugins dos workers online com o plugin:<id>/* e as etapas em que a regra do repositório já os
libera, e a esteira que está valendo. O agente que inicia um projeto lê daqui para montar a esteira do objetivo
(Victor, 18/12). Contra Postgres:

    cd orchestrator && VVBUILDER_TEST_DB=postgresql://... python3 -m unittest tests.test_esteira_guia
"""

import os
import unittest

DB = os.environ.get("VVBUILDER_TEST_DB")
if DB:
    os.environ["DATABASE_URL"] = DB

from app import db, esteira, esteira_guia, repo_vvpost  # noqa: E402

BLENDER = {"ferramenta": "vv-blender", "plugin": "vvpost-ferramenta-blender", "kit": "blender", "uso": "render: renderiza um .blend"}
OPENSCAD = {"ferramenta": "openscad", "plugin": None, "kit": "openscad", "uso": "gera STL"}


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Guia(unittest.TestCase):
    def setUp(self):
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
        esteira.init()
        repo_vvpost.init()
        db.q("INSERT INTO repos (name, kind, default_branch, vvpost_project) VALUES ('dash', 'vvpost', 'trabalho', 'dash')")
        db.q("INSERT INTO workers (name, last_seen, info) VALUES ('pc', now(), %s), ('velho', now() - interval '1 hour', %s)",
             db.j({"kits": [BLENDER, OPENSCAD]}), db.j({"kits": [{**BLENDER, "ferramenta": "so-no-velho"}]}))

    def tearDown(self):
        db.pool.close()

    def test_visual_por_etapa(self):
        from app import esteira_visual as v
        from fastapi import HTTPException
        cfg = {"agente": "codex", "instrucoes": "Conferir texturas", "aprovar": True, "arquivo": "arte.png",
               "executar": [{"plugin": BLENDER["plugin"], "ferramenta": "vv-blender", "argumentos": ["render"]}]}
        body = {"versao": v.obter("dash")["versao"], "visual": {"code": cfg}, "ferramentas": {}}
        with self.assertRaises(HTTPException):
            v.salvar("dash", body)
        body["ferramentas"] = {"code": {"permitir": ["plugin:vvpost-ferramenta-blender/vv-blender"]}}
        v.salvar("dash", body, True)
        self.assertFalse(v.obter("dash")["visual"])
        v.salvar("dash", body)
        with self.assertRaises(HTTPException):
            v.salvar("dash", body)
        self.assertEqual(v.obter("dash")["visual"], body["visual"])
        doc = esteira.exportar(None)["yaml"]
        esteira.aplicar(doc, False)
        self.assertEqual(v.obter("dash")["visual"], body["visual"])
        job = {"agent": "claude-code", "repo": "dash"}
        alterado, extra = v.configurar(job, "code-1", "code", {})
        self.assertEqual(alterado["agent"], "codex")
        v.preparar(extra)
        self.assertIn("texturas", extra["sistema"]["texto"])
        self.assertEqual(v.configurar(job, "plan", "plan", {})[1], {})
        jid = db.one("INSERT INTO jobs (title,issue,repo,agent,status) VALUES ('teste','t','dash','codex','running') RETURNING id")["id"]
        v.agendar(jid, "code-1", "code", extra)
        tarefa = v.pendentes("dash")[0]["id"]
        with self.assertRaises(HTTPException):
            v.decidir("outro", tarefa, {"aprovar": True})
        v.decidir("dash", tarefa, {"aprovar": True})
        self.assertEqual(db.one("SELECT status FROM tasks WHERE id=%s", tarefa)["status"], "queued")
        self.assertEqual(v.pendentes("dash"), [])
        with self.assertRaises(HTTPException):
            v.decidir("dash", tarefa, {"aprovar": False})

    def test_sem_esteira_traz_o_formato_as_etapas_e_os_plugins_sem_liberar(self):
        g = esteira_guia.guia("dash")
        self.assertIn("modo", g["opcoes_desenvolver"])
        self.assertIn("plugin:<id>/*", g["opcoes_desenvolver"]["ferramentas"])
        self.assertEqual([e["etapa"] for e in g["etapas"]][:3], ["plan", "spec", "code"])
        self.assertEqual(next(e for e in g["etapas"] if e["etapa"] == "code")["papel"], "Coder")
        self.assertIn("leitura", g["perfis"])
        self.assertEqual(g["repo"], {"repo": "dash", "cliente": None, "tem_esteira": False, "pasta_vvpost": True, "desenvolver": {}})
        blender = next(p for p in g["plugins"] if p["plugin"] == "vvpost-ferramenta-blender")
        self.assertEqual(blender["padrao"], "plugin:vvpost-ferramenta-blender/*")
        self.assertEqual([f["ferramenta"] for f in blender["ferramentas"]], ["vv-blender"])  # o worker parado não conta
        self.assertEqual(blender["workers"], ["pc"])
        self.assertEqual(blender["liberado_em"], [])  # sem regra, ferramenta de plugin não entra
        sem_plugin = next(p for p in g["plugins"] if p["plugin"] is None)
        self.assertEqual(sem_plugin["padrao"], "openscad")
        self.assertEqual(g["modo"], "codigo")

    def test_com_esteira_diz_onde_o_plugin_ja_entra(self):
        regras = {"ferramentas": {"code": {"permitir": ["relay:*", "plugin:vvpost-ferramenta-blender/*"]}}, "modo": "documentacao"}
        db.q("UPDATE repos SET esteira = %s WHERE name = 'dash'", db.j({"regras": regras}))
        g = esteira_guia.guia("dash")
        self.assertTrue(g["repo"]["tem_esteira"])
        self.assertEqual(g["repo"]["desenvolver"], regras)
        blender = next(p for p in g["plugins"] if p["plugin"] == "vvpost-ferramenta-blender")
        self.assertEqual(blender["liberado_em"], ["spec", "code"])  # o spec usa a regra de code sem a dele; o fix não
        self.assertEqual(g["modo"], "documentacao")

    def test_sem_repositorio_so_o_formato_e_os_plugins(self):
        g = esteira_guia.guia(None)
        self.assertIsNone(g["repo"])
        self.assertTrue(g["plugins"])


if __name__ == "__main__":
    unittest.main()

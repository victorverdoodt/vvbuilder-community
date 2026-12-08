"""A política de delegação do projeto e o regulador aplicando (esteira nova delegacao e regulador; seções 3.8, 3.11 e
3.15 do artigo do DW3: 41 "pode aplicar"/"vou dormir" e 38 pedidos de CPU, vagas e paralelo). Sem banco, a regra; com
VVBUILDER_TEST_DB, as rotas:

    cd orchestrator && python3 -m unittest tests.test_delegacao
"""

import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from fastapi import HTTPException

from app import delegacao, graph

DB = os.environ.get("VVBUILDER_TEST_DB")
AGORA = datetime(2026, 11, 4, 22, 0, tzinfo=timezone.utc)


class Regras(unittest.TestCase):
    def test_normaliza(self):
        self.assertEqual(delegacao.normalizar([{"acao": "retomar", "ate": "2026-11-06T00:00:00Z", "itens": [62]}]),
                         [{"acao": "retomar", "ate": "2026-11-06T00:00:00+00:00", "itens": ["62"]}])

    def test_o_que_fica_com_o_dono_nao_se_delega(self):
        for acao in ("teto", "criterio", "testes", "docker_pc", "saldo"):
            with self.assertRaisesRegex(ValueError, "fica com o dono"):
                delegacao.normalizar([{"acao": acao}])
        with self.assertRaisesRegex(ValueError, "desconhecida"):
            delegacao.normalizar([{"acao": "tudo"}])
        with self.assertRaisesRegex(ValueError, "ISO"):
            delegacao.normalizar([{"acao": "retomar", "ate": "amanhã"}])

    def vale(self, regras, acao="retomar", item=None, ligada=True):
        with mock.patch.object(delegacao.esteira_nova, "ligadas", return_value={"delegacao"} if ligada else set()):
            return delegacao.vale({"id": 1, "delegacao": regras}, acao, item, agora=AGORA)

    def test_prazo_escopo_e_flag(self):
        self.assertTrue(self.vale([{"acao": "retomar"}]))
        self.assertFalse(self.vale([{"acao": "retomar"}], ligada=False))
        self.assertFalse(self.vale([{"acao": "retomar", "ate": (AGORA - timedelta(minutes=1)).isoformat()}]))
        self.assertTrue(self.vale([{"acao": "retomar", "ate": (AGORA + timedelta(hours=8)).isoformat()}]))
        self.assertTrue(self.vale([{"acao": "retomar", "itens": ["62"]}], item="62"))
        self.assertFalse(self.vale([{"acao": "retomar", "itens": ["62"]}], item="28"))
        self.assertFalse(self.vale([{"acao": "corrigir_infra"}]))


class Aprovacao(unittest.TestCase):
    JOB = {"id": 7, "require_approval": True}
    TICKET = {"kind": "projeto", "projeto": 1, "item": "62", "fase": "execucao"}

    def aprova(self, verdict="aprovar", delegado=True, item=None, regra="sem_importantes", job=None):
        with mock.patch.object(graph.regua, "item_do_job", return_value=item or {"id": "62"}), \
             mock.patch.object(graph, "aprovacao_automatica", return_value=regra), \
             mock.patch.object(graph.delegacao, "do_ticket", return_value=delegado), \
             mock.patch.object(graph.delegacao, "registrar") as reg, mock.patch.object(graph.db, "event"):
            r = graph.aprovado_por_delegacao(job or self.JOB, self.TICKET, {"critique": {"verdict": verdict}, "score": 80})
            return r, reg

    def test_segurado_pelo_gerente_entra_com_o_revisor(self):
        r, reg = self.aprova()
        self.assertIn("delegação do projeto #1", r)
        self.assertEqual(reg.call_args.args[1], "aprovar_com_revisor")

    def test_o_que_continua_com_uma_pessoa(self):
        casos = {"revisor pede mudança": {"verdict": "mudar"}, "sem delegação": {"delegado": False},
                 "item pede revisão humana": {"item": {"id": "62", "revisao_humana": True}}, "projeto nunca": {"regra": "nunca"},
                 "não segurado": {"job": {"id": 7, "require_approval": False}}}
        for nome, kw in casos.items():
            with self.subTest(nome):
                r, reg = self.aprova(**kw)
                self.assertIsNone(r)
                reg.assert_not_called()


class Regulador(unittest.TestCase):
    def test_o_passo_do_projeto_pede_aplicar(self):
        ticket = {"kind": "projeto", "projeto": 3, "item": "62"}
        for ligada, esperado in ((True, "aplicar"), (False, None)):
            with mock.patch.object(graph.esteira, "aplicar_perfil", side_effect=lambda job, step, extra: ({}, extra)), \
                 mock.patch.object(graph.mecanismos, "do_job", return_value={}), \
                 mock.patch.object(graph.esteira_nova, "ligada", side_effect=lambda t, n: ligada and n == "regulador"), \
                 mock.patch.object(graph.db, "one", return_value={"itens": []}), mock.patch.object(graph, "modo_do_cache", return_value="ligado"), \
                 mock.patch.object(graph.notas_gerente, "do_job", return_value=None):
                _, extra = graph.extra_do_passo({"id": 7, "repo": "dw3"}, ticket, "code", "code", {}, nova=False)
            self.assertEqual(extra.get("ajuste"), esperado)


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from app import db, projetos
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
        db.script(projetos.SCHEMA)
        self.db, self.projetos = db, projetos
        self.pid = db.one("""INSERT INTO projetos (repo, objetivo, agent, teto_usd, itens, status, esteira_nova)
                             VALUES ('d/r', 'o', 'opencode', 10, '[]', 'executando', %s) RETURNING id""", db.j(["delegacao"]))["id"]

    def test_put_get_e_uso(self):
        with self.assertRaises(HTTPException) as e:
            delegacao.put_delegacao(self.pid, delegacao.Regras(regras=[{"acao": "teto"}]))
        self.assertEqual(e.exception.status_code, 422)
        with self.assertRaises(HTTPException) as e:
            delegacao.usar(self.pid, "corrigir_infra", delegacao.Uso(detalhe="x"))
        self.assertEqual(e.exception.status_code, 403)
        delegacao.put_delegacao(self.pid, delegacao.Regras(regras=[{"acao": "corrigir_infra"}, {"acao": "retomar", "itens": ["62"]}]))
        g = delegacao.get_delegacao(self.pid)
        self.assertTrue(g["ligada"])
        self.assertEqual(g["valem"], ["corrigir_infra"])  # retomar só no item 62
        self.assertEqual(delegacao.usar(self.pid, "corrigir_infra", delegacao.Uso(detalhe="o .gitattributes do CI"))["ok"], True)
        log = self.db.one("SELECT text FROM service_logs WHERE source = 'delegacao' ORDER BY id DESC LIMIT 1")
        self.assertIn("corrigir_infra por gerente", log["text"])
        with self.assertRaises(HTTPException) as e:
            delegacao.usar(self.pid, "docker_pc", None)
        self.assertEqual(e.exception.status_code, 403)

    def test_retomar_delegado_cura_o_item(self):
        delegacao.put_delegacao(self.pid, delegacao.Regras(regras=[{"acao": "retomar"}]))
        p = self.db.one("SELECT * FROM projetos WHERE id = %s", self.pid)
        item = {"id": "62", "status": "parado", "parado_por": "tempo", "tentativas": [{"job_id": 1, "status": "tempo", "erro": "-9"}]}
        self.assertTrue(self.projetos.curavel(p, item))


if __name__ == "__main__":
    unittest.main()

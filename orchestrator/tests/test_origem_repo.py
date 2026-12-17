"""A origem do job (origem_repo.py): o repositório aberto no VVPost, aceito no POST /api/jobs e no POST /api/conversas,
gravado no ticket e devolvido como `origem`.

    cd orchestrator && python3 -m unittest tests.test_origem_repo

Limpeza: sem dependências. Criar, ler e virar job: importam api_jobs e conversa_painel (o grafo junto), como os outros
testes das rotas.
"""

import unittest
from unittest import mock

from app import origem_repo

ORIGEM = {"caminho": "/home/ana/api", "remoto": "git@github.com:ana/api.git", "projeto": "api"}


class Limpar(unittest.TestCase):
    def test_guarda_so_o_que_vale(self):
        self.assertEqual(origem_repo.limpar({**ORIGEM, "token": "x", "outro": 1}), ORIGEM)
        self.assertEqual(origem_repo.limpar({"caminho": "C:\\Users\\ana\\api"}), {"caminho": "C:\\Users\\ana\\api"})
        self.assertEqual(origem_repo.limpar({"caminho": "~/api", "projeto": "  api  "}), {"caminho": "~/api", "projeto": "api"})

    def test_descarta_o_que_nao_vale(self):
        self.assertEqual(origem_repo.limpar({"caminho": "api", "remoto": "r"}), {"remoto": "r"})  # caminho relativo
        self.assertIsNone(origem_repo.limpar({"caminho": "/" + "a" * 1000}))
        self.assertEqual(origem_repo.limpar({**ORIGEM, "remoto": "x" * 501, "projeto": 5}), {"caminho": ORIGEM["caminho"]})
        self.assertIsNone(origem_repo.limpar({"caminho": "/a\x00b"}))
        for valor in (None, "central", ["/x"], {}):
            self.assertIsNone(origem_repo.limpar(valor), valor)

    def test_do_ticket(self):
        self.assertEqual(origem_repo.do_ticket({"origem": ORIGEM}), ORIGEM)
        for ticket in (None, {}, {"origem": "central"}, "x"):
            self.assertIsNone(origem_repo.do_ticket(ticket), ticket)


class Rotas(unittest.TestCase):
    def criar(self, **kw):
        from app import api_jobs
        body = api_jobs.JobInput(title="Salas", issue="faça salas", repo="api", **kw)
        with mock.patch.object(api_jobs.db, "one", side_effect=[{"?column?": 1}, {"id": 21}]) as one, \
                mock.patch.object(api_jobs.central, "exigir_abrir") as exigir, \
                mock.patch.object(api_jobs.central_brief, "exigir", return_value=None), \
                mock.patch.object(api_jobs.esteira, "regras", return_value={"max_fixes": 2, "require_approval": True}), \
                mock.patch.object(api_jobs.esteira, "agente_padrao", return_value="claude-code"), \
                mock.patch.object(api_jobs.db, "event"), mock.patch.object(api_jobs.conducao, "start"):
            api_jobs.create_job(body)
        return one.call_args_list[1].args, exigir.call_args.args[0]

    def test_criar_grava_a_origem_no_ticket(self):
        insert, quem = self.criar(origem={**ORIGEM, "lixo": 1})
        self.assertEqual((insert[7].obj, insert[8], quem), ({"origem": ORIGEM}, None, None))

    def test_central_continua_texto(self):
        insert, quem = self.criar(origem="central")
        self.assertEqual((insert[7], insert[8], quem), (None, "central", "central"))

    def test_ler_devolve_a_origem(self):
        from app import api_jobs
        job = {"id": 21, "origem": None, "ticket": {"origem": ORIGEM}}
        with mock.patch.object(api_jobs.db, "one", return_value=job), mock.patch.object(api_jobs.db, "q", return_value=[]):
            r = api_jobs.get_job(21)
        self.assertEqual((r["origem"], r["job"]["origem"]), (ORIGEM, ORIGEM))
        central = {"id": 22, "origem": "central", "ticket": None}
        with mock.patch.object(api_jobs.db, "one", return_value=central), mock.patch.object(api_jobs.db, "q", return_value=[]):
            r = api_jobs.get_job(22)
        self.assertEqual((r["origem"], r["job"]["origem"]), (None, "central"))
        linhas = [{"id": 21, "ticket": {"origem": ORIGEM}}, {"id": 20, "ticket": None}]
        with mock.patch.object(api_jobs.db, "q", return_value=linhas), mock.patch.object(api_jobs.observability, "jobs_usage", return_value={}):
            self.assertEqual([j["origem"] for j in api_jobs.list_jobs()], [ORIGEM, None])

    def test_conversa_leva_a_origem_ao_job(self):
        from app import conversa_painel as cp
        body = cp.ConversaInput(repo="api", origem={**ORIGEM, "x": 1})
        with mock.patch.object(cp.db, "one", side_effect=[{"?column?": 1}, {"id": 30}]) as one, \
                mock.patch.object(cp.central, "exigir_abrir"), mock.patch.object(cp.esteira, "agente_padrao", return_value="claude-code"), \
                mock.patch.object(cp.db, "event"):
            cp.criar(body)
        self.assertEqual(one.call_args_list[1].args[5].obj["origem"], ORIGEM)
        self.assertEqual(cp.visao({"id": 30, "title": "[conversa] x", "repo": "api", "agent": "a", "ticket": {"origem": ORIGEM}, "status": "conversa",
                                   "current_step": None, "result": {}, "created_at": None, "updated_at": None}, mensagens=False)["origem"], ORIGEM)


if __name__ == "__main__":
    unittest.main()

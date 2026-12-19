"""Verificar a conversa (conversa_verificar.py): os gates e o Revisor sob demanda na pasta da conversa, a mensagem com o
resultado, o histórico do turno seguinte e o pedido do Virar job. O despacho ao worker é simulado. Com VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_conversa_verificar
"""

import unittest
from unittest import mock

from fastapi import HTTPException

from app import conversa_painel as cp
from app import conversa_verificar as cv

from tests import test_conversa_painel as base

DB = base.DB

GATES_FALHOS = {"ok": False, "gates": {
    "contract_lint": {"ok": True, "output": "ok"},
    "tests": {"ok": False, "output": "FAIL test_soma: esperado 400, veio 500", "log": ".vvbuilder/gates/tests.log"}}}


class Mensagem(unittest.TestCase):
    def test_gates_e_revisor_no_texto(self):
        texto, info = cv.mensagem(False, GATES_FALHOS["gates"], {
            "agent": "codex", "model": "gpt-5", "veredito": "mudar", "resumo": "Falta o teste do 400.",
            "achados": [{"gravidade": "bloqueante", "arquivo": "src/app.js", "linha": 12, "texto": "Sem teste do 400."}]})
        self.assertIn("Gates falharam:", texto)
        self.assertIn("- contract_lint: passou", texto)
        self.assertIn("- tests: falhou (saída inteira em .vvbuilder/gates/tests.log)", texto)
        self.assertIn("esperado 400, veio 500", texto)
        self.assertIn("Revisor codex (gpt-5): mudar. Falta o teste do 400.", texto)
        self.assertIn("- bloqueante em src/app.js:12: Sem teste do 400.", texto)
        self.assertEqual(info["gates"], {"contract_lint": True, "tests": False})
        self.assertFalse(info["ok"])

    def test_trecho_cortado_e_revisor_pulado(self):
        texto, info = cv.mensagem(False, {"tests": {"ok": False, "output": "x" * (cv.TRECHO_MAX + 50)}}, {"pulado": "desligado"})
        self.assertIn("[...]", texto)
        self.assertIn("Revisor: não rodou, desligado.", texto)
        self.assertNotIn("x" * (cv.TRECHO_MAX + 1), texto)


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Verificar(base.Conversa):
    def conversa_com_mudanca(self):
        with self.despacho({"resposta": "Troquei o 500 por 400.", "session": "s1", "diff_stat": " src/app.js | 2 +-"}):
            return cp.criar(cp.ConversaInput(repo="demo", agente="claude", mensagem="Troque o 500 por 400."))["id"]

    def test_preview(self):
        job = self.conversa_com_mudanca()
        with self.despacho({"ok": True, "preview": "app healthy"}):
            cv.pedir(job, cv.VerificarInput(action="start", port=3000))
        self.assertEqual(self.pedidos[-1]["preview"], {"action": "start", "port": 3000, "minutes": 60})
        c = cp.get_conversa(job)
        self.assertEqual(c["status"], "conversa")
        self.assertEqual(c["mensagens"][-1]["texto"], "app healthy")

    def test_so_gates_na_pasta_da_conversa(self):
        job_id = self.conversa_com_mudanca()
        with self.despacho(GATES_FALHOS):
            self.assertEqual(cv.pedir(job_id, cv.VerificarInput())["turno"], 2)
        pedido = self.pedidos[-1]
        self.assertEqual((pedido["key"], pedido["step"], pedido["conversa"]), ("verificar-2", "gates", True))
        c = cp.get_conversa(job_id)
        self.assertEqual(c["status"], "conversa")
        self.assertEqual([(m["turno"], m["autor"]) for m in c["mensagens"]][-2:], [(2, "pessoa"), (2, "verificacao")])
        self.assertEqual(c["mensagens"][-2]["info"], {"verificar": {"revisor": False}})
        self.assertIn("- tests: falhou", c["mensagens"][-1]["texto"])
        self.assertNotIn("revisor", c["mensagens"][-1]["info"])
        r = self.db.one("SELECT result FROM jobs WHERE id = %s", job_id)["result"]
        self.assertEqual(r["verificacao"], {"turno": 2, "ok": False, "gates": {"contract_lint": True, "tests": False}})

    def test_com_revisor_usa_o_pedido_da_conversa(self):
        job_id = self.conversa_com_mudanca()
        revisao = {"veredito": "aprovar", "resumo": "Certo.", "achados": []}
        with self.despacho({"ok": True, "gates": {"tests": {"ok": True, "output": "ok"}}}, revisao), \
                mock.patch("app.graph.reviewer_for", return_value={"agent": "codex", "same": False}):
            cv.pedir(job_id, cv.VerificarInput(revisor=True))
        gates, critica = self.pedidos[-2:]
        self.assertEqual((critica["key"], critica["step"], critica["reviewer"]), ("verificar-2-revisor", "critique", {"agent": "codex"}))
        # O Revisor lê o que a pessoa pediu na conversa, não o "(conversa do painel)" da issue do job.
        self.assertIn("- (turno 1) Troque o 500 por 400.", critica["prompt"])
        self.assertNotIn("Verificar o que a conversa mudou", critica["prompt"])
        ultima = cp.get_conversa(job_id)["mensagens"][-1]
        self.assertIn("Gates passaram:", ultima["texto"])
        self.assertIn("Revisor codex: aprovar. Certo.", ultima["texto"])
        self.assertEqual(ultima["info"]["revisor"]["veredito"], "aprovar")

    def test_revisor_sem_mudanca_nao_roda(self):
        with self.despacho({"resposta": "Li o código.", "session": "s1", "diff_stat": ""}):
            job_id = cp.criar(cp.ConversaInput(repo="demo", mensagem="O que faz?"))["id"]
        with self.despacho({"ok": True, "gates": {}}):
            cv.pedir(job_id, cv.VerificarInput(revisor=True))
        self.assertEqual([p["step"] for p in self.pedidos], ["conversa", "gates"])
        self.assertIn("Revisor: não rodou, a conversa ainda não mudou nenhum arquivo.", cp.get_conversa(job_id)["mensagens"][-1]["texto"])

    def test_turno_seguinte_e_virar_job_leem_a_verificacao(self):
        job_id = self.conversa_com_mudanca()
        with self.despacho(GATES_FALHOS):
            cv.pedir(job_id, cv.VerificarInput())
        with self.despacho({"resposta": "Corrigi o teste.", "session": "s2", "diff_stat": " src/app.js | 2 +-"}):
            cp.enviar(job_id, cp.MensagemInput(texto="Corrija o que falhou."))
        completo = self.pedidos[-1]["completo"]
        self.assertIn("[Verificação pedida pela pessoa: gates e Revisor, turno 2]", completo)
        self.assertIn("esperado 400, veio 500", completo)
        pedido = cp.pedido_da_conversa(job_id, " src/app.js | 2 +-")
        self.assertIn("- (turno 3) Corrija o que falhou.", pedido)
        self.assertNotIn("Verificar o que a conversa mudou", pedido)
        self.assertIn("A última verificação na conversa (turno 2", pedido)

    def test_recusas(self):
        job_id = self.conversa_com_mudanca()
        self.db.set_job(job_id, status="running")
        with self.assertRaises(HTTPException) as e:
            cv.pedir(job_id, cv.VerificarInput())
        self.assertEqual(e.exception.status_code, 409)
        leitura = cp.criar(cp.ConversaInput(repo="demo", modo="leitura"))["id"]
        with self.assertRaises(HTTPException) as e:
            cv.pedir(leitura, cv.VerificarInput())
        self.assertEqual(e.exception.status_code, 400)
        # Só a verificação não é pedido para virar job.
        vazia = cp.criar(cp.ConversaInput(repo="demo"))["id"]
        with self.despacho({"ok": True, "gates": {}}):
            cv.pedir(vazia, cv.VerificarInput())
        with self.assertRaises(HTTPException) as e:
            cp.virar_job(vazia, cp.VirarJobInput())
        self.assertEqual(e.exception.status_code, 400)

    def test_gates_que_nao_rodam_devolvem_a_conversa(self):
        from app.graph import StepFailed
        job_id = self.conversa_com_mudanca()
        with self.despacho(StepFailed("verificar-2: worker sumiu")):
            cv.pedir(job_id, cv.VerificarInput())
        c = cp.get_conversa(job_id)
        self.assertEqual((c["status"], c["mensagens"][-1]["autor"]), ("conversa", "erro"))
        self.assertIn("worker sumiu", c["mensagens"][-1]["texto"])

    def test_retomar_depois_do_reinicio_roda_a_verificacao(self):
        job_id = self.conversa_com_mudanca()
        self.db.q("INSERT INTO conversa_mensagens (job_id, turno, autor, texto, info) VALUES (%s, 2, 'pessoa', 'Verificar', %s)",
                  job_id, self.db.j({"verificar": {"revisor": False}}))
        self.db.set_job(job_id, status="running", current_step="verificar-2")
        with self.despacho({"ok": True, "gates": {"tests": {"ok": True}}}):
            cp.retomar(job_id)
        self.assertEqual(self.pedidos[-1]["key"], "verificar-2")
        self.assertEqual(cp.get_conversa(job_id)["mensagens"][-1]["autor"], "verificacao")


# Os testes da conversa herdados de Conversa rodam no arquivo deles.
for _nome in [n for n in vars(base.Conversa) if n.startswith("test_")]:
    setattr(Verificar, _nome, None)


if __name__ == "__main__":
    unittest.main()

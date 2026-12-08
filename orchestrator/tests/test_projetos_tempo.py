"""Projetos (projetos.py): o item que parou pela máquina, separado de test_projetos.py pelo teto de tamanho do arquivo.
Sem banco (o db é trocado por dublês):

    cd orchestrator && python3 -m unittest tests.test_projetos_tempo
"""

import unittest
from unittest import mock

from app import projetos
from tests.test_projetos import ComTick, arquivo, item


class FalhaPorTempo(ComTick):
    """Jobs 351, 352 e 358 do DW3: o agente morto com -9 no tempo do passo não gasta tentativa nem para o projeto."""

    def tick_tempo(self, p, erro="code: o agente saiu com -9"):
        with mock.patch.object(projetos, "falha_por_tempo", return_value=erro):
            return self.tick(p, {"status": "failed"}, backlog=arquivo(("1", []), ("2", [])))

    def test_volta_para_a_fila_sem_contar_e_o_projeto_segue(self):
        p = self.projeto(itens=[item("1", "rodando", 351, [{"job_id": 300, "status": "failed"}], depende_de=[]), item("2", "feito", 20)])
        criados, updates = self.tick_tempo(p)
        self.assertFalse(any("status = 'parado'" in u[0] for u in updates))
        i = next(i for i in p["itens"] if i["id"] == "1")
        self.assertEqual(i["tentativas"][-1]["status"], "tempo")
        self.assertEqual((i["status"], i["job_id"]), ("rodando", 50))  # já recomeçou, com uma falha de código só
        self.assertEqual(criados[0][1], "1")
        self.assertIn("parou por tempo", criados[0][2])

    def test_seguidas_param_so_o_item_e_o_retomar_devolve(self):
        tempos = [{"job_id": j, "status": "tempo"} for j in (351, 352)]
        p = self.projeto(itens=[item("1", "rodando", 358, tempos, depende_de=[]), item("2", "feito", 20)])
        criados, updates = self.tick_tempo(p)
        i = next(i for i in p["itens"] if i["id"] == "1")
        self.assertEqual((i["status"], i["parado_por"]), ("parado", "tempo"))
        self.assertEqual(criados, [])
        parada = [a for sql, a in updates if "status = 'parado'" in sql]
        self.assertIn("parou por tempo", parada[-1][0])
        p["status"] = "parado"
        with mock.patch.object(projetos, "_job", return_value={"status": "delivered", "delivery": {"merged": True}}), \
             mock.patch.object(projetos, "gasto", return_value=0.0), mock.patch.object(projetos.db, "one", return_value=p), \
             mock.patch.object(projetos.db, "q"), mock.patch.object(projetos.db, "log"):
            projetos.retomar(3, projetos.RetomarInput())
        self.assertEqual((i["status"], i.get("parado_por"), i["herdar"]), ("pendente", None, 358))
        self.assertEqual({t["status"] for t in i["tentativas"]}, {"tempo_retomado"})
        self.assertEqual(projetos.herdar_de(i), 358)
        self.assertNotIn("herdar", i)

    def test_passo_ainda_rodando_do_job_largado_e_cancelado(self):
        # DW3, job 375: caiu por "sem resposta do worker" com o code ainda rodando no operador; o item foi para o 380 e o
        # passo antigo seguiu gastando. Agora o tick cancela o que o job deixou na fila ou rodando.
        p = self.projeto(itens=[item("1", "rodando", 375, [], depende_de=[]), item("2", "feito", 20)])
        _, updates = self.tick_tempo(p, erro="code: sem resposta do worker em 6300 s")
        cancel = [a for sql, a in updates if "UPDATE tasks SET status = 'cancelled'" in sql]
        self.assertEqual(len(cancel), 1)
        self.assertEqual(cancel[0][1], 375)

    def test_job_falho_de_codigo_tambem_larga_os_passos(self):
        p = self.projeto(itens=[item("1", "rodando", 376, [], depende_de=[]), item("2", "feito", 20)])
        with mock.patch.object(projetos, "falha_por_tempo", return_value=None):
            _, updates = self.tick(p, {"status": "failed"}, backlog=arquivo(("1", []), ("2", [])))
        self.assertTrue(any("status = 'cancelled'" in sql and a[1] == 376 for sql, a in updates))

    def test_falha_de_codigo_nao_e_de_tempo(self):
        with mock.patch.object(projetos.db, "one", return_value={"error": "gates falharam: 3 testes"}):
            self.assertIsNone(projetos.falha_por_tempo(1))
        with mock.patch.object(projetos.db, "one", return_value={"error": "plan: O agente saiu com -9 no plano (tempo esgotado)"}):
            self.assertIn("-9", projetos.falha_por_tempo(1))
        self.assertIsNone(projetos.falha_por_tempo(None))

    def test_herda_da_ultima_tentativa_por_tempo(self):
        self.assertEqual(projetos.herdar_de(item("1", tentativas=[{"job_id": 7, "status": "failed"}, {"job_id": 8, "status": "tempo"}])), 8)
        self.assertIsNone(projetos.herdar_de(item("1", tentativas=[{"job_id": 7, "status": "failed"}])))
        self.assertIsNone(projetos.herdar_de(None))


if __name__ == "__main__":
    unittest.main()

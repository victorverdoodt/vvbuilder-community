"""Cota esgotada sem modelo de reserva (DW3, 03/11: sem saldo na DeepSeek, cada passo caía na hora, o projeto abria outra
execução do item e o item 46 parou no teto sem defeito nenhum): o passo espera a cota voltar no mesmo job
(graph.esperar_cota), sem job novo nem tentativa; e o item que já parou por isso volta sozinho quando a cota volta
(projetos._devolver_parados_por_cota). Sem banco:

    cd orchestrator && python3 -m unittest tests.test_espera_cota
"""

import unittest
from unittest import mock

from app import graph, projetos

COTA = "plan: provedor: opencode (deepseek/deepseek-flash) recusou: cota esgotada (Insufficient Balance)"
JOB = {"id": 372, "title": "item 46", "repo": "d/r", "agent": "opencode"}


class Espera(unittest.TestCase):
    def rodar(self, passos: list, sem_cota: list, job=JOB):
        chaves, eventos, sql = [], [], []

        def passo(job, key, step, extra, timeout_s, nivel):
            chaves.append(key)
            r = passos.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        with mock.patch.object(graph, "_dispatch_rota", side_effect=passo), \
                mock.patch.object(graph.roteador, "sem_cota", side_effect=sem_cota), \
                mock.patch.object(graph.db, "one", return_value=None), \
                mock.patch.object(graph.db, "q", side_effect=lambda s, *a: sql.append(s)), \
                mock.patch.object(graph.db, "merge_result") as merge, \
                mock.patch.object(graph.db, "event", side_effect=lambda j, k, t, *a: eventos.append((k, t))), \
                mock.patch.object(graph.replicas, "lost", return_value=False), \
                mock.patch.object(graph.time, "sleep") as dorme:
            try:
                r = graph.dispatch(job, "plan", "plan", {"prompt": "p"})
            except graph.StepFailed as e:
                r = e
        return r, chaves, eventos, merge, dorme, sql

    def test_cota_sem_reserva_espera_e_roda_de_novo_no_mesmo_job(self):
        r, chaves, eventos, merge, dorme, sql = self.rodar([graph.StepFailed(COTA), {"plan": "ok"}],
                                                           [{"deepseek"}, {"deepseek"}, set()])
        self.assertEqual(r, {"plan": "ok"})
        self.assertEqual(chaves, ["plan", "plan-c2"])  # o mesmo job: nenhuma execução nova do item
        self.assertEqual(dorme.call_count, 2)
        self.assertEqual(merge.call_args.args[1]["esperando_cota"]["provedor"], "deepseek")
        self.assertTrue(any("result - 'esperando_cota'" in s for s in sql))
        self.assertTrue(any(k == "warn" and "sem abrir outra execução" in t for k, t in eventos))

    def test_espera_maxima_falha_com_a_cota(self):
        with mock.patch.object(graph, "COTA_ESPERA_MAX_S", 1), mock.patch.object(graph.time, "time", side_effect=[0, 5, 10]):
            r, chaves, _, _, _, _ = self.rodar([graph.StepFailed(COTA)], [{"deepseek"}] * 3)
        self.assertIsInstance(r, graph.StepFailed)
        self.assertIn("recusou: cota esgotada", str(r))  # projetos conta como máquina (POR_TEMPO)
        self.assertTrue(projetos.POR_TEMPO.search(str(r)))
        self.assertEqual(chaves, ["plan"])

    def test_outro_erro_nao_espera(self):
        r, chaves, _, _, dorme, _ = self.rodar([graph.StepFailed("plan: o plano veio vazio")], [])
        self.assertIsInstance(r, graph.StepFailed)
        self.assertEqual((chaves, dorme.call_count), (["plan"], 0))

    def test_cancelado_na_espera(self):
        passos = [graph.StepFailed(COTA)]
        with mock.patch.object(graph, "_dispatch_rota", side_effect=lambda *a: (_ for _ in ()).throw(passos.pop(0))), \
                mock.patch.object(graph.db, "one", side_effect=[None, {"status": "cancelled"}]), \
                mock.patch.object(graph.db, "q"), mock.patch.object(graph.db, "merge_result"), mock.patch.object(graph.db, "event"), \
                mock.patch.object(graph.replicas, "lost", return_value=False):
            with self.assertRaises(graph.Cancelled):
                graph.dispatch(JOB, "plan", "plan", {})


class ItemParado(unittest.TestCase):
    def item(self):
        t = [{"job_id": j, "status": "tempo", "erro": COTA} for j in (368, 371, 372)]
        return {"id": "46", "status": "parado", "parado_por": "tempo", "job_id": None, "tentativas": t}

    def devolver(self, sem):
        p = {"id": 3, "itens": [self.item(), {"id": "47", "status": "parado", "parado_por": "tempo",
                                              "tentativas": [{"job_id": 1, "status": "tempo", "erro": "saiu com -9"}]}]}
        with mock.patch.object(projetos.roteador, "sem_cota", return_value=sem), mock.patch.object(projetos, "_salvar"), \
                mock.patch.object(projetos.db, "log"):
            projetos._devolver_parados_por_cota(p)
        return p["itens"]

    def test_cota_voltou_o_item_volta_sem_tentativa(self):
        i46, i47 = self.devolver(set())
        self.assertEqual((i46["status"], i46["herdar"]), ("pendente", 372))
        self.assertNotIn("parado_por", i46)
        self.assertEqual({t["status"] for t in i46["tentativas"]}, {"tempo_retomado"})
        self.assertEqual(i47["status"], "parado")  # parado por -9 continua esperando o Retomar

    def test_cota_ainda_esgotada_o_item_espera(self):
        i46, _ = self.devolver({"deepseek"})
        self.assertEqual(i46["status"], "parado")


if __name__ == "__main__":
    unittest.main()

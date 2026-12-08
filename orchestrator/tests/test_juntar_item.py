"""O PR aprovado de um item que não junta porque a principal mudou só no backlog (jobs 332 e 337 do DW3): o deliver
atualiza a branch no worker, sem agente nem job novo, e tenta o merge de novo (graph.juntar_item). Sem banco:

    cd orchestrator && python3 -m unittest tests.test_juntar_item
"""

import unittest
from unittest import mock

from app import graph, github

JOB = {"id": 337, "title": "item 20", "repo": "d/r", "agent": "opencode"}
REPO = {"connection_id": 1, "full_name": "d/r", "default_branch": "main"}
TICKET = {"kind": "projeto", "projeto": 3}


class JuntarItem(unittest.TestCase):
    def rodar(self, merges: list, atualizacoes: list, com_gates: bool = False) -> tuple[dict, list, list]:
        r = {"pr_number": 23}
        chamados = []

        def merge(*a, **kw):
            m = merges.pop(0)
            if isinstance(m, Exception):
                raise m
            return m

        def dispatch(job, key, step, extra=None, **kw):
            chamados.append((key, step, extra))
            return atualizacoes.pop(0)
        with mock.patch.object(graph.github, "merge_pull_request", side_effect=merge), \
                mock.patch.object(graph, "dispatch", side_effect=dispatch), \
                mock.patch.object(graph, "juntar_com_gates", return_value=com_gates), \
                mock.patch.object(graph.db, "event") as event, mock.patch.object(graph, "ESPERA_MERGEABLE_S", 0):
            graph.juntar_item(JOB, REPO, TICKET, r)
        return r, chamados, [c.args[2] for c in event.call_args_list]

    def test_conflito_so_no_backlog_atualiza_e_junta_no_mesmo_job(self):
        r, chamados, eventos = self.rodar([github.GitHubError("405 conflict", 405), {"merged": True}],
                                          [{"atualizado": True, "commit": "abc", "arquivos": ["projeto/backlog.json"]}])
        self.assertTrue(r["merged"])
        self.assertNotIn("conflito", r)
        self.assertEqual(r["atualizado_no_deliver"], 1)
        self.assertEqual([(k, s, e["juntar_principal"]) for k, s, e in chamados], [("deliver-atualizar-1", "deliver", True)])
        self.assertTrue(any("sem agente" in e for e in eventos))

    def test_codigo_mudou_vira_o_job_de_conflito(self):
        r, chamados, _ = self.rodar([github.GitHubError("405 conflict", 405)],
                                    [{"atualizado": False, "motivo": "a principal mudou src/m3.c"}])
        self.assertTrue(r["conflito"])
        self.assertNotIn("merged", r)
        self.assertEqual(len(chamados), 1)

    def test_corrida_com_o_gerente_tenta_ate_o_limite(self):
        conflito = github.GitHubError("405 conflict", 405)
        r, chamados, _ = self.rodar([conflito] * (graph.ATUALIZAR_NO_DELIVER + 1),
                                    [{"atualizado": True, "arquivos": ["projeto/backlog.json"]}] * graph.ATUALIZAR_NO_DELIVER)
        self.assertTrue(r["conflito"])
        self.assertEqual(len(chamados), graph.ATUALIZAR_NO_DELIVER)

    def test_com_gates_codigo_da_principal_junta_roda_gates_e_envia(self):
        # DW3, 03/11: o item aprovado ficava atrás da principal porque outro entrou antes, e o job de conflito custava caro.
        conflito = github.GitHubError("405 conflict", 405)
        r, chamados, eventos = self.rodar(
            [conflito, {"merged": True}],
            [{"atualizado": False, "juntado": "s" * 40, "arquivos": ["src/m3.c"], "codigo": ["src/m3.c"]},
             {"ok": True, "gates": {"tests": {"ok": True}}},
             {"atualizado": True, "commit": "s" * 40}], com_gates=True)
        self.assertTrue(r["merged"])
        self.assertNotIn("conflito", r)
        self.assertEqual([k for k, _, _ in chamados], ["deliver-atualizar-1", "gates-atualizar-1", "deliver-enviar-1"])
        self.assertTrue(chamados[0][2]["com_gates"])
        self.assertEqual(chamados[1][2]["exige_head"], "s" * 40)
        self.assertEqual(chamados[2][2]["enviar_juntado"], "s" * 40)
        self.assertTrue(any("gates rodam sobre ele" in e for e in eventos))

    def test_com_gates_que_falham_vira_o_job_de_conflito_sem_enviar(self):
        r, chamados, eventos = self.rodar(
            [github.GitHubError("405 conflict", 405)],
            [{"atualizado": False, "juntado": "s" * 40, "codigo": ["src/m3.c"]},
             {"ok": False, "gates": {"tests": {"ok": False}, "lint": {"ok": True}}}], com_gates=True)
        self.assertTrue(r["conflito"])
        self.assertEqual([k for k, _, _ in chamados], ["deliver-atualizar-1", "gates-atualizar-1"])
        self.assertTrue(any("gates do merge com a principal falharam (tests)" in e for e in eventos))

    def test_com_gates_que_nao_rodam_vira_o_job_de_conflito(self):
        conflito = github.GitHubError("405 conflict", 405)
        r = {"pr_number": 23}

        def dispatch(job, key, step, extra=None, **kw):
            if step == "gates":
                raise graph.StepFailed("gates-atualizar-1: a pasta do job não está no merge")
            return {"atualizado": False, "juntado": "s" * 40}
        with mock.patch.object(graph.github, "merge_pull_request", side_effect=conflito), \
                mock.patch.object(graph, "dispatch", side_effect=dispatch), \
                mock.patch.object(graph, "juntar_com_gates", return_value=True), \
                mock.patch.object(graph.db, "event"), mock.patch.object(graph, "ESPERA_MERGEABLE_S", 0):
            graph.juntar_item(JOB, REPO, TICKET, r)
        self.assertTrue(r["conflito"])

    def test_juntar_com_gates_do_projeto_ou_padrao(self):
        with mock.patch.object(graph.db, "one", return_value={"juntar_com_gates": None}):
            self.assertEqual(graph.juntar_com_gates(TICKET), graph.JUNTAR_COM_GATES)
        with mock.patch.object(graph.db, "one", return_value={"juntar_com_gates": False}):
            self.assertFalse(graph.juntar_com_gates(TICKET))
        self.assertFalse(graph.juntar_com_gates({"kind": "issue"}))

    def test_outro_erro_nao_atualiza(self):
        r, chamados, _ = self.rodar([github.GitHubError("403 forbidden", 403)], [])
        self.assertEqual(chamados, [])
        self.assertNotIn("conflito", r)
        self.assertNotIn("merged", r)


if __name__ == "__main__":
    unittest.main()

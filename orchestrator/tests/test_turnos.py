"""O teto de turnos do Coder pela estimativa do plano (graph.turnos_do_plano, teto_por_estimativa, _dispatch) e o campo
turnos do backlog do projeto. Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import json
import unittest
from unittest import mock

from app import graph, projetos


class Estimativa(unittest.TestCase):
    def test_le_a_linha_do_plano(self):
        plano = "Confirmação: x\n\n- a.py:1-10\n\nTurnos: 30\nComplexidade: média"
        self.assertEqual(graph.turnos_do_plano(plano), 30)
        self.assertEqual(graph.turnos_do_plano("**Turnos:** 120"), 120)
        self.assertIsNone(graph.turnos_do_plano("sem estimativa"))
        self.assertIsNone(graph.turnos_do_plano("Turnos: 0"))

    def test_teto_com_folga_e_limites(self):
        self.assertEqual(graph.teto_por_estimativa(30, 80), 45)
        self.assertEqual(graph.teto_por_estimativa(4, 80), graph.TURNOS_MIN)
        self.assertEqual(graph.teto_por_estimativa(400, 80), 160)  # no máximo 2x o das regras

    def test_backlog_guarda_turnos_validos(self):
        texto = json.dumps({"itens": [{"id": "1", "titulo": "a", "descricao": "d", "criterio": "c", "turnos": 60},
                                      {"id": "2", "titulo": "b", "descricao": "d", "criterio": "c", "turnos": 9999},
                                      {"id": "3", "titulo": "c", "descricao": "d", "criterio": "c", "turnos": True}]})
        itens = projetos.ler_backlog(texto, 10)
        self.assertEqual(itens[0]["turnos"], 60)
        self.assertNotIn("turnos", itens[1])
        self.assertNotIn("turnos", itens[2])


class Dispatch(unittest.TestCase):
    def test_estimativa_troca_o_teto_do_passo(self):
        rows, events = [], []

        def one(sql, *a):
            if "FROM tasks" in sql:
                return {"status": "done", "result": {}, "error": None} if "status" in sql else None
            return {"status": "running", "ticket": {}}

        with mock.patch.object(graph.db, "one", side_effect=one), \
             mock.patch.object(graph.db, "q", side_effect=lambda sql, *a: rows.append((sql, a))), \
             mock.patch.object(graph.db, "set_job"), mock.patch.object(graph.db, "job_rodando", return_value=True), mock.patch.object(graph.db, "log"), \
             mock.patch.object(graph.db, "event", side_effect=lambda *a: events.append(a)), \
             mock.patch.object(graph.esteira, "aplicar_perfil", side_effect=lambda job, step, extra: ({}, extra)), \
             mock.patch.object(graph.esteira, "regras", return_value={}), \
             mock.patch.object(graph.budget, "check", return_value={"limits": {"max_turns": 80, "budget_usd": 3.0}}), \
             mock.patch.object(graph.mecanismos, "do_job", return_value={}), \
             mock.patch.object(graph.memory, "block", return_value=""), \
             mock.patch.object(graph.memory, "similar_block", return_value=("", [])), \
             mock.patch.object(graph, "plan_step", return_value="sempre"), \
             mock.patch.object(graph.replicas, "task_waiter") as w, mock.patch.object(graph.replicas, "lost", return_value=False):
            w.return_value.__enter__.return_value = mock.Mock()
            graph._dispatch({"id": 5, "title": "t", "issue": "i", "repo": "r", "agent": "opencode"}, "code", "code",
                            {"prompt": "p", "turnos_estimados": 100}, 5)
        payload = next(a[3].obj for sql, a in rows if "INSERT INTO tasks" in sql)
        self.assertEqual(payload["limits"], {"max_turns": 150, "budget_usd": 3.0})
        self.assertTrue(any("teto de 150 turnos" in e[2] for e in events))


if __name__ == "__main__":
    unittest.main()

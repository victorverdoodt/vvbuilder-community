"""A entrega no workspace do VVPost (grafo_entrega.deliver): sem PR, a aprovação já junta na principal do orquestrador,
para a execução avulsa e para o item de projeto na vez dele."""

from __future__ import annotations

import unittest
from unittest import mock

from app import graph


class EntregaVvpost(unittest.TestCase):
    def entregar(self, ticket: dict, vez: bool = False):
        repo = {"kind": "vvpost", "connection_id": None, "full_name": None, "default_branch": "main"}

        def one(sql, *a):
            return repo if "FROM repos" in sql else {"ticket": ticket}
        job = {"id": 41, "title": "t", "issue": "i", "repo": "ws", "agent": "auto", "max_fixes": 2, "require_approval": True}
        with mock.patch.object(graph, "job_of", return_value=job), mock.patch.object(graph.db, "one", side_effect=one), \
                mock.patch.object(graph, "continuacao_sem_pr", return_value=None), \
                mock.patch.object(graph, "dispatch", return_value={"branch": "vvbuilder/job-41"}), \
                mock.patch.object(graph.db, "event"), mock.patch.object(graph.db, "merge_result"), mock.patch.object(graph.db, "set_job"), \
                mock.patch.object(graph, "app_of", return_value=None), \
                mock.patch.object(graph, "esperar_a_vez", return_value=vez) as esperar, \
                mock.patch.object(graph, "juntar_vvpost") as juntar:
            graph.deliver({"job_id": 41, "approval": {"by": "victor"}})
        return esperar, juntar

    def test_execucao_avulsa_aprovada_entra_na_principal(self):
        esperar, juntar = self.entregar({"kind": "execucao"})
        esperar.assert_not_called()
        juntar.assert_called_once()

    def test_item_de_projeto_junta_na_vez_dele(self):
        _, juntar = self.entregar({"kind": "projeto", "projeto": 2})
        juntar.assert_called_once()
        _, juntar = self.entregar({"kind": "projeto", "projeto": 2}, vez=True)
        juntar.assert_not_called()


if __name__ == "__main__":
    unittest.main()

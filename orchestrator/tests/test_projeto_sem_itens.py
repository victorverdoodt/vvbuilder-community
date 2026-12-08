"""Projeto 2 do vídeo: parou na fase do plano com o PR do plano já entrado e os itens vazios. O Retomar o mandava para a
execução, que via zero pendentes e concluía o projeto vazio sem ler o backlog."""
import unittest
from unittest import mock

from fastapi import HTTPException

from app import projetos
from tests.test_projetos import ComTick, arquivo, item

ENTROU = {"status": "delivered", "delivery": {"merged": True}}


class ProjetoSemItens(ComTick):

    def retomar(self, p):
        updates = []
        with mock.patch.object(projetos, "_job", return_value=ENTROU), \
             mock.patch.object(projetos, "gasto", return_value=0.0), \
             mock.patch.object(projetos.db, "one", return_value=p), \
             mock.patch.object(projetos.db, "q", side_effect=lambda sql, *a: updates.append((sql, a)) or []), \
             mock.patch.object(projetos.db, "log"):
            self.assertEqual(projetos.retomar(3, projetos.RetomarInput()), {"ok": True})
        return updates

    def test_retomar_com_plano_entrado_e_sem_itens_volta_a_planejar(self):
        updates = self.retomar(self.projeto(status="parado"))
        self.assertIn("status = 'planejando'", updates[-1][0])
        self.assertFalse(any("status = 'executando'" in sql for sql, _ in updates))

    def test_retomar_aceita_o_concluido_vazio(self):
        updates = self.retomar(self.projeto(status="concluido"))
        self.assertIn("status = 'planejando'", updates[-1][0])
        self.assertIn("finished_at = NULL", updates[-1][0])

    def test_concluido_com_itens_sem_item_novo_nao_se_retoma(self):
        # Com item novo na principal ele volta (test_projetos.RetomarConcluido); sem, fica concluído.
        p = self.projeto(status="concluido", itens=[item("1", "feito")])
        with mock.patch.object(projetos.db, "one", side_effect=lambda sql, *a: p if "FROM projetos" in sql else {"connection_id": 1, "full_name": "d/r", "default_branch": "main"}), \
             mock.patch.object(projetos, "backlog_do_repo", return_value=arquivo(("1", None))), \
             mock.patch.object(projetos.db, "q", return_value=[]), mock.patch.object(projetos.db, "log"):
            projetos._relido.pop(p["id"], None)
            with self.assertRaises(HTTPException) as e:
                projetos.retomar(3, projetos.RetomarInput())
        self.assertEqual(e.exception.status_code, 409)

    def test_execucao_sem_itens_volta_a_ler_o_backlog_em_vez_de_concluir(self):
        _, updates = self.tick(self.projeto(status="executando"), ENTROU)
        self.assertEqual(len(updates), 1)
        self.assertIn("status = 'planejando'", updates[0][0])
        self.assertFalse(any("concluido" in sql for sql, _ in updates))

    def test_depois_o_plano_le_o_backlog(self):
        _, updates = self.tick(self.projeto(status="planejando"), ENTROU)
        self.assertIn("status = 'executando'", updates[0][0])
        self.assertEqual(len(updates[0][1][0].obj), 2)


if __name__ == "__main__":
    unittest.main()

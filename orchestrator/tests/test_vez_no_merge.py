"""Fila de merge do projeto: o item que já conflitou VEZ_CONFLITOS vezes segura o merge dos vizinhos até entrar (o M3 do
DW3 foi aprovado 3 vezes e conflitou 3 vezes, um vizinho entrando antes em cada uma). Sem banco:

    cd orchestrator && python3 -m unittest tests.test_vez_no_merge
"""

import unittest
from unittest import mock

from app import graph, projetos


def item(i, status="rodando", conflitos=0):
    return {"id": i, "status": status, "tentativas": [{"status": "conflito"}] * conflitos}


class DonoDaVez(unittest.TestCase):
    def test_quem_conflitou_duas_vezes_segura_a_vez(self):
        itens = [item("19"), item("M3", conflitos=2), item("20", conflitos=1)]
        self.assertEqual(projetos.dono_da_vez(itens)["id"], "M3")
        self.assertIsNone(projetos.dono_da_vez([item("M3", conflitos=1), item("20")]))
        self.assertIsNone(projetos.dono_da_vez([item("M3", "feito", conflitos=3)]))
        with mock.patch.object(projetos, "VEZ_CONFLITOS", 0):
            self.assertIsNone(projetos.dono_da_vez(itens))

    def test_o_que_conflitou_volta_primeiro_para_a_fila(self):
        itens = [{**item("19", "pendente"), "depende_de": []}, {**item("M3", "pendente", conflitos=1), "depende_de": []}]
        self.assertEqual([i["id"] for i in projetos.prontos(itens)], ["M3", "19"])


class EsperarAVez(unittest.TestCase):
    def rodar(self, item_do_job: str, estados: list[list[dict]], status_job="running"):
        p = {"itens": None, "status": "rodando"}
        sequencia = iter(estados)
        eventos, resultados = [], []

        def one(sql, *a):
            if "FROM projetos" in sql:
                return {**p, "itens": next(sequencia)}
            return {"status": status_job}
        with mock.patch.object(graph.db, "one", side_effect=one), mock.patch.object(graph.db, "q"), \
                mock.patch.object(graph.db, "event", side_effect=lambda j, k, t, s=None: eventos.append(t)), \
                mock.patch.object(graph.db, "merge_result", side_effect=lambda j, r: resultados.append(r)), \
                mock.patch.object(graph.replicas, "lost", return_value=False), mock.patch.object(graph, "ESPERA_VEZ_S", 0):
            graph.esperar_a_vez({"id": 340}, {"kind": "projeto", "projeto": 3, "item": item_do_job})
        return eventos, resultados

    def test_vizinho_espera_o_dono_entrar(self):
        com_dono = [item("M3", conflitos=2), item("21")]
        entrou = [item("M3", "feito", conflitos=2), item("21")]
        eventos, resultados = self.rodar("21", [com_dono, com_dono, entrou])
        self.assertEqual(resultados[0]["esperando_vez"]["item"], "M3")
        self.assertTrue(any("fila de merge" in e for e in eventos))
        self.assertTrue(any("passou" in e for e in eventos))

    def test_o_dono_nao_espera(self):
        eventos, resultados = self.rodar("M3", [[item("M3", conflitos=2), item("21")]])
        self.assertEqual((eventos, resultados), ([], []))

    def test_cancelado_para_de_esperar(self):
        com_dono = [item("M3", conflitos=2), item("21")]
        with self.assertRaises(graph.Cancelled):
            self.rodar("21", [com_dono] * 3, status_job="cancelled")


if __name__ == "__main__":
    unittest.main()

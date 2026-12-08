"""O merge do deliver que o GitHub recusa com 5xx ou sem resposta (DW3, 03/11: um 502 no merge virou falha do item e um
job novo do zero) é da máquina, não do item: github.merge_pull_request tenta de novo com espera, relendo o PR antes;
graph.juntar_item marca merge_pendente; e o tick do projeto (projetos._fim_do_item) refaz só o merge. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_merge_transitorio
"""

import unittest
from unittest import mock

from app import graph, github, projetos


def e502():
    return github.GitHubError("GitHub respondeu 502 em PUT /repos/d/r/pulls/23/merge: Bad Gateway", 502)


class Merge(unittest.TestCase):
    def rodar(self, respostas: list):
        chamadas, esperas = [], []

        def call(method, path, token=None, body=None, **kw):
            chamadas.append(method)
            r = respostas.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        with mock.patch.object(github, "installation_token", return_value="t"), \
                mock.patch.object(github, "call", side_effect=call), \
                mock.patch.object(github, "_dormir", side_effect=esperas.append), \
                mock.patch.object(github, "ESPERAS_MERGE", [10, 30, 90]):
            try:
                return github.merge_pull_request(1, "d/r", 23, "item"), chamadas, esperas
            except github.GitHubError as e:
                return e, chamadas, esperas

    def test_502_seguido_de_sucesso(self):
        r, chamadas, esperas = self.rodar([{"state": "open"}, e502(), {"state": "open"}, {"merged": True, "sha": "abc"}])
        self.assertEqual(r, {"merged": True, "sha": "abc"})
        self.assertEqual(chamadas, ["GET", "PUT", "GET", "PUT"])
        self.assertEqual(esperas, [10])

    def test_o_502_que_juntou_mesmo_assim_nao_junta_de_novo(self):
        r, chamadas, _ = self.rodar([{"state": "open"}, e502(), {"merged": True, "merge_commit_sha": "abc"}])
        self.assertTrue(r["already"])
        self.assertEqual(chamadas, ["GET", "PUT", "GET"])

    def test_502_persistente_sobe_como_transitorio(self):
        r, chamadas, esperas = self.rodar([{"state": "open"}, e502()] * 4)
        self.assertIsInstance(r, github.GitHubError)
        self.assertTrue(github.transitorio(r))
        self.assertEqual(esperas, [10, 30, 90])
        self.assertEqual(chamadas.count("PUT"), 4)

    def test_sem_resposta_tambem_e_transitorio(self):
        r, _, esperas = self.rodar([github.GitHubError("GitHub inacessível (x): timed out"), {"state": "open"}, {"merged": True}])
        self.assertEqual(r, {"merged": True})
        self.assertEqual(esperas, [10])

    def test_conflito_e_permissao_nao_esperam(self):
        for status in (403, 405, 409):
            r, _, esperas = self.rodar([{"state": "open"}, github.GitHubError("x", status)])
            self.assertEqual((r.status, esperas), (status, []))
            self.assertFalse(github.transitorio(r))

    def test_pr_fechado_na_espera_nao_se_junta(self):
        r, chamadas, _ = self.rodar([{"state": "open"}, e502(), {"state": "closed"}])
        self.assertEqual(r.status, 422)
        self.assertEqual(chamadas, ["GET", "PUT", "GET"])


class Juntar(unittest.TestCase):
    def test_502_persistente_deixa_o_merge_pendente_sem_conflito(self):
        r = {"pr_number": 23}
        with mock.patch.object(graph.github, "merge_pull_request", side_effect=e502()), \
                mock.patch.object(graph, "dispatch") as dispatch, mock.patch.object(graph.db, "event") as event:
            graph.juntar_item({"id": 337, "title": "item 20"}, {"connection_id": 1, "full_name": "d/r", "default_branch": "main"},
                              {"projeto": 3}, r)
        self.assertIn("502", r["merge_pendente"])
        self.assertNotIn("merged", r)
        self.assertNotIn("conflito", r)
        dispatch.assert_not_called()
        self.assertEqual(event.call_args.args[1], "warn")


class Tick(unittest.TestCase):
    """projetos._fim_do_item com um job entregue cujo merge ficou pendente."""

    def rodar(self, merge, entrega_extra=None, tentativas=None):
        entrega = {"pr_number": 23, "branch": "vvbuilder/job-337", "merge_pendente": "502", **(entrega_extra or {})}
        job = {"status": "delivered", "title": "item 20", "delivery": entrega, "ticket": {"projeto": 3}}
        p = {"id": 3, "repo": "d/r", "itens": []}
        rodando = {"id": "20", "status": "rodando", "job_id": 337, "tentativas": tentativas or []}
        updates = []
        with mock.patch.object(projetos, "_job", return_value=job), \
                mock.patch.object(projetos.db, "one", return_value={"connection_id": 1, "full_name": "d/r", "default_branch": "main"}), \
                mock.patch.object(projetos.db, "q", side_effect=lambda sql, *a: updates.append(a)), \
                mock.patch.object(projetos.db, "event"), mock.patch.object(projetos.db, "log"), \
                mock.patch.object(projetos, "_reler"), mock.patch.object(projetos, "_salvar"), \
                mock.patch.object(projetos.github, "merge_pull_request", side_effect=merge) as m:
            motivo = projetos._fim_do_item(p, rodando)
        return motivo, rodando, updates, m

    def test_merge_repetido_entra_e_o_item_fica_feito(self):
        motivo, rodando, updates, m = self.rodar([{"merged": True}])
        self.assertIsNone(motivo)
        self.assertEqual(rodando["status"], "feito")
        self.assertEqual(rodando["tentativas"], [])
        self.assertEqual(m.call_args.kwargs["esperas"], [])  # o tick não dorme: as esperas são entre os ticks
        self.assertIn('"merged": true', updates[-1][1])

    def test_502_de_novo_segue_esperando_sem_gastar_tentativa(self):
        motivo, rodando, updates, _ = self.rodar(e502())
        self.assertIsNone(motivo)
        self.assertEqual((rodando["status"], rodando["job_id"], rodando["tentativas"]), ("rodando", 337, []))
        self.assertIn('"merge_retentativas": 1', updates[-1][1])

    def test_antes_da_hora_nao_chama_o_github(self):
        _, rodando, _, m = self.rodar(e502(), {"merge_proxima": 9e12})
        m.assert_not_called()
        self.assertEqual(rodando["status"], "rodando")

    def test_502_persistente_vira_falha_da_maquina_nao_do_item(self):
        motivo, rodando, _, _ = self.rodar(e502(), {"merge_retentativas": projetos.MERGE_PENDENTE_MAX - 1})
        self.assertIsNone(motivo)
        self.assertEqual(rodando["status"], "pendente")
        self.assertEqual(rodando["tentativas"][-1]["status"], "tempo")  # não conta em TENTATIVAS
        self.assertIn("502", rodando["tentativas"][-1]["erro"])

    def test_conflito_na_repeticao_segue_o_caminho_do_conflito(self):
        _, rodando, _, _ = self.rodar(github.GitHubError("405", 405))
        self.assertEqual(rodando["tentativas"][-1]["status"], "conflito")

    def test_falha_por_tempo_reconhece_o_github(self):
        self.assertTrue(projetos.POR_TEMPO.search(str(e502())))
        self.assertTrue(projetos.POR_TEMPO.search("GitHub inacessível (https://api.github.com/x): timed out"))
        self.assertFalse(projetos.POR_TEMPO.search("GitHub respondeu 422 em POST /x"))


if __name__ == "__main__":
    unittest.main()

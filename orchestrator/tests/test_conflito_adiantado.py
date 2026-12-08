"""Conflito adiantado (DW3, 03/11: "não tem como adiantar e já ir resolvendo os conflitos para ganhar tempo da fila de
merge"): o item aprovado que conflitou abre a resolução fora das vagas, e o item que espera a vez no merge ensaia o merge
com a principal nova (graph.ensaiar_merge), para o conflito sair da fila antes da vez. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_conflito_adiantado
"""

import base64
import json
import unittest
from unittest import mock

from app import graph, projetos
from tests.test_projetos import ComTick, arquivo, item

REPO = {"connection_id": 1, "full_name": "d/r", "default_branch": "main"}
TICKET = {"kind": "projeto", "projeto": 3, "item": "21"}


def com_conflitos(id_, n, **kw):
    t = {"job_id": 40, "status": "conflito", "branch": f"vvbuilder/job-{id_}", "pr": 6}
    return item(id_, tentativas=[t] * n, **kw)


class ResolucaoForaDasVagas(ComTick):
    def test_resolucao_abre_com_as_vagas_ocupadas(self):
        p = self.projeto(paralelo=2, itens=[com_conflitos("19", 1, depende_de=[]), item("20", "rodando", 45, depende_de=[]),
                                             item("21", "rodando", 46, depende_de=[]), item("22", depende_de=[])])
        criados, _ = self.tick(p, {"status": "running"})
        # O 19 conflitou e resolve já; o 22 (item novo) espera uma vaga.
        self.assertEqual([(c[0], c[1]) for c in criados], [("conflito", "19")])

    def test_desligado_no_projeto_espera_a_vaga(self):
        p = self.projeto(paralelo=2, adiantar_conflitos=False,
                         itens=[com_conflitos("19", 1, depende_de=[]), item("20", "rodando", 45, depende_de=[]),
                                item("21", "rodando", 46, depende_de=[])])
        criados, _ = self.tick(p, {"status": "running"})
        self.assertEqual(criados, [])

    def test_a_resolucao_nao_tira_a_vaga_do_item_novo(self):
        p = self.projeto(paralelo=2, itens=[com_conflitos("19", 1, depende_de=[]), item("20", "rodando", 45, depende_de=[]),
                                             item("22", depende_de=[])])
        # Com vaga, o backlog é relido antes de despachar: o arquivo diz o mesmo que o projeto.
        criados, _ = self.tick(p, {"status": "running"}, backlog=arquivo(("19", []), ("20", []), ("22", [])))
        self.assertEqual([(c[0], c[1]) for c in criados], [("conflito", "19"), ("execucao", "22")])

    def test_padrao_e_do_ambiente(self):
        self.assertEqual(projetos.adiantar_conflitos({}), projetos.ADIANTAR_CONFLITOS)
        self.assertTrue(projetos.adiantar_conflitos({"adiantar_conflitos": True}))
        with mock.patch.object(projetos, "ADIANTAR_CONFLITOS", False):
            self.assertFalse(projetos.adiantar_conflitos({"adiantar_conflitos": None}))


class EnsaioNaEsperaDaVez(unittest.TestCase):
    def rodar(self, estados: list[list[dict]], prs: list[dict], passos: list[dict], com_gates=False, adiantar=None):
        sequencia = iter(estados)
        chamados, eventos, r = [], [], {"pr_number": 23}

        def one(sql, *a):
            if "FROM projetos" in sql:
                return {"itens": next(sequencia), "status": "executando", "adiantar_conflitos": adiantar}
            return {"status": "running"}

        def dispatch(job, key, step, extra=None, **kw):
            chamados.append((key, step, extra))
            return passos.pop(0)
        with mock.patch.object(graph.db, "one", side_effect=one), mock.patch.object(graph.db, "q"), \
                mock.patch.object(graph.db, "event", side_effect=lambda j, k, t, s=None: eventos.append(t)), \
                mock.patch.object(graph.db, "merge_result"), mock.patch.object(graph.replicas, "lost", return_value=False), \
                mock.patch.object(graph.github, "pull_request", side_effect=lambda *a: prs.pop(0)) as pull, \
                mock.patch.object(graph, "dispatch", side_effect=dispatch), \
                mock.patch.object(graph, "juntar_com_gates", return_value=com_gates), \
                mock.patch.object(graph, "colide_com_o_dono", return_value=True), \
                mock.patch.object(graph, "ESPERA_VEZ_S", 0), mock.patch.object(graph, "ENSAIO_S", 0):
            saiu = graph.esperar_a_vez({"id": 346}, TICKET, REPO, r)
        return saiu, r, chamados, eventos, pull.call_count

    def test_conflito_em_codigo_sai_da_fila_na_hora(self):
        dono = [com_conflitos("M3", 2, status="rodando"), item("21", "rodando")]
        saiu, r, chamados, eventos, _ = self.rodar([dono, dono, dono], [{"mergeable": True}, {"mergeable": False}],
                                                   [{"atualizado": False, "motivo": "a principal mudou src/m3.c"}])
        self.assertTrue(saiu)
        self.assertTrue(r["conflito"])
        self.assertEqual([(k, s, e["juntar_principal"]) for k, s, e in chamados], [("deliver-ensaio-1", "deliver", True)])
        self.assertTrue(any("sem esperar o item M3" in e for e in eventos))

    def test_so_backlog_atualiza_e_segue_esperando(self):
        dono = [com_conflitos("M3", 2, status="rodando"), item("21", "rodando")]
        entrou = [com_conflitos("M3", 2, status="feito"), item("21", "rodando")]
        saiu, r, chamados, eventos, _ = self.rodar([dono, entrou], [{"mergeable": False}],
                                                   [{"atualizado": True, "commit": "abc1234567"}])
        self.assertFalse(saiu)
        self.assertNotIn("conflito", r)
        self.assertEqual(len(chamados), 1)
        self.assertTrue(any("pronto para a vez" in e for e in eventos))

    def test_com_gates_roda_os_gates_do_merge_no_ensaio(self):
        dono = [com_conflitos("M3", 2, status="rodando"), item("21", "rodando")]
        entrou = [com_conflitos("M3", 2, status="feito"), item("21", "rodando")]
        sha = "b" * 40
        saiu, _, chamados, _, _ = self.rodar([dono, entrou], [{"mergeable": False}],
                                             [{"atualizado": False, "juntado": sha, "codigo": ["src/m3.c"]},
                                              {"ok": True, "gates": {}}, {"atualizado": True, "commit": sha}], com_gates=True)
        self.assertFalse(saiu)
        self.assertEqual([k for k, _, _ in chamados], ["deliver-ensaio-1", "gates-ensaio-1", "deliver-enviar-ensaio-1"])
        self.assertEqual(chamados[1][2]["exige_head"], sha)

    def test_desligado_nao_ensaia(self):
        dono = [com_conflitos("M3", 2, status="rodando"), item("21", "rodando")]
        entrou = [com_conflitos("M3", 2, status="feito"), item("21", "rodando")]
        saiu, _, chamados, _, consultas = self.rodar([dono, dono, entrou], [], [], adiantar=False)
        self.assertFalse(saiu)
        self.assertEqual((chamados, consultas), ([], 0))

    def test_passo_que_falha_nao_derruba_a_espera(self):
        dono = [com_conflitos("M3", 2, status="rodando"), item("21", "rodando")]
        entrou = [com_conflitos("M3", 2, status="feito"), item("21", "rodando")]
        sequencia = iter([dono, entrou])
        with mock.patch.object(graph.db, "one", side_effect=lambda sql, *a: {"itens": next(sequencia), "status": "executando"}
                               if "FROM projetos" in sql else {"status": "running"}), \
                mock.patch.object(graph.db, "q"), mock.patch.object(graph.db, "event"), mock.patch.object(graph.db, "merge_result"), \
                mock.patch.object(graph.replicas, "lost", return_value=False), \
                mock.patch.object(graph.github, "pull_request", return_value={"mergeable": False}), \
                mock.patch.object(graph, "dispatch", side_effect=graph.StepFailed("worker sumiu")), \
                mock.patch.object(graph, "juntar_com_gates", return_value=False), \
                mock.patch.object(graph, "colide_com_o_dono", return_value=True), \
                mock.patch.object(graph, "ESPERA_VEZ_S", 0), mock.patch.object(graph, "ENSAIO_S", 0):
            self.assertFalse(graph.esperar_a_vez({"id": 346}, TICKET, REPO, {"pr_number": 23}))


class VezSoParaQuemColide(unittest.TestCase):
    """O 36 do DW3 (dono da vez) segurou o 35 por 55 min sem dividir arquivo com ele."""
    def colide(self, meus, do_dono, uniao=None, dono=None, erro=False):
        arquivos = {23: meus, 6: do_dono}

        def call(method, path, token, body=None):
            if erro:
                raise graph.github.GitHubError("502", 502)
            if "/contents/vvbuilder.json" in path:
                if uniao is None:
                    raise graph.github.GitHubError("404", 404)
                return {"content": base64.b64encode(json.dumps({"conflitos": {"uniao": uniao}}).encode()).decode()}
            pr = int(path.split("/pulls/")[1].split("/")[0])
            return [{"filename": a} for a in arquivos[pr]]
        with mock.patch.object(graph.github, "installation_token", return_value="t"), \
                mock.patch.object(graph.github, "call", side_effect=call):
            return graph.colide_com_o_dono(REPO, 23, dono or com_conflitos("36", 2, status="rodando"))

    def test_sem_arquivo_em_comum_nao_colide(self):
        self.assertFalse(self.colide(["src/menu.c"], ["src/batalha.c"]))

    def test_so_backlog_e_acrescimo_em_comum_nao_colide(self):
        self.assertFalse(self.colide(["src/menu.c", "projeto/backlog.json", "evidencias/rodadas.jsonl", "evidencias/INDICE.md"],
                                     ["src/batalha.c", "projeto/backlog.json", "evidencias/rodadas.jsonl", "evidencias/INDICE.md"],
                                     uniao=["evidencias/INDICE.md"]))
        # Sem o vvbuilder.json dizer que o índice é de acréscimo, ele colide.
        self.assertTrue(self.colide(["evidencias/INDICE.md"], ["evidencias/INDICE.md"]))

    def test_codigo_em_comum_colide(self):
        self.assertTrue(self.colide(["src/menu.c", "src/comum.h"], ["src/batalha.c", "src/comum.h"]))

    def test_sem_o_pr_do_dono_ou_sem_github_colide(self):
        self.assertTrue(self.colide(["src/menu.c"], ["src/batalha.c"], dono=item("36", "rodando")))
        self.assertTrue(self.colide(["src/menu.c"], ["src/batalha.c"], erro=True))

    def test_quem_nao_colide_sai_da_espera(self):
        dono = [com_conflitos("36", 2, status="rodando"), item("35", "rodando")]
        eventos = []
        with mock.patch.object(graph.db, "one", side_effect=lambda sql, *a: {"itens": dono, "status": "executando"}
                               if "FROM projetos" in sql else {"status": "running"}), \
                mock.patch.object(graph.db, "q"), mock.patch.object(graph.db, "merge_result"), \
                mock.patch.object(graph.db, "event", side_effect=lambda j, k, t, s=None: eventos.append(t)), \
                mock.patch.object(graph.replicas, "lost", return_value=False), \
                mock.patch.object(graph, "colide_com_o_dono", return_value=False) as colide, \
                mock.patch.object(graph, "ESPERA_VEZ_S", 0):
            self.assertFalse(graph.esperar_a_vez({"id": 346}, {**TICKET, "item": "35"}, REPO, {"pr_number": 23}))
        self.assertEqual(colide.call_args.args[1], 23)
        self.assertTrue(any("não divide arquivo" in e for e in eventos))


class VagasDaPrincipal(unittest.TestCase):
    """O maximo_no_worker dos grupos vem do vvbuilder.json da principal, para a branch antiga não rodar sem ele."""

    def setUp(self):
        graph._MANIFESTO_PRINCIPAL.clear()

    def resposta(self, dados):
        return {"content": base64.b64encode(json.dumps(dados).encode()).decode()}

    def test_le_os_grupos_da_principal_com_cache(self):
        chamadas = []

        def call(metodo, path, token):
            chamadas.append(path)
            return self.resposta({"test": {"grupos": [{"nome": "resto", "maximo_no_worker": 2}, {"nome": "m2"},
                                                      {"nome": "x", "maximo_no_worker": 0}]}})
        with mock.patch.object(graph.db, "one", return_value={"kind": "github", **REPO}), \
                mock.patch.object(graph.github, "installation_token", return_value="t"), mock.patch.object(graph.github, "call", call):
            self.assertEqual(graph.vagas_da_principal("dw3"), {"resto": 2})
            self.assertEqual(graph.vagas_da_principal("dw3"), {"resto": 2})
        self.assertEqual(len(chamadas), 1)
        self.assertIn("ref=main", chamadas[0])

    def test_sem_github_ou_com_erro_e_vazio(self):
        with mock.patch.object(graph.db, "one", return_value={"kind": "local", "connection_id": None, "full_name": "x", "default_branch": "main"}):
            self.assertEqual(graph.vagas_da_principal("dw3"), {})

        def falha(*a):
            raise graph.github.GitHubError("fora")
        with mock.patch.object(graph.db, "one", return_value={"kind": "github", **REPO}), \
                mock.patch.object(graph.github, "installation_token", return_value="t"), mock.patch.object(graph.github, "call", falha):
            self.assertEqual(graph.vagas_da_principal("dw3"), {})


if __name__ == "__main__":
    unittest.main()

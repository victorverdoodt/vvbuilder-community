"""Trem de merge (trem.py; DW3, 04/11: "não seria melhor juntar PRs e fazer um build só com testes de grupo em vez de
cada tarefa competir por máquina?"): com o trem ligado, o PR aprovado espera o lote e libera a vaga; o lote roda a suíte
inteira uma vez, os PRs entram na ordem e, se quebra, a busca binária acha o PR que quebrou. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_trem
"""

import time
import unittest
from unittest import mock

from app import graph, projetos, trem
from tests.test_projetos import ComTick, arquivo, item

REPO = {"connection_id": 1, "full_name": "d/r", "default_branch": "main"}
ENTREGUE_NO_TREM = {"status": "delivered", "delivery": {"no_trem": True, "pr_number": 7, "branch": "vvbuilder/job-40"}}


def no_trem(id_, pr, desde=None, **kw):
    i = item(id_, "no_trem", 40 + pr, **kw)
    return {**i, "trem": {"pr": pr, "branch": f"vvbuilder/job-{40 + pr}", "job_id": 40 + pr, "desde": desde or time.time()}}


class NoTick(ComTick):
    def tick_trem(self, p, job=None, trens=None, backlog=None):
        """O tick com trem.criar capturado e os trens que terminaram (trens) para trem.aplicar."""
        lotes = []
        with mock.patch.object(trem, "criar", side_effect=lambda p_, f: lotes.append([i["id"] for i in f])), \
                mock.patch.object(trem, "_jobs", return_value=[]), mock.patch.object(projetos, "_entrega") as entrega, \
                mock.patch.object(trem, "terminados", return_value=trens or []), mock.patch.object(trem.db, "event"):
            criados, _ = self.tick(p, job, backlog=backlog or arquivo(*((i["id"], i.get("depende_de", [])) for i in p["itens"])))
        return criados, lotes, entrega

    def test_pr_aprovado_espera_o_trem_e_libera_a_vaga(self):
        p = self.projeto(paralelo=1, trem=True, itens=[item("1", "rodando", 40, depende_de=[]), item("2", depende_de=[])])
        criados, lotes, _ = self.tick_trem(p, ENTREGUE_NO_TREM)
        self.assertEqual([i["status"] for i in p["itens"]], ["no_trem", "rodando"])
        self.assertEqual(p["itens"][0]["trem"]["pr"], 7)
        self.assertEqual((criados[0][0], criados[0][1]), ("execucao", "2"))
        self.assertEqual(lotes, [])  # o 2 ainda pode trazer outro PR: o lote espera

    def test_ninguem_mais_vem_o_lote_sai_sem_esperar(self):
        # O 2 depende do 1: até o 1 entrar, nenhum item roda nem pode começar.
        p = self.projeto(trem=True, itens=[item("1", "rodando", 40, depende_de=[]), item("2", depende_de=["1"])])
        criados, lotes, _ = self.tick_trem(p, ENTREGUE_NO_TREM)
        self.assertEqual(lotes, [["1"]])
        self.assertEqual(criados, [])
        self.assertEqual(p["status"], "executando")  # não para por "nenhum item pode começar" nem conclui

    def test_lote_cheio_sai_e_o_resto_espera(self):
        p = self.projeto(trem=True, trem_lote=2, itens=[no_trem("a", 1, 3), no_trem("b", 2, 1), no_trem("c", 3, 2),
                                                         item("d", "rodando", 60, depende_de=[])])
        _, lotes, _ = self.tick_trem(p, {"status": "running"})
        self.assertEqual(lotes, [["b", "c"]])  # os dois mais antigos

    def test_o_mais_antigo_espera_no_maximo_trem_espera_s(self):
        p = self.projeto(trem=True, trem_espera_s=60, itens=[no_trem("a", 1), item("d", "rodando", 60, depende_de=[])])
        _, lotes, _ = self.tick_trem(p, {"status": "running"})
        self.assertEqual(lotes, [])
        p["itens"][0]["trem"]["desde"] = time.time() - 61
        _, lotes, _ = self.tick_trem(p, {"status": "running"})
        self.assertEqual(lotes, [["a"]])

    def test_resultado_do_trem_volta_para_os_itens(self):
        p = self.projeto(trem=True, itens=[no_trem("a", 7), no_trem("b", 8), no_trem("c", 9), no_trem("d", 10),
                                           item("e", "rodando", 60, depende_de=[])])
        res = {"entraram": [7], "culpado": {"pr": 8, "falhou": ["tests"], "saida": "tests: pesado saiu com 1"},
               "conflitados": [{"pr": 9, "arquivos": ["a.c"]}], "voltam": [10]}
        criados, _, entrega = self.tick_trem(p, {"status": "running"}, [{"id": 90, "status": "delivered", "result": {"trem": res}}])
        st = {i["id"]: i["status"] for i in p["itens"]}
        self.assertEqual(st["a"], "feito")
        self.assertEqual(st["d"], "no_trem")
        entrega.assert_called_once_with(47, {"merged": True, "trem": 90})
        b, c = (next(i for i in p["itens"] if i["id"] == x) for x in "bc")
        self.assertEqual(b["tentativas"][-1]["status"], "trem")
        self.assertEqual(c["tentativas"][-1]["status"], "conflito")
        # Os dois são consertados no lugar (fora das vagas, como o conflito adiantado), na branch do PR.
        por_item = {c_[1]: c_ for c_ in criados}
        self.assertEqual(por_item["b"][3], {"branch": "vvbuilder/job-48", "pr": 8, "job": 48, "merge_from": "main", "trem": True})
        self.assertIn("quebrou o lote do trem", por_item["b"][2])
        self.assertIn("pesado saiu com 1", por_item["b"][2])
        self.assertNotIn("trem", por_item["c"][3])

    def test_trem_que_falhou_pela_maquina_deixa_os_prs_na_fila(self):
        p = self.projeto(trem=True, itens=[no_trem("a", 7), item("e", "rodando", 60, depende_de=[])])
        self.tick_trem(p, {"status": "running"}, [{"id": 90, "status": "failed", "result": {"trem": {"erro": "x"}}}])
        self.assertEqual(p["itens"][0]["status"], "no_trem")

    def test_item_que_volta_do_trem_vezes_demais_para_o_projeto(self):
        voltas = [{"job_id": 1, "status": "trem", "pr": 8, "branch": "b"}] * projetos.CONFLITOS
        p = self.projeto(trem=True, itens=[{**no_trem("b", 8), "tentativas": list(voltas)}])
        res = {"entraram": [], "culpado": {"pr": 8, "falhou": ["tests"]}, "conflitados": [], "voltam": []}
        self.tick_trem(p, {"status": "running"}, [{"id": 91, "status": "delivered", "result": {"trem": res}}])
        self.assertEqual(p["itens"][0]["status"], "falhou")


class Lote(unittest.TestCase):
    """trem._trem: a integração, a busca do PR que quebrou e o merge em ordem."""

    def rodar(self, prs, quebra=(), conflita=(), muda=(), merge_erro=None, instavel=0, com_lote=()):
        """muda: os commits novos da principal que o trem vê, um por conferência, antes de juntar."""
        pedidos, juntados, eventos = [], [], []
        estado, muda = {"sha": "base1"}, list(muda)

        def agora(r):
            if muda:
                estado["sha"] = muda.pop(0)
            return estado["sha"]

        def dispatch(job, key, step, extra=None, **kw):
            p = extra["integrar"]
            pedidos.append((key, list(p["prs"]), p["base"]))
            conflita_ = set(conflita) | set(com_lote)
            incl = [n for n in p["prs"] if n not in conflita_]
            base = p["base"] or estado["sha"]
            if len(pedidos) <= instavel:
                return {"ok": False, "gates": {"tests": {"ok": False, "output": "instável"}},
                        "integrar": {"base": base, "incluidos": incl, "conflitados": []}}
            return {"ok": not any(n in quebra for n in incl), "gates": {"tests": {"ok": not any(n in quebra for n in incl), "output": "falhou"}},
                    "integrar": {"base": base, "incluidos": incl, "conflitados": [{"pr": n, "arquivos": ["x"], **({"com_lote": True} if n in com_lote else {})}
                                                                               for n in p["prs"] if n in conflita_]}}

        def merge(cid, repo, pr, title, **kw):
            if merge_erro and pr == merge_erro[0]:
                raise trem.github.GitHubError("não", merge_erro[1])
            juntados.append(pr)
        with mock.patch.object(graph, "dispatch", side_effect=dispatch), \
                mock.patch.object(trem.github, "merge_pull_request", side_effect=merge), \
                mock.patch.object(trem, "principal_agora", side_effect=agora), \
                mock.patch.object(trem.db, "event", side_effect=lambda j, k, t, s=None: eventos.append(t)):
            res = trem._trem({"id": 90, "title": "trem"}, REPO, prs)
        return res, pedidos, juntados

    def test_lote_que_passa_entra_inteiro_na_ordem(self):
        res, pedidos, juntados = self.rodar([1, 2, 3])
        self.assertEqual(juntados, [1, 2, 3])
        self.assertEqual(len(pedidos), 1)  # a suíte uma vez para os três
        self.assertIsNone(res["culpado"])

    def test_busca_binaria_acha_o_pr_que_quebrou(self):
        res, pedidos, juntados = self.rodar([1, 2, 3, 4], quebra={3})
        self.assertEqual([p[1] for p in pedidos], [[1, 2, 3, 4], [1, 2, 3, 4], [1, 2], [1, 2, 3]])
        self.assertTrue(all(p[2] == "base1" for p in pedidos[1:]))  # os prefixos partem da mesma base
        self.assertEqual(juntados, [1, 2])
        self.assertEqual(res["culpado"]["pr"], 3)
        self.assertEqual(res["voltam"], [4])

    def test_regressao_job_442_falha_que_nao_se_repete_nao_culpa_o_pr(self):
        # DW3, 07/11: o trem do PR #93 falhou num teste instável de outro item e virou um job de conserto.
        res, pedidos, juntados = self.rodar([93], instavel=1)
        self.assertEqual([p[1] for p in pedidos], [[93], [93]])
        self.assertEqual(pedidos[1][2], "base1")  # a confirmação parte da mesma base
        self.assertEqual((juntados, res["culpado"]), ([93], None))

    def test_o_primeiro_pr_que_quebra_nao_deixa_ninguem_entrar(self):
        res, pedidos, juntados = self.rodar([1, 2], quebra={1})
        self.assertEqual((juntados, res["culpado"]["pr"], res["voltam"]), ([], 1, [2]))

    def test_pr_que_conflita_sai_do_lote_e_os_outros_entram(self):
        res, _, juntados = self.rodar([1, 2, 3], conflita={2})
        self.assertEqual(juntados, [1, 3])
        self.assertEqual([c["pr"] for c in res["conflitados"]], [2])

    def test_regressao_trem_457_conflito_so_com_o_lote_espera_o_proximo(self):
        # DW3, 07/11: o #95 conflitou com o #93 no mesmo lote, o #93 foi culpado, e o #95 virou o job de conflito 460.
        res, _, juntados = self.rodar([93, 95], quebra={93}, com_lote={95})
        self.assertEqual((juntados, res["culpado"]["pr"], res["conflitados"], res["voltam"]), ([], 93, [], [95]))
        res, _, juntados = self.rodar([1, 2], com_lote={2})
        self.assertEqual((juntados, res["conflitados"], res["voltam"]), ([1], [], [2]))

    def test_principal_que_mudou_no_meio_testa_o_lote_de_novo(self):
        res, pedidos, juntados = self.rodar([1, 2], muda=["base2"])
        self.assertEqual(len(pedidos), 2)
        self.assertEqual(res["base"], "base2")
        self.assertEqual(juntados, [1, 2])

    def test_github_que_recusa_o_merge_por_conflito(self):
        res, _, juntados = self.rodar([1, 2, 3], merge_erro=(2, 405))
        self.assertEqual(juntados, [1])
        self.assertEqual([c["pr"] for c in res["conflitados"]], [2])
        self.assertEqual(res["voltam"], [3])

    def test_github_fora_no_merge_devolve_o_resto_para_a_fila(self):
        res, _, juntados = self.rodar([1, 2], merge_erro=(1, 502))
        self.assertEqual((juntados, res["voltam"], res["conflitados"]), ([], [1, 2], []))


class Opcao(unittest.TestCase):
    def test_desligado_por_padrao(self):
        self.assertFalse(projetos.ProjetoInput(repo="d/r", objetivo="um objetivo", teto_usd=5).trem)
        with mock.patch.object(trem.db, "one", return_value={"trem": None}):
            self.assertFalse(trem.do_job({"kind": "projeto", "projeto": 3, "fase": "execucao"}))

    def test_gates_do_item_sem_os_grupos_de_lote_menos_no_conserto(self):
        with mock.patch.object(trem, "ligado", return_value=True):
            self.assertTrue(trem.gates_sem_lote({"kind": "projeto", "projeto": 3, "fase": "execucao"}))
            self.assertFalse(trem.gates_sem_lote({"kind": "projeto", "projeto": 3, "fase": "conflito",
                                                  "resolver_conflito": {"trem": True}}))
            self.assertFalse(trem.do_job({"kind": "projeto", "projeto": 3, "fase": "planejamento"}))

    def test_deliver_com_trem_nao_junta_o_pr(self):
        repo = {"kind": "github", "connection_id": 1, "full_name": "d/r", "default_branch": "main"}
        ticket = {"kind": "projeto", "projeto": 3, "item": "1", "fase": "execucao"}

        def one(sql, *a):
            return repo if "FROM repos" in sql else {"ticket": ticket}
        job = {"id": 40, "title": "t", "issue": "i", "repo": "d/r", "agent": "auto", "max_fixes": 2, "require_approval": False}
        with mock.patch.object(graph, "job_of", return_value=job), mock.patch.object(graph.db, "one", side_effect=one), \
                mock.patch.object(graph, "continuacao_sem_pr", return_value=None), \
                mock.patch.object(graph, "dispatch", return_value={"branch": "vvbuilder/job-40"}), \
                mock.patch.object(graph.github, "open_pull_request", return_value={"html_url": "u", "number": 7}), \
                mock.patch.object(graph, "pr_body", return_value=""), mock.patch.object(graph.tickets, "notify"), \
                mock.patch.object(graph.db, "event"), mock.patch.object(graph.db, "merge_result"), mock.patch.object(graph.db, "set_job"), \
                mock.patch.object(graph, "app_of", return_value=None), mock.patch.object(trem, "ligado", return_value=True), \
                mock.patch.object(graph, "esperar_a_vez") as vez, mock.patch.object(graph, "juntar_item") as juntar:
            out = graph.deliver({"job_id": 40, "approval": {"by": "auto"}})
        self.assertTrue(out["delivery"]["no_trem"])
        vez.assert_not_called()
        juntar.assert_not_called()


if __name__ == "__main__":
    unittest.main()

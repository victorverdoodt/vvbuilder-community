"""Projetos (projetos.py): o backlog, a condução item a item, o teto do projeto e a aprovação dos itens. Sem banco (o db
é trocado por dublês):

    cd orchestrator && python3 -m unittest discover tests
"""

import json
import unittest
from unittest import mock

from fastapi import HTTPException

from app import budget, graph, projetos

BACKLOG = json.dumps({"itens": [
    {"id": "1", "titulo": "Ler a RAM do jogo", "descricao": "Script no emulador", "criterio": "teste lê o endereço"},
    {"id": "2", "titulo": "Servidor de sala", "descricao": "Socket", "criterio": "dois clientes trocam estado"},
]})


def item(id_, status="pendente", job_id=None, tentativas=None, depende_de=None):
    i = {"id": id_, "titulo": f"item {id_}", "descricao": "d", "criterio": "c", "status": status, "job_id": job_id, "tentativas": tentativas or []}
    return i if depende_de is None else {**i, "depende_de": depende_de}


def arquivo(*itens):
    return json.dumps({"itens": [{"id": i, "titulo": i, "descricao": "d", "criterio": "c", **({"depende_de": d} if d is not None else {})}
                                 for i, d in itens]})


class Backlog(unittest.TestCase):
    def test_le_e_valida(self):
        itens = projetos.ler_backlog(BACKLOG, 30)
        self.assertEqual([(i["id"], i["status"]) for i in itens], [("1", "pendente"), ("2", "pendente")])
        for texto, erro in [("nao", "não é JSON"), ("{}", "itens"), (json.dumps({"itens": [{"titulo": "t"}]}), "não tem descricao, criterio"),
                            (json.dumps({"itens": [{"id": "1", "titulo": "a", "descricao": "b", "criterio": "c"}] * 2}), "se repete")]:
            with self.assertRaisesRegex(projetos.BacklogInvalido, erro):
                projetos.ler_backlog(texto, 30)
        with self.assertRaisesRegex(projetos.BacklogInvalido, "máximo"):
            projetos.ler_backlog(BACKLOG, 1)

    def test_juntar_guarda_os_feitos_e_troca_o_resto(self):
        atuais = [item("1", "feito", 10), item("2", tentativas=[{"job_id": 11, "status": "failed"}]), item("3")]
        novos = projetos.ler_backlog(json.dumps({"itens": [
            {"id": "1", "titulo": "mudou", "descricao": "d", "criterio": "c"},
            {"id": "2b", "titulo": "novo", "descricao": "d", "criterio": "c"},
            {"id": "2", "titulo": "item 2", "descricao": "d", "criterio": "c"}]}), 30)
        out = projetos.juntar(atuais, novos, 30)
        self.assertEqual([(i["id"], i["status"]) for i in out], [("1", "feito"), ("2b", "pendente"), ("2", "pendente")])
        self.assertEqual(out[0]["titulo"], "item 1")
        self.assertEqual(out[2]["tentativas"], [{"job_id": 11, "status": "failed"}])


class ComTick(unittest.TestCase):
    def tick(self, p, job=None, gasto=0.0, backlog=BACKLOG):
        criados, updates = [], []
        with mock.patch.object(projetos, "_job", return_value=job or {}), \
             mock.patch.object(projetos, "gasto", return_value=gasto), \
             mock.patch.object(projetos, "backlog_do_repo", return_value=backlog), \
             mock.patch.object(projetos.db, "one", return_value={"connection_id": 1, "full_name": "d/r", "default_branch": "main"}), \
             mock.patch.object(projetos.db, "q", side_effect=lambda sql, *a: updates.append((sql, a)) or []), \
             mock.patch.object(projetos.db, "log"), \
             mock.patch.object(projetos, "_criar_job", side_effect=lambda p_, fase, t, issue, it=None, conflito=None: criados.append((fase, it, issue, conflito)) or 50):
            (projetos._tick_plano if p["status"] == "planejando" else projetos._tick_execucao)(p)
        return criados, updates

    def projeto(self, **kw):
        return {"id": 3, "repo": "d/r", "objetivo": "multiplayer", "status": "executando", "teto_usd": 50.0, "max_itens": 30,
                "plano_job": 9, "itens": [], **kw}


class Conducao(ComTick):

    def test_plano_entra_e_o_backlog_vira_os_itens(self):
        _, updates = self.tick(self.projeto(status="planejando"), {"status": "delivered", "delivery": {"merged": True}})
        self.assertIn("status = 'executando'", updates[0][0])
        self.assertEqual(len(updates[0][1][0].obj), 2)

    def test_plano_esperando_aprovacao_espera(self):
        _, updates = self.tick(self.projeto(status="planejando"), {"status": "awaiting_approval"})
        self.assertEqual(updates, [])

    def test_plano_recusado_para_o_projeto(self):
        _, updates = self.tick(self.projeto(status="planejando"), {"status": "rejected"})
        self.assertIn("status = 'parado'", updates[0][0])

    def test_item_entra_e_o_proximo_comeca(self):
        p = self.projeto(itens=[item("1", "rodando", 40), item("2")])
        criados, _ = self.tick(p, {"status": "delivered", "delivery": {"merged": True}})
        self.assertEqual([i["status"] for i in p["itens"]], ["feito", "rodando"])
        self.assertEqual((criados[0][0], criados[0][1]), ("execucao", "2"))
        self.assertIn("Critério de pronto", criados[0][2])

    def test_item_que_falha_volta_uma_vez_e_depois_para(self):
        p = self.projeto(itens=[item("1", "rodando", 40)])
        criados, _ = self.tick(p, {"status": "gates_failed"})
        self.assertEqual(p["itens"][0]["status"], "rodando")
        self.assertIn("job #40", criados[0][2])
        p["itens"][0]["job_id"] = 41
        criados, updates = self.tick(p, {"status": "gates_failed"})
        self.assertEqual(criados, [])
        self.assertEqual(p["itens"][0]["status"], "falhou")
        self.assertIn("status = 'parado'", updates[-1][0])

    def test_esperando_pessoa_nao_anda(self):
        p = self.projeto(itens=[item("1", "rodando", 40), item("2")])
        criados, _ = self.tick(p, {"status": "awaiting_approval"})
        self.assertEqual(criados, [])

    def test_teto_para_antes_do_proximo(self):
        criados, updates = self.tick(self.projeto(itens=[item("1")]), gasto=50.0)
        self.assertEqual(criados, [])
        self.assertIn("teto", updates[-1][1][0])

    def test_sem_pendentes_conclui(self):
        _, updates = self.tick(self.projeto(itens=[item("1", "feito", 40)]))
        self.assertIn("status = 'concluido'", updates[-1][0])


class Dependencias(unittest.TestCase):
    def test_sem_campo_depende_do_anterior(self):
        itens = projetos.ler_backlog(BACKLOG, 30)
        self.assertEqual([i["depende_de"] for i in itens], [[], ["1"]])

    def test_valida_ids_e_ciclo(self):
        self.assertEqual(projetos.ler_backlog(arquivo(("a", []), ("b", [])), 30)[1]["depende_de"], [])
        with self.assertRaisesRegex(projetos.BacklogInvalido, "depende de x"):
            projetos.ler_backlog(arquivo(("a", ["x"])), 30)
        with self.assertRaisesRegex(projetos.BacklogInvalido, "ciclo"):
            projetos.ler_backlog(arquivo(("a", ["b"]), ("b", ["a"])), 30)
        with self.assertRaisesRegex(projetos.BacklogInvalido, "não é uma lista"):
            projetos.ler_backlog(arquivo(("a", "b")), 30)
        # O item feito que saiu do arquivo ainda vale como dependência.
        self.assertEqual(projetos.ler_backlog(arquivo(("b", ["a"])), 30, ["a"])[0]["depende_de"], ["a"])

    def test_prontos(self):
        itens = [item("1", "feito"), item("2", depende_de=["1"]), item("3", depende_de=["2"]), item("4", depende_de=[])]
        self.assertEqual([i["id"] for i in projetos.prontos(itens)], ["2", "4"])
        # Itens gravados antes do depende_de seguem a ordem.
        self.assertEqual([i["id"] for i in projetos.prontos([item("1", "feito"), item("2"), item("3")])], ["2"])


class DependenciaOuEImplicita(unittest.TestCase):
    def test_qualquer_de_basta_um(self):
        itens = projetos.ler_backlog(arquivo(("a", []), ("b", []), ("m3", ["a", {"qualquer_de": ["a", "b"]}])), 30)
        m3 = itens[2]
        self.assertEqual((m3["depende_de"], m3["qualquer_de"]), (["a"], [["a", "b"]]))
        estado = [item("a", "feito", depende_de=[]), item("b", depende_de=[]), {**item("m3"), "depende_de": [], "qualquer_de": [["a", "b"]]}]
        self.assertEqual([i["id"] for i in projetos.prontos(estado)], ["b", "m3"])
        estado[0]["status"] = "pendente"
        self.assertEqual([i["id"] for i in projetos.prontos(estado)], ["a", "b"])

    def test_qualquer_de_valida(self):
        for ruim in ([{"qualquer_de": []}], [{"qualquer_de": "a"}], [{"qualquer_de": ["a"], "x": 1}], [{"qualquer_de": ["zz"]}]):
            with self.assertRaises(projetos.BacklogInvalido, msg=ruim):
                projetos.ler_backlog(arquivo(("a", []), ("b", ruim)), 30)
        with self.assertRaisesRegex(projetos.BacklogInvalido, "ciclo"):
            projetos.ler_backlog(arquivo(("a", [{"qualquer_de": ["b"]}]), ("b", ["a"])), 30)

    def test_avisa_quando_a_dependencia_implicita_muda(self):
        # Regressão do DW3: um item inserido antes do 21 tirou dele a dependência do 20, sem aviso.
        antes = projetos.ler_backlog(arquivo(("20", []), ("21", None)), 30)
        depois = projetos.ler_backlog(arquivo(("20", []), ("20b", []), ("21", None)), 30)
        avisos = projetos.avisos_implicitos(antes, depois)
        self.assertEqual(len(avisos), 1)
        self.assertIn("o item 21 não tem depende_de", avisos[0])
        self.assertIn("20b (antes: 20)", avisos[0])
        # Com o depende_de escrito, nada a avisar; igual, também não.
        self.assertEqual(projetos.avisos_implicitos(antes, projetos.ler_backlog(arquivo(("20", []), ("20b", []), ("21", ["20b"])), 30)), [])
        self.assertEqual(projetos.avisos_implicitos(antes, antes), [])


class ReleituraComVaga(ComTick):
    def test_item_novo_sem_dependencia_sai_sem_esperar(self):
        # Regressão do DW3: o 25 (sem dependência) entrou na principal com o 24 esperando o 23, e só saiu no próximo despacho.
        projetos._relido.pop(3, None)
        p = self.projeto(paralelo=2, itens=[item("23", "rodando", 40, depende_de=[]), item("24", depende_de=["23"])])
        criados, _ = self.tick(p, {"status": "running"}, backlog=arquivo(("23", []), ("24", ["23"]), ("25", [])))
        self.assertEqual([c[1] for c in criados], ["25"])

    def test_reler_respeita_o_intervalo(self):
        p = self.projeto(paralelo=2, itens=[item("23", "rodando", 40, depende_de=[]), item("24", depende_de=["23"])])
        projetos._relido[3] = projetos.time.monotonic()
        criados, _ = self.tick(p, {"status": "running"}, backlog=arquivo(("23", []), ("24", ["23"]), ("25", [])))
        self.assertEqual(criados, [])
        projetos._relido[3] -= projetos.RELER_S
        criados, _ = self.tick(p, {"status": "running"}, backlog=arquivo(("23", []), ("24", ["23"]), ("25", [])))
        self.assertEqual([c[1] for c in criados], ["25"])


    def test_rele_sem_vaga_e_mostra_o_backlog_novo(self):
        # Regressão do DW3: com paralelo 2 e dois rodando, o item 31 novo e o depende_de mudado só apareciam quando um
        # item terminava.
        p = self.projeto(paralelo=2, itens=[item("16", "rodando", 40, depende_de=[]), item("17", "rodando", 41, depende_de=[]),
                                            item("18", depende_de=["16", "17"])])
        projetos._relido[3] = projetos.time.monotonic() - projetos.RELER_S
        criados, updates = self.tick(p, {"status": "running"}, backlog=arquivo(("16", []), ("17", []), ("18", ["16"]), ("31", [])))
        self.assertEqual(criados, [])  # sem vaga, nada começa
        self.assertEqual([i["id"] for i in p["itens"]], ["16", "17", "18", "31"])
        self.assertEqual(next(i for i in p["itens"] if i["id"] == "18")["depende_de"], ["16"])
        self.assertTrue(any("SET itens" in u[0] for u in updates))


class BacklogMaiorQueOMaximo(ComTick):
    # Regressão do DW3: com max_itens 40, os itens 42 a 50 do backlog ficavam fora da fila só com uma linha de log.
    def test_corta_no_maximo_e_avisa_quantos_ficaram_de_fora(self):
        projetos._relido.pop(3, None)
        p = self.projeto(max_itens=2, paralelo=1, itens=[item("1", "rodando", 40, depende_de=[]), item("2", depende_de=["1"])])
        criados, updates = self.tick(p, {"status": "running"}, backlog=arquivo(("1", []), ("2", ["1"]), ("3", []), ("4", [])))
        self.assertEqual([i["id"] for i in p["itens"]], ["1", "2"])
        self.assertIn("2 item(ns) do backlog fora da fila (3, 4)", p["aviso_backlog"])
        self.assertIn("PATCH /api/projetos/3", p["aviso_backlog"])
        self.assertTrue(any("aviso_backlog" in u[0] and u[1][0] == p["aviso_backlog"] for u in updates))

    def test_aviso_some_quando_cabe(self):
        projetos._relido.pop(3, None)
        p = self.projeto(max_itens=30, aviso_backlog="velho", itens=[item("1", "rodando", 40, depende_de=[])])
        _, updates = self.tick(p, {"status": "running"}, backlog=arquivo(("1", []), ("2", [])))
        self.assertIsNone(p["aviso_backlog"])
        self.assertIn(("UPDATE projetos SET aviso_backlog = %s WHERE id = %s", (None, 3)), updates)

    def test_backlog_invalido_fica_no_aviso(self):
        projetos._relido.pop(3, None)
        p = self.projeto(itens=[item("1", "rodando", 40, depende_de=[])])
        self.tick(p, {"status": "running"}, backlog="nao")
        self.assertIn("backlog não relido", p["aviso_backlog"])

    def test_aviso_lista_no_maximo_dez_ids(self):
        aviso = projetos.aviso_de_fora([str(n) for n in range(42, 54)], 41, 7)
        self.assertIn("12 item(ns)", aviso)
        self.assertIn("51 e mais 2", aviso)
        self.assertIsNone(projetos.aviso_de_fora([], 41, 7))


class Paralelo(ComTick):
    def test_um_por_vez_no_padrao(self):
        p = self.projeto(itens=[item("1", depende_de=[]), item("2", depende_de=[])])
        criados, _ = self.tick(p)
        self.assertEqual([c[1] for c in criados], ["1"])

    def test_paralelo_comeca_os_prontos_ate_o_limite(self):
        p = self.projeto(paralelo=2, itens=[item("1", depende_de=[]), item("2", depende_de=[]), item("3", depende_de=[]), item("4", depende_de=["1"])])
        # O backlog é relido antes de despachar: o arquivo diz o mesmo que o projeto.
        criados, _ = self.tick(p, backlog=arquivo(("1", []), ("2", []), ("3", []), ("4", ["1"])))
        self.assertEqual([c[1] for c in criados], ["1", "2"])
        # Com os dois rodando, nada começa; quando o 1 entra, o 3 e o 4 ficam prontos e um deles entra na vaga.
        criados, _ = self.tick(p, {"status": "running"})
        self.assertEqual(criados, [])

    def test_teto_conta_o_que_esta_rodando(self):
        p = self.projeto(paralelo=2, teto_usd=10.0, itens=[item("1", "feito"), item("2", "rodando", 40, depende_de=[]), item("3", depende_de=[])])
        criados, updates = self.tick(p, {"status": "running"}, gasto=6.0)
        # Média de US$ 6 por item feito: com um rodando, o próximo passaria do teto. Espera, sem parar o projeto.
        self.assertEqual(criados, [])
        self.assertFalse(any("parado" in u[0] for u in updates))

    def test_conflito_volta_sem_contar_falha(self):
        p = self.projeto(itens=[item("1", "rodando", 40, tentativas=[{"job_id": 39, "status": "gates_failed"}])])
        criados, _ = self.tick(p, {"status": "delivered", "delivery": {"merged": False, "conflito": True}})
        self.assertEqual(p["itens"][0]["status"], "rodando")
        self.assertIn("conflitou", criados[0][2])

    def test_conflito_com_pr_resolve_no_lugar(self):
        p = self.projeto(itens=[item("1", "rodando", 40)])
        criados, _ = self.tick(p, {"status": "delivered", "delivery": {"merged": False, "conflito": True, "branch": "vvbuilder/job-40", "pr_number": 6}})
        fase, it, issue, conflito = criados[0]
        self.assertEqual((fase, it), ("conflito", "1"))
        self.assertEqual(conflito, {"branch": "vvbuilder/job-40", "pr": 6, "job": 40, "merge_from": "main"})
        self.assertIn("Resolva só o conflito", issue)

    def test_dono_da_vez_roda_mesmo_com_as_vagas_ocupadas_pelos_vizinhos(self):
        # Os vizinhos esperam a vez do M3 no deliver e ocupam as duas vagas: sem isto, ninguém entraria até o limite.
        conflito = {"job_id": 40, "status": "conflito", "branch": "vvbuilder/job-40", "pr": 6}
        p = self.projeto(paralelo=2, itens=[item("M3", "pendente", tentativas=[conflito, {**conflito, "job_id": 44}], depende_de=[]),
                                             item("20", "rodando", 45, depende_de=[]), item("21", "rodando", 46, depende_de=[])])
        criados, _ = self.tick(p, {"status": "running"})
        self.assertEqual([(c[0], c[1]) for c in criados], [("conflito", "M3")])

    def test_resolucao_que_falha_nao_conta_e_replaneja_depois_de_duas(self):
        conflito = {"job_id": 40, "status": "conflito", "branch": "vvbuilder/job-40", "pr": 6}
        p = self.projeto(itens=[item("1", "rodando", 41, tentativas=[conflito])])
        criados, updates = self.tick(p, {"status": "gates_failed", "ticket": {"resolver_conflito": {"branch": "vvbuilder/job-40"}}})
        self.assertEqual(criados[0][0], "conflito")  # a primeira resolução falhou: tenta mais uma, no mesmo PR
        self.assertEqual(criados[0][3]["branch"], "vvbuilder/job-40")
        self.assertFalse(any("parado" in u[0] for u in updates))
        p["itens"][0]["job_id"] = 42
        criados, updates = self.tick(p, {"status": "failed", "ticket": {"resolver_conflito": {"branch": "vvbuilder/job-40"}}})
        self.assertEqual(criados[0][0], "execucao")  # duas resoluções sem sucesso: replaneja do zero
        self.assertIn("conflitou", criados[0][2])
        self.assertFalse(any("parado" in u[0] for u in updates))

    def test_resolucao_que_para_pela_maquina_segue_no_mesmo_pr(self):
        from app import projetos_prompts
        conflito = {"job_id": 430, "status": "conflito", "branch": "vvbuilder/job-430", "pr": 95}
        tempo = {"job_id": 467, "status": "tempo", "erro": "infraestrutura: erro no código do worker vm (NameError: x)"}
        it = {"id": "68", "tentativas": [conflito, tempo, {**tempo, "job_id": 468}]}
        self.assertEqual(projetos_prompts.a_resolver(it), conflito)
        falhou = {"job_id": 470, "status": "resolucao_falhou", "resolucao": True}
        self.assertEqual(projetos_prompts.a_resolver({**it, "tentativas": [conflito, falhou, tempo]}), conflito)
        self.assertIsNone(projetos_prompts.a_resolver({**it, "tentativas": [conflito, falhou, tempo, falhou]}))

    def test_as_falhas_contam_desde_a_ultima_entrega(self):
        conflito = {"job_id": 430, "status": "conflito", "branch": "vvbuilder/job-430", "pr": 95}
        p = self.projeto(itens=[item("1", "rodando", 469, tentativas=[{"job_id": 429, "status": "gates_failed"}, conflito])])
        with mock.patch.object(projetos, "RESOLVER_CONFLITO", False):
            criados, updates = self.tick(p, {"status": "failed"})
        self.assertFalse(any("parado" in u[0] for u in updates))  # a 429 é de antes do PR #95: uma falha só
        self.assertNotEqual(p["itens"][0]["status"], "falhou")
        self.assertEqual([c[1] for c in criados], ["1"])  # a tentativa seguinte

    def test_resolucao_desligada_replaneja(self):
        p = self.projeto(itens=[item("1", "rodando", 40)])
        with mock.patch.object(projetos, "RESOLVER_CONFLITO", False):
            criados, _ = self.tick(p, {"status": "delivered", "delivery": {"merged": False, "conflito": True, "branch": "vvbuilder/job-40", "pr_number": 6}})
        self.assertEqual(criados[0][0], "execucao")

    def test_dependencia_que_falhou_para_o_projeto(self):
        p = self.projeto(itens=[item("1", "falhou"), item("2", depende_de=["1"])])
        criados, updates = self.tick(p)
        self.assertEqual(criados, [])
        self.assertIn("nenhum item pode começar", updates[-1][1][0])

    def test_espera_os_rodando_para_concluir(self):
        _, updates = self.tick(self.projeto(itens=[item("1", "feito"), item("2", "rodando", 41)]), {"status": "running"})
        self.assertFalse(any("concluido" in u[0] for u in updates))


class Teto(unittest.TestCase):
    def check(self, ticket, gasto):
        with mock.patch.object(budget, "effective", return_value={"paused": None, "job_usd": None, "month_usd": None, "max_turns": 80, "client": None}), \
             mock.patch.object(budget, "job_spent", return_value=0), \
             mock.patch.object(budget, "_stop"), \
             mock.patch.object(budget.db, "one", side_effect=lambda sql, *a: {"ticket": ticket} if "ticket" in sql else {"id": 3, "teto_usd": 10.0}), \
             mock.patch.object(projetos, "gasto", return_value=gasto):
            return budget.check({"id": 1}, "code", "code")

    def test_resta_o_do_projeto(self):
        self.assertEqual(self.check({"kind": "projeto", "projeto": 3}, 4.0)["limits"]["budget_usd"], 6.0)
        self.assertIsNone(self.check({"kind": "github"}, 4.0)["limits"]["budget_usd"])

    def test_no_teto_o_job_para(self):
        with self.assertRaises(budget.Stopped):
            self.check({"kind": "projeto", "projeto": 3}, 10.0)


class Aprovacao(unittest.TestCase):
    def review(self, ticket, state, segurado=False):
        with mock.patch.object(graph, "job_of", return_value={"id": 7, "repo": "r", "require_approval": segurado}), \
             mock.patch.object(graph.db, "one", return_value={"ticket": ticket}), \
             mock.patch.object(graph.db, "event"), mock.patch.object(graph.db, "set_job"), \
             mock.patch.object(graph.esteira, "regras", return_value={"auto_approve_score": 90}), \
             mock.patch.object(graph, "interrupt", return_value={"approved": False, "by": "pessoa"}):
            return graph.review({"job_id": 7, "score": 60, "gates": {"ok": True}, **state})["approval"]

    def test_item_do_projeto_entra_sem_o_score_minimo(self):
        self.assertEqual(self.review({"kind": "projeto", "fase": "execucao", "projeto": 3}, {})["by"], "projeto #3")
        # Sem projeto, score 60 abaixo de 90 espera a pessoa.
        self.assertEqual(self.review({}, {})["by"], "pessoa")

    def test_item_segurado_espera_a_pessoa(self):
        # Achado do DW3 (311): o gerente queria intervir antes do merge automático de um item aprovado pelo Revisor.
        self.assertEqual(self.review({"kind": "projeto", "fase": "execucao", "projeto": 3}, {}, segurado=True)["by"], "pessoa")

    def test_revisao_humana_no_backlog_segura_os_jobs_do_item(self):
        itens = projetos.ler_backlog(json.dumps({"itens": [
            {"id": "1", "titulo": "t", "descricao": "d", "criterio": "c", "revisao_humana": True},
            {"id": "2", "titulo": "t", "descricao": "d", "criterio": "c"}]}), 30)
        self.assertTrue(itens[0]["revisao_humana"])
        self.assertNotIn("revisao_humana", itens[1])
        p = {"id": 3, "repo": "d/r", "agent": "simulado", "model": None, "itens": itens}
        criados = []
        with mock.patch.object(projetos.db, "one", side_effect=lambda sql, *a: criados.append(a) or {"id": 50}), \
             mock.patch.object(projetos.db, "settings", return_value={}), mock.patch.object(projetos.db, "event"), \
             mock.patch.object(projetos, "_start", None):
            projetos._criar_job(p, "execucao", "t", "i", "1")
            projetos._criar_job(p, "execucao", "t", "i", "2")
        self.assertEqual([c[5] for c in criados], [True, False])

    def test_resolucao_de_conflito_entra_como_o_item(self):
        # Achado do teste de ponta a ponta: a resolução esperava uma pessoa, e o item ficava "rodando" sem prazo.
        self.assertEqual(self.review({"kind": "projeto", "fase": "conflito", "projeto": 3}, {})["by"], "projeto #3")

    def test_gates_mexidos_ou_plano_esperam_a_pessoa(self):
        self.assertEqual(self.review({"kind": "projeto", "fase": "execucao", "projeto": 3}, {"gate_files": ["vvbuilder.json"]})["by"], "pessoa")
        self.assertEqual(self.review({"kind": "projeto", "fase": "planejamento", "projeto": 3}, {})["by"], "pessoa")



class HerdaDosGates(unittest.TestCase):
    """DW3, job 353: 2 h de agente pararam nos gates num teste que a main corrigiu depois; a tentativa nova refazia tudo."""

    def test_tentativa_nova_parte_do_checkpoint_e_o_prompt_diz_que_o_codigo_esta_pronto(self):
        it = item("44", tentativas=[{"job_id": 353, "status": "gates_failed"}])
        self.assertEqual(projetos.herdar_de(it), 353)
        with mock.patch.object(projetos, "resumo_da_tentativa", return_value=""):
            texto = projetos.prompt_item({"id": 3, "objetivo": "o", "itens": []}, it, {"job_id": 353, "status": "gates_failed"})
        self.assertIn("parou só nos gates", texto)
        self.assertIn("rode os gates", texto)

    def test_item_do_job(self):
        with mock.patch.object(projetos.db, "one", side_effect=[{"ticket": {"kind": "projeto", "projeto": 3, "item": "44"}},
                                                                {"itens": [item("44", "rodando", 360)]}]):
            self.assertEqual(projetos.item_do_job(353), 360)
        with mock.patch.object(projetos.db, "one", return_value={"ticket": {"kind": "issue"}}):
            self.assertIsNone(projetos.item_do_job(353))

if __name__ == "__main__":
    unittest.main()


class RetomarConcluido(ComTick):
    """DW3, 25/11: o item 73 entrou na principal depois do fim do projeto; o Retomar do concluído relê o backlog."""

    def _retomar(self, p, backlog):
        updates = []
        repo = {"connection_id": 1, "full_name": "d/r", "default_branch": "main"}
        projetos._relido[p["id"]] = 10**12  # relido agora há pouco: o Retomar relê mesmo assim
        with mock.patch.object(projetos, "_job", return_value={"status": "delivered", "delivery": {"merged": True}}), \
             mock.patch.object(projetos, "gasto", return_value=0.0), \
             mock.patch.object(projetos, "backlog_do_repo", return_value=backlog), \
             mock.patch.object(projetos.db, "one", side_effect=lambda sql, *a: p if "FROM projetos" in sql else repo), \
             mock.patch.object(projetos.db, "q", side_effect=lambda sql, *a: updates.append((sql, a)) or []), \
             mock.patch.object(projetos.db, "log"):
            return projetos.retomar(3, projetos.RetomarInput()), updates

    def test_item_novo_na_principal_volta_a_executar(self):
        p = self.projeto(status="concluido", itens=[item("1", "feito", 10), item("2", "feito", 11)])
        r, updates = self._retomar(p, arquivo(("1", None), ("2", None), ("3", ["2"])))
        self.assertEqual(r, {"ok": True})
        self.assertEqual([(i["id"], i["status"]) for i in p["itens"]], [("1", "feito"), ("2", "feito"), ("3", "pendente")])
        self.assertTrue(any("finished_at = NULL" in sql for sql, _ in updates))
        self.assertIn("status = 'executando'", updates[-1][0])

    def test_sem_item_novo_fica_concluido(self):
        p = self.projeto(status="concluido", itens=[item("1", "feito", 10), item("2", "feito", 11)])
        with self.assertRaises(HTTPException) as ctx:
            self._retomar(p, arquivo(("1", None), ("2", None)))
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIn("item novo", ctx.exception.detail)


class ItemRodandoComJobMorto(ComTick):
    """O item que fica "rodando" com o job já morto não para o projeto de novo depois da retomada."""

    def test_tick_olha_todos_os_rodando_antes_de_parar(self):
        falha = [{"job_id": 30, "status": "failed"}]
        p = self.projeto(paralelo=2, itens=[item("15", "rodando", 40, falha), item("6", "rodando", 41, falha)])
        _, updates = self.tick(p, {"status": "failed"})
        self.assertEqual([i["status"] for i in p["itens"]], ["falhou", "falhou"])
        parada = [a for sql, a in updates if "status = 'parado'" in sql]
        self.assertEqual(len(parada), 1)
        self.assertIn("item 15", parada[0][0])
        self.assertIn("item 6", parada[0][0])

    def test_retomar_conta_o_fim_do_item_rodando_com_job_morto(self):
        falha = [{"job_id": 30, "status": "failed"}]
        p = self.projeto(status="parado", itens=[item("15", "falhou", None, falha * 2), item("6", "rodando", 41, falha), item("7", "rodando", 42)])
        jobs = {9: {"status": "delivered", "delivery": {"merged": True}}, 41: {"status": "failed"}, 42: {"status": "running"}}
        updates = []
        with mock.patch.object(projetos, "_job", side_effect=lambda j: jobs.get(j, {})), \
             mock.patch.object(projetos, "gasto", return_value=0.0), \
             mock.patch.object(projetos.db, "one", return_value=p), \
             mock.patch.object(projetos.db, "q", side_effect=lambda sql, *a: updates.append((sql, a)) or []), \
             mock.patch.object(projetos.db, "log"):
            self.assertEqual(projetos.retomar(3, projetos.RetomarInput()), {"ok": True})
        itens = {i["id"]: i for i in p["itens"]}
        self.assertEqual((itens["15"]["status"], itens["15"]["tentativas"]), ("pendente", []))
        # O 6 tinha uma falha e o job dele também morreu: falhou de vez e volta zerado, como o 15.
        self.assertEqual((itens["6"]["status"], itens["6"]["tentativas"], itens["6"]["job_id"]), ("pendente", [], None))
        # O 7 ainda roda: continua com o job dele.
        self.assertEqual((itens["7"]["status"], itens["7"]["job_id"]), ("rodando", 42))
        self.assertIn("status = 'executando'", updates[-1][0])


class FalhaDoWorkerComCodigoAprovado(ComTick):
    """job #301: as evidências falharam no worker depois dos gates aprovados (graph.evidence marca falha_infra)."""

    def test_item_segue_com_o_job_e_o_projeto_para_sem_gastar_tentativa(self):
        p = self.projeto(itens=[item("6", "rodando", 301, [{"job_id": 299, "status": "failed"}])])
        _, updates = self.tick(p, {"status": "failed", "falha_infra": {"passo": "evidence"}})
        i = p["itens"][0]
        self.assertEqual((i["status"], i["job_id"], len(i["tentativas"])), ("rodando", 301, 1))
        parada = [a for sql, a in updates if "status = 'parado'" in sql]
        self.assertEqual(len(parada), 1)
        self.assertIn("job #301", parada[0][0])

    def test_retomar_refaz_o_job_de_onde_parou(self):
        p = self.projeto(status="parado", itens=[item("6", "rodando", 301, [{"job_id": 299, "status": "failed"}])])
        jobs = {9: {"status": "delivered", "delivery": {"merged": True}}, 301: {"status": "failed", "falha_infra": {"passo": "evidence"}}}
        updates, iniciados = [], []
        with mock.patch.object(projetos, "_job", side_effect=lambda j: jobs.get(j, {})), \
             mock.patch.object(projetos, "gasto", return_value=0.0), \
             mock.patch.object(projetos.db, "one", return_value=p), \
             mock.patch.object(projetos.db, "q", side_effect=lambda sql, *a: updates.append((sql, a)) or []), \
             mock.patch.object(projetos.db, "event"), mock.patch.object(projetos.db, "log"), \
             mock.patch.object(projetos, "_start", iniciados.append):
            self.assertEqual(projetos.retomar(3, projetos.RetomarInput()), {"ok": True})
        i = p["itens"][0]
        self.assertEqual((i["status"], i["job_id"], len(i["tentativas"])), ("rodando", 301, 1))
        self.assertEqual(iniciados, [301])
        self.assertTrue(any("DELETE FROM tasks" in sql and a == (301,) for sql, a in updates))
        self.assertTrue(any("- 'falha_infra'" in sql for sql, _ in updates))


class AdotarJobRetomado(unittest.TestCase):
    """O Retomar de um job de tentativa anterior do item: o projeto passa a seguir esse job (pedido do DW3)."""

    def adotar(self, itens, ticket=None, status="executando"):
        p = {"id": 3, "status": status, "itens": itens}
        t = ticket or {"kind": "projeto", "projeto": 3, "item": "6"}
        updates = []
        with mock.patch.object(projetos.db, "one", side_effect=lambda sql, *a: {"ticket": t} if "FROM jobs" in sql else p), \
             mock.patch.object(projetos.db, "q", side_effect=lambda sql, *a: updates.append((sql, a)) or []), \
             mock.patch.object(projetos.db, "log"):
            return projetos.adotar(301), p, updates

    def test_item_segue_o_job_retomado_e_o_atual_fica_como_substituido(self):
        tent = [{"job_id": 301, "status": "failed"}, {"job_id": 302, "status": "nada_a_fazer"}]
        texto, p, updates = self.adotar([item("6", "rodando", 304, tent)])
        i = p["itens"][0]
        self.assertIn("job #301", texto)
        self.assertEqual((i["status"], i["job_id"]), ("rodando", 301))
        self.assertEqual([t["job_id"] for t in i["tentativas"]], [302, 304])
        self.assertEqual(i["tentativas"][-1]["status"], "substituido")
        self.assertTrue(any("status = 'running'" in sql for sql, _ in updates))
        self.assertTrue(any("UPDATE projetos SET itens" in sql for sql, _ in updates))

    def test_item_que_falhou_volta_a_rodar_com_o_job(self):
        _, p, _ = self.adotar([item("6", "falhou", None, [{"job_id": 301, "status": "failed"}] * 2)])
        self.assertEqual((p["itens"][0]["status"], p["itens"][0]["job_id"], p["itens"][0]["tentativas"]), ("rodando", 301, []))

    def test_retomado_roda_no_modelo_de_agora_do_projeto(self):
        # Vídeo, 11/11: o 648 (gates_failed) retomado depois da troca do modelo do projeto seguia no modelo antigo.
        p = {"id": 3, "status": "executando", "model": "nvidia/minimax", "itens": [item("6", "falhou", None, [])]}
        t = {"kind": "projeto", "projeto": 3, "item": "6", "model": "nvidia/nemotron"}
        updates = []
        with mock.patch.object(projetos.db, "one", side_effect=lambda sql, *a: {"ticket": t} if "FROM jobs" in sql else p), \
             mock.patch.object(projetos, "modelo_do_item", return_value=None), \
             mock.patch.object(projetos.db, "q", side_effect=lambda sql, *a: updates.append((sql, a)) or []), \
             mock.patch.object(projetos.db, "log"), mock.patch.object(projetos.db, "event") as ev:
            projetos.adotar(301)
        self.assertIn(("nvidia/minimax", 301), [a for sql, a in updates if "'{model}'" in sql])
        self.assertIn("nvidia/minimax", ev.call_args.args[2])

    def test_nao_mexe_em_item_feito_job_comum_ou_projeto_encerrado(self):
        self.assertIsNone(self.adotar([item("6", "feito")])[0])
        self.assertIsNone(self.adotar([item("6", "pendente")], ticket={"kind": "issue"})[0])
        self.assertIsNone(self.adotar([item("6", "pendente")], status="cancelado")[0])
        self.assertIsNone(self.adotar([item("6", "rodando", 301)])[0])

    def test_substituido_nao_conta_como_falha(self):
        tent = [{"job_id": 304, "status": "substituido", "por": 301}, {"job_id": 303, "status": "substituido", "por": 302}]
        r = item("6", "rodando", 301, tent)
        p = {"id": 3, "itens": [r]}
        with mock.patch.object(projetos, "_job", return_value={"status": "failed"}), \
             mock.patch.object(projetos.db, "q"), mock.patch.object(projetos.db, "log"):
            projetos._fim_do_item(p, r)
        self.assertEqual(r["status"], "pendente")


class ResumoDaAnterior(unittest.TestCase):
    def test_prompt_cita_o_resumo_e_os_eventos_finais(self):
        eventos = [{"step": "code", "kind": "error", "text": "code: falhou: o sandbox saiu com 137"},
                   {"step": "code", "kind": "info", "text": "code: continuou 1 vez(es)"}]
        with mock.patch.object(projetos.db, "one", return_value={"result": {"code": {"summary": "achei o HP em 0x800A1234"}}}), \
             mock.patch.object(projetos.db, "q", return_value=eventos):
            texto = projetos.prompt_item({"id": 3, "objetivo": "o", "itens": []}, item("6"), {"job_id": 299, "status": "failed"})
        self.assertIn("job #299", texto)
        self.assertIn("0x800A1234", texto)
        # Do mais antigo para o mais novo: o erro final por último.
        self.assertLess(texto.index("continuou"), texto.index("saiu com 137"))

    def test_sem_job_ou_erro_no_banco_fica_sem_resumo(self):
        self.assertEqual(projetos.resumo_da_tentativa(None), "")
        with mock.patch.object(projetos.db, "one", side_effect=RuntimeError("x")), mock.patch.object(projetos.db, "log"):
            self.assertEqual(projetos.resumo_da_tentativa(1), "")


class SemGastarTentativa(ComTick):
    def test_cancelado_volta_para_a_fila_sem_contar(self):
        p = self.projeto(itens=[item("1", "rodando", 40, [{"job_id": 30, "status": "failed"}], depende_de=[])])
        criados, updates = self.tick(p, {"status": "cancelled"}, backlog=arquivo(("1", [])))
        self.assertFalse(any("parado" in u[0] for u in updates))
        # Voltou para a fila e já começou de novo (o job 50 do dublê), com a tentativa marcada como cancelada.
        self.assertEqual(p["itens"][0]["tentativas"][-1]["status"], "cancelado")
        self.assertEqual((p["itens"][0]["status"], criados[0][1]), ("rodando", "1"))

    def test_nothing_to_do_relê_o_backlog_e_espera_outro_item_entrar(self):
        p = self.projeto(paralelo=2, itens=[item("6", "rodando", 41, depende_de=[]), item("15", "rodando", 303, depende_de=[])])
        jobs = {41: {"status": "running"}, 303: {"status": "nothing_to_do"}}
        criados = []
        with mock.patch.object(projetos, "_job", side_effect=lambda j: jobs.get(j, {})), \
             mock.patch.object(projetos, "gasto", return_value=0.0), \
             mock.patch.object(projetos, "backlog_do_repo", return_value=arquivo(("6", []), ("15", ["6"]))), \
             mock.patch.object(projetos.db, "one", return_value={"connection_id": 1, "full_name": "d/r", "default_branch": "main"}), \
             mock.patch.object(projetos.db, "q", return_value=[]), mock.patch.object(projetos.db, "log"), \
             mock.patch.object(projetos, "_criar_job", side_effect=lambda *a, **k: criados.append(a[4] if len(a) > 4 else None) or 50):
            projetos._tick_execucao(p)
            itens = {i["id"]: i for i in p["itens"]}
            self.assertEqual(itens["15"]["status"], "pendente")
            self.assertEqual(itens["15"]["depende_de"], ["6"])  # o depende_de novo do backlog
            self.assertEqual(itens["15"]["tentativas"][-1]["status"], "nada_a_fazer")
            self.assertEqual(criados, [])
            # O 6 entra: o 15 fica pronto (dependência feita e outro item entrou) e começa.
            jobs[41] = {"status": "delivered", "delivery": {"merged": True}}
            projetos._tick_execucao(p)
        self.assertEqual(criados, ["15"])

    def test_nothing_to_do_sem_dependencia_nova_nao_roda_em_circulo(self):
        it = item("1", tentativas=[{"job_id": 5, "status": "nada_a_fazer", "feitos": 0}], depende_de=[])
        self.assertTrue(projetos.espera_entrega(it, [it]))
        self.assertEqual(projetos.prontos([it]), [])
        _, updates = self.tick(self.projeto(itens=[it]), backlog=arquivo(("1", [])))
        self.assertIn("Planner não ver o que fazer", [u for u in updates if "parado" in u[0]][0][1][0])

    def test_nada_a_fazer_e_cancelado_nao_contam_como_falha(self):
        t = [{"job_id": 1, "status": "failed"}, {"job_id": 2, "status": "cancelado"}, {"job_id": 3, "status": "nada_a_fazer", "feitos": 0}]
        p = self.projeto(itens=[item("1", "rodando", 40, list(t), depende_de=[])])
        _, updates = self.tick(p, {"status": "gates_failed"}, backlog=arquivo(("1", [])))
        # Duas falhas de verdade (a 1 e esta): agora sim para.
        self.assertEqual(p["itens"][0]["status"], "falhou")
        p2 = self.projeto(itens=[item("1", "rodando", 40, t[1:], depende_de=[])])
        _, updates = self.tick(p2, {"status": "gates_failed"}, backlog=arquivo(("1", [])))
        self.assertNotEqual(p2["itens"][0]["status"], "falhou")


class NotasDoItem(unittest.TestCase):
    def test_as_ultimas_notas_do_item(self):
        with mock.patch.object(graph.db, "one", return_value={"content": "HP em 0x800A1234", "em": 1730000000.5}) as one:
            self.assertEqual(graph.notas_do_item(3, "6"), ("HP em 0x800A1234", 1730000000.5))
        self.assertEqual(one.call_args.args[1:], ("3", "6"))
        with mock.patch.object(graph.db, "one", return_value=None):
            self.assertIsNone(graph.notas_do_item(3, "6"))
        with mock.patch.object(graph.db, "one", side_effect=RuntimeError("x")), mock.patch.object(graph.db, "log"):
            self.assertIsNone(graph.notas_do_item(3, "6"))

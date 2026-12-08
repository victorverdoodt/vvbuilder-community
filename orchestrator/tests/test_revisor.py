"""O Revisor por repositório (revisor na etapa desenvolver do esteira.yaml) e o do projeto (graph.reviewer_for). Sem
banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import json
import unittest
from unittest import mock

from app import esteira, graph, projetos

AGENTES = esteira.validar_agentes({"revisor-ds": {"cli": "opencode", "modelo": "deepseek/deepseek-flash"}})


class EsteiraYaml(unittest.TestCase):
    def test_revisor_vira_reviewer_agent_e_model(self):
        d = esteira._desenvolver({"revisor": "revisor-ds"}, "x", AGENTES)
        self.assertEqual(d["revisor"]["modelo"], "deepseek/deepseek-flash")
        spec = {"etapas": [("desenvolver", d)], "vvpost": {"projeto": None, "workspace": None, "ambiente": None}, "branch": None, "sinais": None}
        est = esteira.campos(spec)["esteira"]
        self.assertEqual((est["regras"]["reviewer_agent"], est["regras"]["reviewer_model"]), ("opencode", "deepseek/deepseek-flash"))
        self.assertEqual(est["agentes"]["revisor"]["nome"], "revisor-ds")

    def test_off_auto_e_cli_direto(self):
        self.assertEqual(esteira._desenvolver({"revisor": "off"}, "x", {})["revisor"], "off")
        self.assertEqual(esteira._desenvolver({"revisor": "codex"}, "x", {})["revisor"], {"nome": "codex", "cli": "codex"})
        with self.assertRaises(esteira.Invalido):
            esteira._desenvolver({"revisor": "ninguem"}, "x", {})


class Projeto(unittest.TestCase):
    def test_projeto_sem_modelo_revisor_usa_os_candidatos_do_revisor(self):
        job = {"id": 7, "repo": "dw3", "agent": "opencode"}
        sonnet = {"agent": "claude-code", "model": "claude-sonnet-5-5", "same": False, "roteado": True}
        with mock.patch.object(graph.esteira, "regras", return_value={"reviewer_agent": "auto"}), \
             mock.patch.object(graph.db, "one", return_value={"ticket": {"kind": "projeto", "model": "deepseek/deepseek-flash"}}), \
             mock.patch.object(graph, "revisor_roteado", return_value=sonnet) as rr:
            self.assertEqual(graph.reviewer_for(job), sonnet)
        # O Coder do projeto fica de fora do sorteio (outra CLI, outro modelo).
        self.assertEqual(rr.call_args[0][1], {"agent": "opencode", "model": "deepseek/deepseek-flash"})

    def test_projeto_revisa_com_o_proprio_agente_e_modelo_sem_candidato_pronto(self):
        job = {"id": 7, "repo": "dw3", "agent": "opencode"}
        with mock.patch.object(graph.esteira, "regras", return_value={"reviewer_agent": "auto"}), \
             mock.patch.object(graph.db, "one", return_value={"ticket": {"kind": "projeto", "model": "deepseek/deepseek-flash"}}), \
             mock.patch.object(graph, "revisor_roteado", return_value=None):
            self.assertEqual(graph.reviewer_for(job), {"agent": "opencode", "model": "deepseek/deepseek-flash", "same": True})
        with mock.patch.object(graph.esteira, "regras", return_value={"reviewer_agent": "off"}):
            self.assertIsNone(graph.reviewer_for(job))


    def test_modelo_revisor_do_item_vale_acima_do_projeto(self):
        job = {"id": 7, "repo": "dw3", "agent": "opencode"}
        itens = [{"id": "26", "modelo_revisor": "deepseek/deepseek-v4-pro"}, {"id": "31"}]

        def one(projeto_modelo):
            def f(sql, *a):
                if "ticket" in sql:
                    return {"ticket": {"kind": "projeto", "projeto": 3, "item": one.item, "model": "deepseek/deepseek-flash"}}
                return {"modelo_revisor": projeto_modelo, "itens": itens}
            return f
        with mock.patch.object(graph.esteira, "regras", return_value={"reviewer_agent": "auto"}), \
             mock.patch.object(graph, "revisor_roteado", return_value=None):
            for item, projeto_modelo, esperado in (("26", None, "deepseek/deepseek-v4-pro"), ("31", None, "deepseek/deepseek-flash"),
                                                   ("31", "outro/modelo", "outro/modelo"), ("26", "outro/modelo", "deepseek/deepseek-v4-pro")):
                one.item = item
                with mock.patch.object(graph.db, "one", side_effect=one(projeto_modelo)):
                    self.assertEqual(graph.reviewer_for(job)["model"], esperado, (item, projeto_modelo))

    def test_backlog_leva_o_modelo_revisor(self):
        item = {"titulo": "t", "descricao": "d", "criterio": "c"}
        itens = projetos.ler_backlog(json.dumps({"itens": [{**item, "id": "1", "modelo_revisor": "deepseek/deepseek-v4-pro"},
                                                           {**item, "id": "2", "modelo_revisor": ""}]}), 30)
        self.assertEqual(itens[0]["modelo_revisor"], "deepseek/deepseek-v4-pro")
        self.assertNotIn("modelo_revisor", itens[1])
        with self.assertRaisesRegex(projetos.BacklogInvalido, "modelo_revisor"):
            projetos.ler_backlog(json.dumps({"itens": [{**item, "id": "1", "modelo_revisor": "um modelo; rm"}]}), 30)

    def test_backlog_leva_o_modelo_do_item_e_ele_vale_no_plan_code_e_fix(self):
        # DW3, 04/11: o item 62 com o código no deepseek-v4-pro, o resto do projeto no flash.
        item = {"titulo": "t", "descricao": "d", "criterio": "c"}
        itens = projetos.ler_backlog(json.dumps({"itens": [{**item, "id": "62", "modelo": "deepseek/deepseek-v4-pro"},
                                                           {**item, "id": "63", "modelo": ""}]}), 30)
        self.assertEqual(itens[0]["modelo"], "deepseek/deepseek-v4-pro")
        self.assertNotIn("modelo", itens[1])
        with self.assertRaisesRegex(projetos.BacklogInvalido, "modelo é o nome"):
            projetos.ler_backlog(json.dumps({"itens": [{**item, "id": "1", "modelo": "um modelo; rm"}]}), 30)
        ticket = {"kind": "projeto", "projeto": 3, "item": "62", "model": "deepseek/deepseek-flash"}
        with mock.patch.object(projetos.db, "one", return_value={"itens": [{"id": "62", "modelo": "deepseek/deepseek-v4-pro"}]}), \
                mock.patch.object(graph.esteira, "aplicar_perfil", side_effect=lambda job, step, extra: ({}, extra)), \
                mock.patch.object(graph.mecanismos, "do_job", return_value={}):
            for step, esperado in (("plan", "deepseek/deepseek-v4-pro"), ("code", "deepseek/deepseek-v4-pro"),
                                   ("fix", "deepseek/deepseek-v4-pro"), ("critique", "deepseek/deepseek-flash")):
                model, _ = graph.extra_do_passo({"id": 7, "repo": "dw3"}, ticket, step, step, {}, nova=False)
                self.assertEqual(model, {"model": esperado}, step)


class Passadas(unittest.TestCase):
    def passadas(self, ticket, projeto=None, regras=None):
        def one(sql, *a):
            return {"ticket": ticket} if "ticket" in sql else {"revisor_passadas": projeto}
        with mock.patch.object(graph.db, "one", side_effect=one), \
             mock.patch.object(graph.esteira, "regras", return_value=regras or {}):
            return graph.revisor_passadas({"id": 7, "repo": "r"})

    def test_padrao_de_hoje_fora_de_projeto(self):
        self.assertEqual(self.passadas({}), graph.REVISOR_PASSADAS)
        self.assertEqual(self.passadas({}, regras={"reviewer_passes": 1}), 1)

    def test_projeto_auto_e_o_que_ele_escolher(self):
        self.assertEqual(self.passadas({"kind": "projeto", "projeto": 3}), "auto")
        self.assertEqual(self.passadas({"kind": "projeto", "projeto": 3}, regras={"reviewer_passes": 2}), 2)
        self.assertEqual(self.passadas({"kind": "projeto", "projeto": 3}, projeto="1", regras={"reviewer_passes": 2}), 1)

    def test_esteira_yaml(self):
        self.assertEqual(esteira._desenvolver({"revisor_passadas": "auto"}, "x", {})["revisor_passadas"], "auto")
        for ruim in (3, True, "duas"):
            with self.assertRaises(esteira.Invalido):
                esteira._desenvolver({"revisor_passadas": ruim}, "x", {})


if __name__ == "__main__":
    unittest.main()


class Painel(unittest.TestCase):
    def test_painel_grava_o_modelo_do_revisor(self):
        from app import api_cliente
        gravados = {}
        with mock.patch.object(api_cliente.db, "q", side_effect=lambda sql, *a: gravados.update({a[0]: json.loads(a[1])}) if a else []), \
             mock.patch.object(api_cliente.db, "j", side_effect=json.dumps), \
             mock.patch.object(api_cliente.db, "log"), mock.patch.object(api_cliente.db, "settings", return_value={}):
            api_cliente.put_settings(api_cliente.SettingsInput(reviewer_agent="opencode", reviewer_model="nvidia/nvidia/nemotron-3-ultra-550b-a55b"))
        self.assertEqual(gravados, {"reviewer_agent": "opencode", "reviewer_model": "nvidia/nvidia/nemotron-3-ultra-550b-a55b"})
        job = {"id": 7, "repo": "bench-x", "agent": "opencode"}
        with mock.patch.object(graph.esteira, "regras", return_value=gravados), \
             mock.patch.object(graph.db, "one", return_value={"ticket": {"kind": "benchmark"}}):
            self.assertEqual(graph.reviewer_for(job), {"agent": "opencode", "model": "nvidia/nvidia/nemotron-3-ultra-550b-a55b", "same": True})


class RevisorDaRodada(unittest.TestCase):
    def test_revisor_da_rodada_vale_por_cima_das_regras(self):
        # 07/11: o Revisor cruzado do benchmark exigia trocar a regra global do painel e lembrar de voltar.
        job = {"id": 7, "repo": "bench-x", "agent": "opencode"}
        ticket = {"kind": "benchmark", "model": "nvidia/minimaxai/minimax-m3.1-flash",
                  "revisor": {"agent": "opencode", "model": "nvidia/nvidia/nemotron-3-ultra-550b-a55b"}}
        with mock.patch.object(graph.esteira, "regras", return_value={"reviewer_agent": "auto"}), \
             mock.patch.object(graph.db, "one", return_value={"ticket": ticket}):
            self.assertEqual(graph.reviewer_for(job), {"agent": "opencode", "model": "nvidia/nvidia/nemotron-3-ultra-550b-a55b", "same": False})
        with mock.patch.object(graph.esteira, "regras", return_value={"reviewer_agent": "auto"}), \
             mock.patch.object(graph.db, "one", return_value={"ticket": {**ticket, "revisor": {"agent": "off"}}}):
            self.assertIsNone(graph.reviewer_for(job))

    def test_a_rodada_grava_o_revisor_na_config_e_no_ticket(self):
        from app import benchmark
        body = benchmark.RodadaInput(agentes=[{"agent": "opencode", "model": "m"}], revisor={"agent": "opencode", "model": "r"})
        inserts = []

        def one(sql, *a):
            if "INSERT INTO bench_runs" in sql:
                inserts.append(json.loads(a[2]))
                return {"id": 1}
            return None
        with mock.patch.object(benchmark, "_load", return_value={"casos": {"c": {}}, "versao": "v"}), \
             mock.patch.object(benchmark, "ensure_repos"), mock.patch.object(benchmark, "prompts_version", return_value="p"), \
             mock.patch.object(benchmark.db, "settings", return_value={"reviewer_agent": "auto", "max_fixes": 2}), \
             mock.patch.object(benchmark.db, "one", side_effect=one), mock.patch.object(benchmark.db, "j", side_effect=json.dumps), \
             mock.patch.object(benchmark.db, "log"), mock.patch.object(benchmark.db, "pool"):
            benchmark.create(body)
        cfg = inserts[0]
        self.assertEqual((cfg["reviewer_agent"], cfg["reviewer_model"], cfg["revisor_da_rodada"]), ("opencode", "r", True))

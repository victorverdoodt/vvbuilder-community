"""Falhas da esteira no teste de aceite da central (14/12): o ambiente do Gate 3, a falha que é do ambiente dos cenários,
a saída 143 e o custo da frente cancelada."""

import json
import os
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import agents, ambiente_gate, falha_infra, observe, sandbox, steps, util


def workspace(ambientes=("local",), conector_url="{{RESERVAS_URL}}/v1", obk=False):
    ws = tempfile.mkdtemp()
    os.makedirs(os.path.join(ws, "environments"))
    for a in ambientes:
        with open(os.path.join(ws, "environments", f"{a}.env.json"), "w") as f:
            json.dump({"id": a, "name": a, "variables": {"RESERVAS_URL": {"type": "string", "value": "http://127.0.0.1:4010"}}}, f)
    if obk:
        os.makedirs(os.path.join(ws, "connectors"))
        with open(os.path.join(ws, "connectors", "reservas.connector.obk"), "w") as f:
            f.write(f"openbackend 1 reservas\n\nconnector reservas\n  baseUrl {conector_url}\n  description \"{{{{NAO_URL}}}}\"\n")
    else:
        os.makedirs(os.path.join(ws, "connectors"))
        with open(os.path.join(ws, "connectors", "reservas.connector.vvpost.json"), "w") as f:
            json.dump({"id": "reservas", "baseUrl": conector_url, "headers": {"X": "{{NAO_URL}}"}}, f)
    return ws


class AmbienteDoGate3(unittest.TestCase):
    def test_var_vai_para_a_variavel_que_o_conector_usa(self):
        for obk in (False, True):
            ws = workspace(obk=obk)
            self.assertEqual(ambiente_gate.variaveis_de_url(ws), ["BASE_URL", "RESERVAS_URL"])
            args = ambiente_gate.argumentos(ws, 5123)
            self.assertIn("RESERVAS_URL=http://127.0.0.1:5123", args)
            self.assertIn("BASE_URL=http://127.0.0.1:5123", args)
            self.assertNotIn("NAO_URL=http://127.0.0.1:5123", args)

    def test_regressao_token_na_linha_do_conector_obk_nao_vira_url(self):
        # O passo spec converte o workspace para .obk com o conector numa linha só: o API_TOKEN da mesma linha recebia o
        # endereço da aplicação e os cenários com token davam 401 (smoke do braço dos ganchos, 14/12).
        ws = tempfile.mkdtemp()
        os.makedirs(os.path.join(ws, "connectors"))
        with open(os.path.join(ws, "connectors", "loja.obk"), "w") as f:
            f.write('connector loja config={"baseUrl":"{{LOJA_URL}}/v1","auth":{"type":"bearer","token":"{{API_TOKEN}}"}}\n'
                    'base_url = {{OUTRA_URL}}\n')
        self.assertEqual(ambiente_gate.variaveis_de_url(ws), ["BASE_URL", "LOJA_URL", "OUTRA_URL"])
        self.assertNotIn("API_TOKEN=http://127.0.0.1:5123", ambiente_gate.argumentos(ws, 5123))

    def test_ambiente_que_falta_roda_no_local_sem_gravar_nada(self):
        ws = workspace(("staging", "local"))
        logs = []
        self.assertEqual(ambiente_gate.escolher(ws, "vvbuilder", logs.append), "local")
        self.assertIn("`vvbuilder` não existe", logs[0])
        self.assertEqual(sorted(os.listdir(os.path.join(ws, "environments"))), ["local.env.json", "staging.env.json"])
        self.assertEqual(ambiente_gate.escolher(workspace(("vvbuilder", "local")), "vvbuilder"), "vvbuilder")
        self.assertEqual(ambiente_gate.escolher(workspace(()), "vvbuilder"), "vvbuilder")  # nenhum: o CLI diz
        self.assertEqual(ambiente_gate.escolher(workspace(("env.dev",)), "vvbuilder"), "env.dev")

    def test_vvpost_run_recebe_o_ambiente_e_as_vars(self):
        d = tempfile.mkdtemp()
        repo = os.path.join(d, "repo")
        os.makedirs(repo)
        os.rename(workspace(), os.path.join(repo, "vvpost"))
        with mock.patch.object(steps, "run", return_value=(0, "ok")) as run:
            passo = steps.contract_local(repo, "vvpost", "local", 7001, {}, lambda _: None)
        cmd = run.call_args_list[-1].args[0]
        self.assertEqual(cmd[2], "run")
        self.assertIn("RESERVAS_URL=http://127.0.0.1:7001", cmd)
        self.assertTrue(passo["ok"])


class FalhaDoAmbienteDosCenarios(unittest.TestCase):
    TASK = {"job": {"id": 9, "agent": "auto"}, "iteration": 0}

    def _infra(self, saida, porta=7001, gate="contract_run"):
        gates = {gate: {"ok": False, "exitCode": 1, "output": saida, "porta": porta}}
        with mock.patch.object(steps, "audit"), mock.patch.object(steps, "workdir", side_effect=OSError):
            try:
                steps.finish_gates(self.TASK, gates)
            except steps.InfraFailed as e:
                return str(e)
        return None

    def test_ambiente_inexistente_url_invalida_e_porta_fixa_param_o_fixer(self):
        for saida in ('vvpost: environment "vvbuilder" doesn\'t exist', 'vvpost: ambiente "vvbuilder" não existe',
                      "✗ reservas/listar: INVALID_URL URL inválida: {{RESERVAS_URL}}/v1/reservas",
                      "✗ reservas/listar: connect ECONNREFUSED 127.0.0.1:4010"):
            texto = self._infra("1 cenário\n" + saida + "\n1 falhou")
            self.assertIsNotNone(texto, saida)
            self.assertTrue(texto.startswith("infraestrutura: "))

    def test_recusa_na_porta_da_aplicacao_e_do_codigo(self):
        self.assertIsNone(self._infra("✗ reservas/listar: connect ECONNREFUSED 127.0.0.1:7001"))
        self.assertIsNone(self._infra("✗ reservas/listar: connect ECONNREFUSED"))  # sem porta: não se sabe
        self.assertIsNone(self._infra("expected 200, got 404"))
        # Fora do contrato (um teste do repositório), a mesma linha é do código.
        self.assertIsNone(self._infra('ambiente "x" não existe', gate="tests"))

    def test_a_funcao_direto(self):
        self.assertTrue(falha_infra.ambiente_dos_cenarios("ECONNREFUSED localhost:4010", 5000))
        self.assertFalse(falha_infra.ambiente_dos_cenarios("ECONNREFUSED localhost:5000", 5000))


def _stream(session="s1", cost=0.3):
    return mock.Mock(session=session, tool_calls=4, turns=4, cost=cost)


class Saida143(unittest.TestCase):
    def test_repete_uma_vez_da_mesma_sessao(self):
        r = iter([(143, "", "Terminated", _stream()), (0, "feito", "", _stream())])
        info = {}
        with mock.patch.object(agents, "_attempt", side_effect=lambda *a, **kw: next(r)) as m:
            out = agents.run_agent("opencode", "faça X", "/r", None, lambda _: None, timeout=600, info=info,
                                   limits={"max_turns": 80, "budget_usd": 2.0})
        self.assertEqual(out, (0, "feito"))
        segunda = m.call_args_list[1].args
        self.assertEqual(segunda[1], agents.RETOMADA_143)
        self.assertEqual(segunda[8], "s1")
        self.assertEqual(segunda[7]["budget_usd"], 1.7)
        self.assertTrue(info["repetiu_143"])

    def test_segunda_143_falha_o_passo(self):
        r = iter([(143, "", "", _stream()), (143, "", "", _stream())])
        with mock.patch.object(agents, "_attempt", side_effect=lambda *a, **kw: next(r)) as m:
            out = agents.run_agent("opencode", "faça X", "/r", None, lambda _: None, timeout=600)
        self.assertEqual(out[0], 143)
        self.assertEqual(m.call_count, 2)


class CustoDaFrenteCancelada(unittest.TestCase):
    def test_sem_result_o_uso_das_mensagens_fica_no_registro(self):
        s = observe.ClaudeStream()
        msg = lambda mid, inp, out: json.dumps({"type": "assistant", "message": {
            "id": mid, "model": "claude-opus-5-5", "usage": {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": 10},
            "content": [{"type": "text", "text": "oi"}]}})
        for linha in (msg("m1", 100, 20), msg("m1", 100, 20), msg("m2", 50, 5)):  # m1 repetida: um bloco por linha
            s.feed(linha)
        r = s.summary()
        self.assertEqual(r["usage"], {"input": 150, "output": 25, "cache_read": 20, "cache_creation": 0})
        self.assertEqual(r["models"]["claude-opus-5-5"]["input"], 150)
        self.assertIsNone(r["cost_usd"])  # o orquestrador estima pela tabela (observability.estimate)

    def test_com_result_vale_o_do_result(self):
        s = observe.ClaudeStream()
        s.feed(json.dumps({"type": "assistant", "message": {"id": "m1", "model": "x", "usage": {"input_tokens": 1}, "content": []}}))
        s.feed(json.dumps({"type": "result", "total_cost_usd": 0.5, "usage": {"input_tokens": 9}}))
        self.assertEqual(s.summary()["usage"]["input"], 9)
        self.assertEqual(s.summary()["cost_usd"], 0.5)

    def test_aviso_de_cancelamento_por_arquivo(self):
        d = tempfile.mkdtemp()
        caminho = os.path.join(d, "job-3", "CANCELAR")
        util.watch_cancel_arquivo(caminho)
        try:
            self.assertFalse(util.cancelled())
            sandbox.avisar_cancelamento(caminho)
            self.assertTrue(util.cancelled())
            sandbox._apagar(caminho)
            self.assertFalse(util.cancelled())
        finally:
            util.watch_cancel_arquivo(None)


if __name__ == "__main__":
    unittest.main()

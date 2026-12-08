"""O tools/list grande vai enxuto ao agente pela ponte (enxuto_mcp.py).

    cd worker && python3 -m unittest tests.test_enxuto_mcp
"""

import json
import subprocess
import sys
import tempfile
import time
import unittest

from vvbuilder_worker import enxuto_mcp as en
from vvbuilder_worker import ponte_mcp


def ferramenta(i: int) -> dict:
    longa = "Analisa o binário e devolve as funções. " + "Detalhe de uso que o modelo só precisa ao chamar. " * 40
    return {"name": f"f{i}", "description": longa,
            "inputSchema": {"type": "object", "required": ["alvo"],
                            "properties": {"alvo": {"type": "string", "description": "x" * 300, "examples": ["0x8001"]},
                                           "modo": {"enum": ["a", "b"], "description": "y" * 200},
                                           "lista": {"type": "array", "items": {"type": "string", "description": "z"}},
                                           "opcao": {"anyOf": [{"type": "string"}, {"type": "null"}]}}},
            "outputSchema": {"type": "object", "properties": {"r": {"type": "string", "description": "w" * 500}}}}


LISTA = {"jsonrpc": "2.0", "id": 2, "result": {"tools": [ferramenta(i) for i in range(30)]}}

# Um servidor MCP de mentira: responde o tools/list com LISTA e o tools/call com o nome chamado.
SERVIDOR = f"""import json, sys
LISTA = {json.dumps(LISTA)!r}
for l in sys.stdin:
    m = json.loads(l)
    if m.get("method") == "tools/list":
        sys.stdout.write(LISTA + "\\n")
    elif m.get("method") == "tools/call":
        sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": m["id"], "result": {{"chamou": m["params"]["name"]}}}}) + "\\n")
    sys.stdout.flush()
"""


def linha(msg: dict) -> bytes:
    return (json.dumps(msg) + "\n").encode()


class Unidade(unittest.TestCase):
    def test_a_lista_grande_fica_curta_e_ganha_o_descrever(self):
        e = en.Enxuto()
        self.assertEqual(e.de_agente(linha({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}))[0] is not None, True)
        bruta = linha(LISTA)
        curta = e.de_servidor(bruta)
        self.assertLess(len(curta), len(bruta) / 5)
        tools = json.loads(curta)["result"]["tools"]
        f0 = tools[0]
        self.assertEqual(f0["description"], "Analisa o binário e devolve as funções.")
        self.assertEqual(f0["inputSchema"]["required"], ["alvo"])
        self.assertEqual(f0["inputSchema"]["properties"]["alvo"], {"type": "string"})
        self.assertEqual(f0["inputSchema"]["properties"]["modo"], {"enum": ["a", "b"]})
        self.assertEqual(f0["inputSchema"]["properties"]["lista"], {"type": "array", "items": {"type": "string"}})
        self.assertEqual(f0["inputSchema"]["properties"]["opcao"], {"type": ["string", "null"]})
        self.assertNotIn("outputSchema", f0)
        self.assertEqual(tools[-1]["name"], en.DESCREVER)
        self.assertEqual(e.medida()["antes"], len(bruta))

    def test_o_descrever_responde_o_completo_sem_ir_ao_servidor(self):
        e = en.Enxuto()
        e.de_agente(linha({"id": "a", "method": "tools/list"}))
        e.de_servidor(linha({**LISTA, "id": "a"}))
        adiante, local = e.de_agente(linha({"id": 9, "method": "tools/call", "params": {"name": en.DESCREVER, "arguments": {"nome": "f3"}}}))
        self.assertIsNone(adiante)
        r = json.loads(local)
        self.assertEqual(r["id"], 9)
        self.assertEqual(json.loads(r["result"]["content"][0]["text"]), ferramenta(3))
        _, local = e.de_agente(linha({"id": 10, "method": "tools/call", "params": {"name": en.DESCREVER, "arguments": {"nome": "nao"}}}))
        self.assertTrue(json.loads(local)["result"]["isError"])

    def test_a_lista_pequena_e_o_resto_passam_como_vieram(self):
        e = en.Enxuto()
        e.de_agente(linha({"id": 1, "method": "tools/list"}))
        pequena = linha({"id": 1, "result": {"tools": [{"name": "x", "description": "Curta. Mais."}]}})
        self.assertEqual(e.de_servidor(pequena), pequena)
        self.assertIsNone(e.medida())
        outra = linha({"id": 5, "result": {"tools": []}})
        self.assertEqual(e.de_servidor(outra), outra)
        self.assertEqual(e.de_servidor(b"nao json\n"), b"nao json\n")
        chamada = linha({"id": 3, "method": "tools/call", "params": {"name": "f1"}})
        self.assertEqual(e.de_agente(chamada), (chamada, None))

    def test_a_frase_nao_corta_em_versao_nem_abreviacao(self):
        self.assertEqual(en.frase("Roda no Postgres 16.1 e no v1.2, e.g. aqui. Depois o resto."),
                         "Roda no Postgres 16.1 e no v1.2, e.g. aqui.")
        self.assertEqual(en.frase("Sem ponto final"), "Sem ponto final")

    def test_o_descrever_do_proprio_servidor_fica_com_ele(self):
        e = en.Enxuto()
        e.de_agente(linha({"id": 1, "method": "tools/list"}))
        proprio = {"name": en.DESCREVER, "description": "O do servidor."}
        curta = json.loads(e.de_servidor(linha({**LISTA, "id": 1, "result": {"tools": [*LISTA["result"]["tools"], proprio]}})))
        self.assertEqual([t["name"] for t in curta["result"]["tools"]].count(en.DESCREVER), 1)
        chamada = linha({"id": 2, "method": "tools/call", "params": {"name": en.DESCREVER, "arguments": {"nome": "f1"}}})
        self.assertEqual(e.de_agente(chamada), (chamada, None))

    def test_o_mecanismo_desligado_marca_o_servidor(self):
        from vvbuilder_worker import mcps
        ligado = mcps.do_passo({"step": "code"}, '{"x": {"command": "python3"}}')
        desligado = mcps.do_passo({"step": "code", "mecanismos": {"enxuto_ponte": False}}, '{"x": {"command": "python3"}}')
        self.assertEqual(set(ligado), {"x"})
        self.assertTrue(all("enxuto" not in s for s in ligado.values()))
        self.assertTrue(all(s["enxuto"] is False for s in desligado.values()))
        self.assertTrue(all(s["enxuto"] is False for s in mcps.para("deepseek-v4", desligado).values()))

    def test_sob_demanda_lista_descreve_e_chama_pela_ponte(self):
        e = en.SobDemanda()
        e.de_agente(linha({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}))
        bruta = linha(LISTA)
        curta = e.de_servidor(bruta)
        self.assertEqual([t["name"] for t in json.loads(curta)["result"]["tools"]], [en.FERRAMENTAS, en.DESCREVER, en.CHAMAR])
        self.assertLess(len(curta), 1500)
        _, lista = e.de_agente(linha({"id": 3, "method": "tools/call", "params": {"name": en.FERRAMENTAS, "arguments": {"filtro": "f2"}}}))
        texto = json.loads(lista)["result"]["content"][0]["text"]
        self.assertTrue(texto.startswith("f2: Analisa o binário"))
        self.assertNotIn("f1:", texto)
        adiante, local = e.de_agente(linha({"id": 4, "method": "tools/call", "params": {"name": en.CHAMAR, "arguments": {"nome": "f1", "argumentos": {"alvo": "x"}}}}))
        self.assertIsNone(local)
        self.assertEqual(json.loads(adiante)["params"], {"name": "f1", "arguments": {"alvo": "x"}})
        _, erro = e.de_agente(linha({"id": 5, "method": "tools/call", "params": {"name": en.CHAMAR, "arguments": {"nome": "nao"}}}))
        self.assertTrue(json.loads(erro)["result"]["isError"])
        self.assertEqual({k: e.medida()[k] for k in ("sob_demanda", "listas", "chamadas", "antes")},
                         {"sob_demanda": True, "listas": 1, "chamadas": 1, "antes": len(bruta)})

    def test_o_ocioso_fica_sob_demanda_e_sai_sem_o_mecanismo(self):
        from vvbuilder_worker import mcps
        cfg = '{"x": {"command": "python3", "nota": "Nota do x."}, "y": {"command": "python3"}}'
        sob = mcps.do_passo({"step": "code", "mcp_desligados": ["x"]}, cfg)
        self.assertTrue(sob["x"]["sob_demanda"])
        self.assertIn("x sob demanda", sob["x"]["nota"])
        self.assertTrue(sob["x"]["nota"].endswith("Nota do x."))
        self.assertNotIn("sob_demanda", sob["y"])
        self.assertTrue(mcps.para("deepseek-v4", sob)["x"]["sob_demanda"])
        fora = mcps.do_passo({"step": "code", "mcp_desligados": ["x"], "mecanismos": {"sob_demanda": False}}, cfg)
        self.assertEqual(set(fora), {"y"})

    def test_as_linhas_se_juntam_entre_pedacos(self):
        ls = en.Linhas()
        self.assertEqual(ls.pedaco(b'{"a":'), [])
        self.assertEqual(ls.pedaco(b'1}\n{"b"'), [b'{"a":1}\n'])
        self.assertEqual(ls.fim(), b'{"b"')


class PelaPonte(unittest.TestCase):
    def test_sob_demanda_chama_o_servidor_e_so_a_chamada_real_conta(self):
        with tempfile.TemporaryDirectory() as d:
            ponte_mcp.medidas()
            ponte = ponte_mcp.Ponte({"rea": {"command": sys.executable, "args": ["-c", SERVIDOR], "sob_demanda": True}},
                                    "127.0.0.1", d, lambda _: None)
            try:
                c = ponte.config()["rea"]
                p = subprocess.Popen([c["command"], *c["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
                linhas = []
                for m in ({"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                          {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": en.FERRAMENTAS, "arguments": {}}},
                          {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": en.CHAMAR, "arguments": {"nome": "f3"}}}):
                    p.stdin.write(json.dumps(m) + "\n")
                    p.stdin.flush()
                    linhas.append(json.loads(p.stdout.readline()))
                p.stdin.close()
                p.wait(30)
                p.stdout.close()
                for _ in range(50):
                    if (med := ponte_mcp.medidas(limpar=False)):
                        break
                    time.sleep(0.1)
            finally:
                ponte.fechar()
        self.assertEqual(len(linhas[0]["result"]["tools"]), 3)
        self.assertIn("f29:", linhas[1]["result"]["content"][0]["text"])
        self.assertEqual(linhas[2]["result"], {"chamou": "f3"})
        self.assertEqual(med[0]["chamadas"], 1)
        self.assertTrue(med[0]["enxuto"]["sob_demanda"])

    def test_o_agente_recebe_a_lista_curta_e_descreve_pela_ponte(self):
        with tempfile.TemporaryDirectory() as d:
            ponte_mcp.medidas()
            ponte = ponte_mcp.Ponte({"rea": {"command": sys.executable, "args": ["-c", SERVIDOR]},
                                     "vvpost": {"command": sys.executable, "args": ["-c", SERVIDOR]}}, "127.0.0.1", d, lambda _: None)
            try:
                pedidos = [json.dumps(m) + "\n" for m in (
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": en.DESCREVER, "arguments": {"nome": "f1"}}},
                    {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "f1", "arguments": {"alvo": "x"}}})]
                saidas = {}
                for nome in ("rea", "vvpost"):
                    c = ponte.config()[nome]
                    p = subprocess.Popen([c["command"], *c["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
                    linhas = []
                    for pedido in pedidos:  # como a CLI: cada pedido espera a resposta do anterior
                        p.stdin.write(pedido)
                        p.stdin.flush()
                        linhas.append(p.stdout.readline())
                    p.stdin.close()
                    p.wait(30)
                    p.stdout.close()
                    saidas[nome] = "".join(linhas)
                for _ in range(50):
                    if len(m := ponte_mcp.medidas(limpar=False)) >= 2:
                        break
                    time.sleep(0.1)
            finally:
                ponte.fechar()
        rea = {r["id"]: r for r in map(json.loads, saidas["rea"].splitlines())}
        self.assertEqual(rea[2]["result"]["tools"][-1]["name"], en.DESCREVER)
        self.assertEqual(json.loads(rea[3]["result"]["content"][0]["text"])["name"], "f1")
        self.assertEqual(rea[4]["result"], {"chamou": "f1"})
        self.assertIn(json.dumps(LISTA["result"]), saidas["vvpost"])  # o do VVPost passa inteiro
        medida = {x["mcp"]: x for x in m}
        self.assertEqual(medida["rea"]["chamadas"], 2)
        self.assertLess(medida["rea"]["bytes_saida"], medida["rea"]["enxuto"]["antes"])
        self.assertNotIn("enxuto", medida["vvpost"])


if __name__ == "__main__":
    unittest.main()

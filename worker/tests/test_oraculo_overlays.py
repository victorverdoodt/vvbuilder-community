"""O oráculo nos overlays (o Ghidra de cada slot) e no C gerado da recompilação (rota /recomp, oraculo_recomp.py).

O caso do DW3: os agentes dos itens 62 e 28 procuravam rotinas do CARDGAME e do FIGHTSTG (0x8009E*, 0x800A2*) no Ghidra
do executável principal, que só tem o SLUS, e perdiam rodadas.
"""

import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

import test_oraculo  # noqa: E402
from test_oraculo import executavel  # noqa: E402

from vvbuilder_worker import manifest, oraculo_mcp, oraculo_recomp, oraculo_servico as servico  # noqa: E402

# O analyzeHeadless de mentira: anota a linha de comando e, com "varios", acrescenta a resposta de cada programa da pasta
# do projeto que cobre o endereço (como o VVOraculo.java faz).
HEADLESS = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv
open(os.environ["LOG_HEADLESS"], "a").write(" ".join(a[1:]) + "\n")
i = a.index("-postScript")
modo, alvo, saida = a[i + 2], a[i + 3], a[i + 4]
if a[-1] != "varios":
    open(saida, "w").write(("ERRO: nenhuma função contém " + alvo + "\n") if alvo.startswith("0x8009") else f"// {modo} {alvo} em {a[2]}\n")
    sys.exit(0)
pasta = "/" + a[2].split("/", 1)[1]
for o in json.load(open(os.path.join(a[1], "overlays.json")))["overlays"]:
    if "/" + o["pasta"].strip("/") == pasta and (modo == "simbolos" or int(o["base"], 16) <= int(alvo, 16) < int(o["base"], 16) + o["tamanho"]):
        open(saida, "a").write(f"== {o['programa']} @ {o['base']}\n// {modo} {alvo}\n")
'''

OVERLAYS = {"overlays": [
    {"programa": "CARDGAME.PRO", "pasta": "mode", "base": "0x80082448", "tamanho": 0x30000},
    {"programa": "FIGHTSTG.PRO", "pasta": "mode", "base": "0x80082448", "tamanho": 0x22000},
    {"programa": "WSTAG010.PRO", "pasta": "stage", "base": "0x800A4CA4", "tamanho": 0x8000},
]}

GERADO_MAIN = """#include "recomp.h"
void f_MAIN_80012000(RecompContext* ctx) {
    f_CARDGAME_800A387C(ctx);
    dw3_call(ctx, 0x800A387Cu);
}
"""
GERADO_CARD = """#include "recomp.h"
void f_CARDGAME_800A387C(RecompContext* ctx);
void f_CARDGAME_800A387C(RecompContext* ctx) {
    ctx->r[2] = 1u;
    f_MAIN_80012000(ctx);
    f_CNTY_SEL_80082448(ctx);
    dw3_call(ctx, 0x80090000u);
}

void f_CARDGAME_800A3900(RecompContext* ctx) {
    f_CARDGAME_800A387C(ctx);
}
"""
GERADO_CNTY = """void f_CNTY_SEL_80082448(RecompContext* ctx) {
    ctx->r[3] = 2u;
}
"""


class Overlays(unittest.TestCase):
    setUp = test_oraculo.Servico.setUp
    pedir = test_oraculo.Servico.pedir

    def preparar(self):
        d = self.dir.name
        with open(os.path.join(d, "preparo", "gen-1", "proj", "overlays.json"), "w") as f:
            json.dump(OVERLAYS, f)
        self.log = os.path.join(d, "headless.log")
        for nome, valor in (("HEADLESS", executavel(d, "headless2", HEADLESS)),):
            p = mock.patch.object(servico, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {"LOG_HEADLESS": self.log})
        p.start()
        self.addCleanup(p.stop)

    def chamadas(self):
        return open(self.log).read().splitlines() if os.path.exists(self.log) else []

    def test_endereco_no_slot_responde_dos_overlays(self):
        self.preparar()
        status, r = self.pedir("ghidra", {"modo": "decompilar", "alvo": "0x8009E123"})
        self.assertEqual(status, 200, r)
        # O principal não tem a função (o erro dele sai), e os dois overlays do slot "mode" que cobrem respondem.
        self.assertNotIn("ERRO", r["texto"])
        self.assertIn("== CARDGAME.PRO @ 0x80082448", r["texto"])
        self.assertIn("== FIGHTSTG.PRO", r["texto"])
        self.assertNotIn("WSTAG010", r["texto"])
        c = self.chamadas()
        self.assertEqual(len(c), 2)  # o principal e uma rodada só para a pasta /mode
        self.assertIn(" DW3/mode -process -readOnly", c[1])
        self.assertTrue(c[1].endswith(" varios"))

    def test_principal_que_acha_vem_com_o_nome(self):
        self.preparar()
        r = self.pedir("ghidra", {"modo": "decompilar", "alvo": "0x800A5000"})[1]
        self.assertIn("== SLUS\n// decompilar 0x800A5000 em DW3", r["texto"])
        self.assertIn("== WSTAG010.PRO", r["texto"])

    def test_fora_dos_overlays_so_o_principal(self):
        self.preparar()
        r = self.pedir("ghidra", {"modo": "decompilar", "alvo": "0x80012345"})[1]
        self.assertEqual(r["texto"], "// decompilar 0x80012345 em DW3\n")
        self.assertEqual(len(self.chamadas()), 1)

    def test_programa_pedido(self):
        self.preparar()
        r = self.pedir("ghidra", {"modo": "desmontar", "alvo": "0x8009E000", "programa": "cardgame.pro"})[1]
        self.assertIn("ERRO", r["texto"])  # o de mentira só responde o principal
        self.assertIn(" DW3/mode -process CARDGAME.PRO -readOnly", self.chamadas()[0])
        self.assertEqual(self.pedir("ghidra", {"modo": "desmontar", "alvo": "0x1", "programa": "../x"})[0], 400)

    def test_simbolos_em_todos_os_slots(self):
        self.preparar()
        r = self.pedir("ghidra", {"modo": "simbolos", "alvo": "FUN_*"})[1]
        self.assertIn("== WSTAG010.PRO", r["texto"])
        self.assertIn("== CARDGAME.PRO", r["texto"])
        self.assertEqual(len(self.chamadas()), 3)

    def test_sem_overlays_json_como_antes(self):
        self.log = os.path.join(self.dir.name, "headless.log")
        r = self.pedir("ghidra", {"modo": "decompilar", "alvo": "0x8009E123"})[1]
        self.assertIn("decompilar 0x8009E123", r["texto"])

    def test_overlays_json_estragado(self):
        pasta = os.path.join(self.dir.name, "preparo", "gen-1", "proj")
        with open(os.path.join(pasta, "overlays.json"), "w") as f:
            f.write('{"overlays": [{"programa": "X"}, 3]}')
        self.assertEqual(servico.overlays(pasta), [])


class Recomp(unittest.TestCase):
    setUp = test_oraculo.Servico.setUp
    pedir = test_oraculo.Servico.pedir

    def gerar(self):
        d = self.dir.name
        g = os.path.join(d, "preparo", "gen-r", "src", "recomp-95a7", "generated")
        os.makedirs(g)
        for nome, texto in (("MAIN_0.c", GERADO_MAIN), ("CARDGAME_0.c", GERADO_CARD), ("CNTY_SEL_0.c", GERADO_CNTY)):
            with open(os.path.join(g, nome), "w") as f:
                f.write(texto)
        os.symlink("gen-r", os.path.join(d, "preparo", "build-recomp"))
        p = mock.patch.dict(servico.CONFIG, {"recomp": {"preparo": "build-recomp", "gerado": "src/*/generated"}})
        p.start()
        self.addCleanup(p.stop)
        oraculo_recomp._indices.clear()
        return g

    def test_funcao_do_overlay_com_chamadores_e_chamados(self):
        self.gerar()
        status, r = self.pedir("recomp", {"alvo": "0x800A387C"})
        self.assertEqual(status, 200, r)
        t = r["texto"]
        self.assertIn("== f_CARDGAME_800A387C  (CARDGAME_0.c, linhas 3-8)", t)
        self.assertIn("chamada por (direto): f_CARDGAME_800A3900, f_MAIN_80012000", t)
        self.assertIn("chamada por (dw3_call 0x800A387C): f_MAIN_80012000", t)
        self.assertIn("chama (direto): f_CNTY_SEL_80082448, f_MAIN_80012000", t)
        self.assertIn("chama (dw3_call): 0x80090000", t)
        self.assertIn("ctx->r[2] = 1u;", t)

    def test_nome_segmento_e_sem_corpo(self):
        self.gerar()
        t = self.pedir("recomp", {"alvo": "f_CNTY_SEL_80082448", "corpo": False})[1]["texto"]
        self.assertIn("chamada por (direto): f_CARDGAME_800A387C", t)
        self.assertNotIn("ctx->r[3]", t)
        self.assertIn("ERRO", self.pedir("recomp", {"alvo": "0x800A387C", "segmento": "MAIN"})[1]["texto"])

    def test_endereco_so_chamado_por_dw3_call(self):
        self.gerar()
        t = self.pedir("recomp", {"alvo": "0x80090000"})[1]["texto"]
        self.assertIn("nenhuma função gerada começa em 0x80090000", t)
        self.assertIn("chamam o endereço por dw3_call: f_CARDGAME_800A387C", t)

    def test_recusas(self):
        self.assertEqual(self.pedir("recomp", {"alvo": "0x800A387C"})[0], 400)  # sem oraculo.recomp
        self.gerar()
        self.assertEqual(self.pedir("recomp", {"alvo": "../../etc"})[0], 400)
        self.assertEqual(self.pedir("recomp", {"alvo": "0x1", "segmento": "a b"})[0], 400)

    def test_preparo_sem_o_c(self):
        with mock.patch.dict(servico.CONFIG, {"recomp": {"preparo": "build-recomp", "gerado": "src/*/generated"}}):
            status, r = self.pedir("recomp", {"alvo": "0x800A387C"})
        self.assertEqual(status, 400)
        self.assertIn("o preparo rodou?", r["erro"])

    def test_glob_nao_sai_do_preparo(self):
        self.gerar()
        self.assertIsNone(oraculo_recomp.pasta_gerada(os.path.join(self.dir.name, "preparo"),
                                                      {"preparo": "build-recomp", "gerado": "../../*"}))


class Contrato(unittest.TestCase):
    def test_mcp_tem_recomp_e_programa(self):
        nomes = {f["name"]: f for f in oraculo_mcp.FERRAMENTAS}
        self.assertIn("recomp", nomes)
        self.assertIn("programa", nomes["ghidra"]["inputSchema"]["properties"])
        with mock.patch.object(oraculo_mcp, "chamar", return_value={"texto": "== f_X", "segundos": 0.1}) as c:
            r = oraculo_mcp.responder({"id": 1, "method": "tools/call", "params": {"name": "recomp", "arguments": {"alvo": "0x800A387C"}}}, "/tmp")
        c.assert_called_once_with("recomp", {"alvo": "0x800A387C"})
        self.assertIn("== f_X", r["result"]["content"][0]["text"])

    def test_manifesto_recomp(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            def carregar(o):
                with open(os.path.join(d, "vvbuilder.json"), "w") as f:
                    json.dump({"app": {"command": ["true"]}, "oraculo": o}, f)
                return manifest.load(d)
            self.assertEqual(carregar({"recomp": {"preparo": "build-recomp", "gerado": "src/*/generated"}}).extras["oraculo"]["recomp"]["gerado"], "src/*/generated")
            for ruim in ({"recomp": {"preparo": "build-recomp"}}, {"recomp": {"preparo": "x", "gerado": "../y"}}):
                with self.assertRaises(manifest.ManifestError):
                    carregar(ruim)


if __name__ == "__main__":
    unittest.main()

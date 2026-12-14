"""O explorador do oráculo (esteira nova explorador; DW3, 04/11: o 62 levou três correções para ver que o cursor da mão
anda com o botão segurado e não com o toque, e o 420 ficou três rodadas no menu de troca). O emulador de mentira lê as
sequências do Lua e anda o "cursor" só com DOWN segurado por mais de 2 quadros. Sem emulador:

    cd worker && python3 -m unittest tests.test_oraculo_explorar
"""

import json
import os
import re
import time
import unittest
from unittest import mock

from tests import test_oraculo as base
from vvbuilder_worker import mcps, oraculo_explorar as explorador, oraculo_mcp
from vvbuilder_worker import servico_projeto as oraculo

EMULADOR = r'''#!/usr/bin/env python3
import re, struct, sys, os
lua = open(re.search(r'dofile\("(.+)"\)', sys.argv[-1]).group(1)).read()
saida = re.search(r'local saida = "(.+)"', lua).group(1)
assert "PCSX.SIO0.slots[1].pads[1]" in lua and "pad.setOverride(b)" in lua and "carregar()" in lua
linha = next(l for l in lua.splitlines() if l.startswith("local seqs = "))
tamanho = int(re.search(r"for j = 0, (\d+) do", lua).group(1)) + 1
for k, seq in enumerate(linha.split("{total = ")[1:], start=1):
    apertos, soltos = {}, {}
    for q, a, s in re.findall(r"\[(\d+)\] = \{\{([^}]*)\}, \{([^}]*)\}\}", seq):
        for b in filter(None, (x.strip() for x in a.split(","))):
            apertos.setdefault(b, int(q))
        for b in filter(None, (x.strip() for x in s.split(","))):
            soltos[b] = int(q)
    segurou = soltos.get("B.DOWN", 0) - apertos.get("B.DOWN", 0)
    ram = bytearray(tamanho)
    ram[0] = 1 if segurou > 2 else 0          # o cursor: só com o botão segurado ("held")
    ram[1] = 1 if "B.DOWN" in apertos else 0  # o "pressed": qualquer toque
    open(os.path.join(saida, f"ram-{k}-0.bin"), "wb").write(bytes(ram))
    px = b"\xff\x7f" if ram[0] else b"\x1f\x00"
    open(os.path.join(saida, f"quadro-{k}.raw"), "wb").write(struct.pack("<HHB", 2, 2, 16) + b"\x1f\x00" * 3 + px)
open(os.path.join(saida, "fim"), "wb").write(b"\x01")
'''

PEDIDO = {"item": "item-4", "state": "cena3.sstate", "ler": [{"endereco": "0x800A1012", "tamanho": 16}],
          "sequencias": [{"nome": "tocar_baixo", "passos": [{"botao": "DOWN", "modo": "tocar"}]},
                         {"nome": "segurar_baixo", "passos": [{"botao": "DOWN", "modo": "segurar", "quadros": 20}, {"espera": 5}]}]}


class Base(unittest.TestCase):
    pedir = base.Servico.pedir

    def setUp(self):
        base.Servico.setUp(self)
        p = mock.patch.object(explorador.s, "EMULADOR", base.executavel(self.dir.name, "pcsx-explorar", EMULADOR))
        p.start()
        self.addCleanup(p.stop)


class Explorar(Base):
    def test_segurar_anda_o_cursor_e_tocar_nao(self):
        status, r = self.pedir("explorar", PEDIDO)
        self.assertEqual(status, 200, r)
        tocar, segurar = r["linhas"]
        self.assertEqual(tocar["sequencia"], "tocar_baixo")
        self.assertEqual(tocar["ram"], ["0x800a1013: 00 -> 01"])  # só o "pressed"
        self.assertEqual(tocar["tela_mudou_pct"], 0.0)
        self.assertEqual(segurar["ram"], ["0x800a1012: 0000 -> 0101"])  # o cursor e o "pressed"
        self.assertEqual(segurar["tela_mudou_pct"], 25.0)
        self.assertEqual(r["base"], segurar["quadros"])  # a linha de base tem o tamanho da mais longa

    def test_recusas(self):
        for corpo in ({**PEDIDO, "state": "nao_tem.sstate"}, {**PEDIDO, "ler": []},
                      {**PEDIDO, "sequencias": [{"passos": [{"botao": "X"}]}]},
                      {**PEDIDO, "sequencias": [{"passos": [{"botao": "DOWN", "modo": "mexer"}]}]},
                      {**PEDIDO, "sequencias": [{"passos": []}] * 9}):
            self.assertEqual(self.pedir("explorar", corpo)[0], 400, corpo)

    def test_eventos(self):
        ev, total = explorador.eventos([{"botao": ["DOWN", "CIRCLE"], "modo": "segurar", "quadros": 4}, {"espera": 3},
                                        {"botao": "CROSS"}])
        self.assertEqual(ev[1], (["DOWN", "CIRCLE"], []))
        self.assertEqual(ev[5], ([], ["DOWN", "CIRCLE"]))
        self.assertEqual(ev[9], (["CROSS"], []))
        self.assertEqual(ev[11], ([], ["CROSS"]))
        self.assertEqual(total, 11 + explorador.ASSENTAR)


class PeloPortao(Base):
    def registrar(self, explorador_ligado):
        task = {"job": {"id": 6262}, "projeto": {"item": "4"}, **({"explorador": True} if explorador_ligado else {})}
        with oraculo._lock:
            oraculo._ativos["7"] = {"nome": "127.0.0.1", "chave": "segredo", "versao": "v", "uso": time.time()}
            oraculo._jobs[6262] = ("7", "item-4")
            oraculo._marcas[6262] = {"explorador"} if task.get("explorador") else set()
        self.addCleanup(oraculo.esquecer, 6262)

    def test_so_com_a_flag(self):
        self.registrar(False)
        with mock.patch.object(oraculo, "PORTA", self.porta):
            self.assertEqual(oraculo.atender(6262, "explorar", json.dumps(PEDIDO).encode())[0], 403)
        self.registrar(True)
        with mock.patch.object(oraculo, "PORTA", self.porta):
            status, r = oraculo.atender(6262, "explorar", json.dumps({**PEDIDO, "item": "item-9"}).encode())
        self.assertEqual(status, 200, r)

    def test_o_mcp_mostra_a_tabela(self):
        self.registrar(True)
        raiz = os.path.join(self.dir.name, "job")
        os.makedirs(raiz)
        with mock.patch.object(oraculo_mcp, "chamar", side_effect=lambda rota, corpo, t: oraculo.atender(
                6262, rota, json.dumps(corpo).encode())[1]), mock.patch.object(oraculo, "PORTA", self.porta):
            texto = oraculo_mcp.explorar({k: v for k, v in PEDIDO.items() if k != "item"}, raiz)
        self.assertIn("| segurar_baixo | ", texto)
        self.assertIn("0x800a1012: 0000 -> 0101", texto)
        self.assertIn("25.0%", texto)
        png = re.search(r"(\.vvbuilder/oraculo/explorar-\d+-segurar_baixo\.png)", texto).group(1)
        self.assertTrue(open(os.path.join(raiz, png), "rb").read().startswith(b"\x89PNG"))


class Ferramenta(unittest.TestCase):
    def test_so_com_explorador(self):
        nomes = lambda argv: [f["name"] for f in oraculo_mcp.ferramentas(argv)]  # noqa: E731
        self.assertNotIn("explorar", nomes([]))
        self.assertIn("explorar", nomes(["--explorador"]))
        msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "explorar", "arguments": {}}}
        self.assertIn("error", oraculo_mcp.responder(msg, "/tmp", []))
        com = mcps.do_passo({"_oraculo": True, "explorador": True}, "")["oraculo"]
        self.assertIn("--explorador", com["args"])
        self.assertIn("explorar(state, ler, sequencias)", com["nota"])
        self.assertNotIn("--explorador", mcps.do_passo({"_oraculo": True}, "")["oraculo"]["args"])


if __name__ == "__main__":
    unittest.main()

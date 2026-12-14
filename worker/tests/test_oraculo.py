"""O oráculo de projeto: as rotas (oraculo_servico.py) no serviço do projeto (servico_projeto_srv.py) com um emulador e
um Ghidra de mentira, o worker que o sobe e repassa (servico_projeto.py), o portão (/oraculo/<token>) e o MCP oraculo. De ponta a ponta: o MCP pergunta, o portão confere o
token, o worker põe o item do job e o serviço responde.

    cd worker && python3 -m unittest discover tests
"""

import base64
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock

from vvbuilder_worker import gateway, manifest, mcps, oraculo_mcp, oraculo_servico as servico, sandbox, steps
from vvbuilder_worker import servico_projeto as oraculo, servico_projeto_srv as srv
from vvbuilder_worker import ext_oraculo

EMULADOR = r'''#!/usr/bin/env python3
import re, struct, sys, os
lua = open(re.search(r'dofile\("(.+)"\)', sys.argv[-1]).group(1)).read()
saida = re.search(r'local saida = "(.+)"', lua).group(1)
open(os.path.join(saida, "visto.lua"), "w").write(lua)
if "-- TRAVAR" in lua:  # o modo 6 do DW3: alguns Vsync e depois nenhum
    open(os.path.join(saida, "progresso"), "wb").write(struct.pack("<I", 15))
    import time; time.sleep(120)
if "-- SEM_VSYNC" in lua:
    import time; time.sleep(120)
for i, t in enumerate(int(m) + 1 for m in re.findall(r"for j = 0, (\d+) do", lua)):
    open(os.path.join(saida, f"ram-{i}.bin"), "wb").write(bytes(range(t % 256)) if t < 256 else b"\xab" * t)
if "quadro.raw" in lua:
    open(os.path.join(saida, "quadro.raw"), "wb").write(struct.pack("<HHB", 2, 2, 16) + b"\x1f\x00" * 4)
m = re.search(r'local sf = Support.File.open\("(.+?)"', lua)
if m:
    open(m.group(1), "wb").write(b"STATE")
open(os.path.join(saida, "fim"), "wb").write(b"\x01")
print("emulador de mentira")
'''

HEADLESS = r'''#!/usr/bin/env python3
import sys
a = sys.argv
i = a.index("-postScript")
modo, alvo, saida = a[i + 2], a[i + 3], a[i + 4]
open(saida, "w").write(f"// {modo} {alvo} em {a[1]} {a[2]}\nint f(void) {{ return 0; }}\n")
'''


def executavel(pasta, nome, texto):
    p = os.path.join(pasta, nome)
    with open(p, "w") as f:
        f.write(texto.replace("/usr/bin/env python3", sys.executable))
    os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
    return p


class Servico(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = self.dir.name
        for sub in ("oraculo", "cadernos/item-4/states", "preparo/gen-1/proj", "entrada"):
            os.makedirs(os.path.join(d, sub))
        os.symlink("gen-1", os.path.join(d, "preparo", "ghidra"))
        open(os.path.join(d, "preparo", "gen-1", "proj", "DW3.gpr"), "w").close()
        open(os.path.join(d, "cadernos", "item-4", "states", "cena3.sstate"), "wb").write(b"x")
        config = {"ghidra": {"preparo": "ghidra", "pasta": "proj", "projeto": "DW3", "programa": "SLUS"},
                  "emulador": {"bios": "bios.bin", "iso": "dw3.cue"}}
        for alvo, nome, valor in ((srv, "CHAVE", "segredo"), (srv, "RAIZ", os.path.join(d, "oraculo"))):
            p = mock.patch.object(alvo, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(srv.ROTAS, servico.ROTAS)
        p.start()
        self.addCleanup(p.stop)
        for nome, valor in (("CONFIG", config), ("RAIZ", os.path.join(d, "oraculo")),
                            ("CADERNOS", os.path.join(d, "cadernos")), ("PREPARO", os.path.join(d, "preparo")),
                            ("ENTRADA", os.path.join(d, "entrada")), ("EMULADOR", executavel(d, "pcsx", EMULADOR)),
                            ("HEADLESS", executavel(d, "headless", HEADLESS))):
            p = mock.patch.object(servico, nome, valor)
            p.start()
            self.addCleanup(p.stop)
        os.makedirs(os.path.join(d, "oraculo", "tmp"))
        self.srv = srv.ThreadingHTTPServer(("127.0.0.1", 0), srv.Atendente)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.shutdown)
        self.porta = self.srv.server_address[1]

    def pedir(self, rota, corpo, chave="segredo"):
        req = urllib.request.Request(f"http://127.0.0.1:{self.porta}/{rota}", json.dumps(corpo).encode(),
                                     {"X-Oraculo-Chave": chave}, method="POST")
        abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        try:
            with abrir(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_sem_chave_nao_responde(self):
        self.assertEqual(self.pedir("ghidra", {"modo": "decompilar", "alvo": "0x80010000"}, chave="outra")[0], 401)

    def test_ghidra_com_a_copia_do_projeto(self):
        status, r = self.pedir("ghidra", {"modo": "decompilar", "alvo": "FUN_80012345"})
        self.assertEqual(status, 200, r)
        self.assertIn("decompilar FUN_80012345", r["texto"])
        self.assertIn(os.path.join(self.dir.name, "oraculo", "ghidra") + " DW3", r["texto"])
        self.assertTrue(os.path.exists(os.path.join(self.dir.name, "oraculo", "ghidra", "DW3.gpr")))
        self.assertEqual(self.pedir("ghidra", {"modo": "apagar", "alvo": "x"})[0], 400)
        self.assertEqual(self.pedir("ghidra", {"modo": "xrefs", "alvo": "a;rm -rf /"})[0], 400)

    def test_rodar_le_ram_captura_e_salva(self):
        status, r = self.pedir("rodar", {"item": "item-4", "state": "cena3.sstate", "quadros": 120, "lua": "-- nada",
                                         "ler": [{"endereco": "0x800A1234", "tamanho": 4}], "capturar": True,
                                         "salvar": "depois.sstate"})
        self.assertEqual(status, 200, r)
        self.assertEqual(r["ram"], [{"endereco": "0x800a1234", "tamanho": 4, "hex": "00010203"}])
        self.assertTrue(base64.b64decode(r["png"]).startswith(b"\x89PNG"))
        self.assertEqual(open(os.path.join(self.dir.name, "cadernos", "item-4", "states", "depois.sstate"), "rb").read(), b"STATE")

    def test_jogo_sem_vsync_para_e_solta_o_emulador(self):
        # Item 34 do DW3: depois do state, o jogo para de emitir Vsync; a rodada prendia o emulador por 300 s.
        with mock.patch.object(servico, "VSYNC_PARADO_S", 1), mock.patch.object(servico, "_emulador", threading.Semaphore(1)):
            inicio = time.time()
            status, r = self.pedir("rodar", {"item": "item-4", "state": "cena3.sstate", "quadros": 600, "lua": "-- TRAVAR"})
            self.assertEqual(status, 500)
            self.assertIn("parou de emitir Vsync depois de 15 de 600", r["erro"])
            self.assertLess(time.time() - inicio, 10)
            status, r = self.pedir("rodar", {"item": "item-4", "quadros": 1})  # a próxima pega o emulador
            self.assertEqual(status, 200, r)

    def test_limite_de_tempo_sem_nenhum_vsync(self):
        with mock.patch.object(servico, "RODAR_TIMEOUT", 1):
            status, r = self.pedir("rodar", {"item": "item-4", "quadros": 60, "lua": "-- SEM_VSYNC"})
        self.assertEqual(status, 500)
        self.assertIn("passou do limite de 1 s com 0 de 60", r["erro"])

    def test_cliente_que_largou_mata_o_emulador(self):
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, "oraculo.lua"), "w").write('local saida = "' + tmp + '"\n-- SEM_VSYNC\n')
            cmd = [servico.EMULADOR, "-exec", f'dofile("{os.path.join(tmp, "oraculo.lua")}")']
            inicio = time.time()
            with self.assertRaisesRegex(RuntimeError, "largado pelo cliente"):
                servico.executar(cmd, tmp, 60, desistiu=lambda: True)
            self.assertLess(time.time() - inicio, 10)

    def test_o_lua_grava_o_progresso(self):
        lua, _ = servico.script_rodar({"item": "item-4", "quadros": 30}, "/tmp/x")
        self.assertIn("/progresso", lua)
        self.assertIn("p:writeU32(quadro)", lua)

    def test_lua_do_pedido(self):
        lua, regioes = servico.script_rodar({"item": "item-4", "state": "cena3.sstate", "quadros": 30,
                                             "ler": [{"endereco": "0x801FFFFF", "tamanho": 2}]}, "/tmp/x")
        self.assertEqual(regioes, [(0x1FFFFF, 2)])
        self.assertIn("PCSX.loadSaveState", lua)
        self.assertIn("if quadro >= 30 then", lua)
        self.assertIn("% 2097152", lua)

    def test_recusas(self):
        for corpo in ({"item": "item-4", "state": "../../x", "quadros": 1}, {"item": "item-4", "state": "nao.sstate", "quadros": 1},
                      {"item": "../p2", "quadros": 1}, {"item": "item-4", "quadros": 0},
                      {"item": "item-4", "quadros": 1, "ler": [{"endereco": "0x80000000", "tamanho": 70000}]},
                      {"item": "item-4", "quadros": 1, "salvar": "x.bin"}):
            self.assertEqual(self.pedir("rodar", corpo)[0], 400, corpo)


class DePontaAPonta(Servico):
    """O MCP no sandbox → o portão → o worker (servico_projeto.atender) → o serviço."""

    def test_mcp_portao_worker_servico(self):
        gw = gateway.ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
        threading.Thread(target=gw.serve_forever, daemon=True).start()
        self.addCleanup(gw.shutdown)
        token = gateway.issue(5151)
        self.addCleanup(gateway.revoke, 5151)
        with oraculo._lock:
            oraculo._ativos["7"] = {"nome": "127.0.0.1", "chave": "segredo", "versao": "v", "uso": time.time()}
            oraculo._jobs[5151] = ("7", "item-4")
        self.addCleanup(oraculo.recolher, False, True)
        raiz = os.path.join(self.dir.name, "job")
        os.makedirs(raiz)
        url = f"http://127.0.0.1:{gw.server_address[1]}/oraculo/{token}"
        with mock.patch.object(oraculo, "PORTA", self.porta), mock.patch.dict(os.environ, {"VVBUILDER_ORACULO_URL": url}), \
                mock.patch.object(sandbox, "docker"):
            texto = oraculo_mcp.rodar_jogo({"state": "cena3.sstate", "quadros": 10, "capturar": True, "png": "tela.png",
                                            "ler": [{"endereco": "0x80000010", "tamanho": 2}]}, raiz)
            # O item é o do job: o que o agente mandar no corpo não vale.
            status, r = oraculo.atender(5151, "rodar", json.dumps({"item": "item-9", "state": "cena3.sstate", "quadros": 1}).encode())
            g = oraculo_mcp.ghidra({"modo": "simbolos", "alvo": "FUN_*"})
        self.assertIn("RAM 0x80000010 (2 bytes): 0001", texto)
        self.assertIn("tela do último quadro: tela.png", texto)
        self.assertTrue(open(os.path.join(raiz, "tela.png"), "rb").read().startswith(b"\x89PNG"))
        self.assertEqual(status, 200, r)
        self.assertIn("simbolos FUN_*", g)
        self.assertEqual({k: v for k, v in oraculo.resumo_do_job(5151).items() if k != "segundos"}, {"ghidra": 1, "rodar": 2})
        self.assertIsNone(oraculo.resumo_do_job(5151))
        abrir = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        with self.assertRaises(urllib.error.HTTPError) as e:
            abrir(urllib.request.Request(f"http://127.0.0.1:{gw.server_address[1]}/oraculo/errado/rodar", b"{}", method="POST"), timeout=10)
        self.assertEqual(e.exception.code, 401)

    def test_job_sem_oraculo(self):
        self.assertEqual(oraculo.atender(999, "rodar", b"{}")[0], 503)


class Worker(unittest.TestCase):
    TASK = {"job": {"id": 77}, "repo": {"name": "dw3"}, "projeto": {"id": 7, "item": "4"}}
    CONFIG = {"oraculo": {"ghidra": {"preparo": "ghidra", "projeto": "DW3"}}}

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for alvo in (oraculo, oraculo.caderno, oraculo.preparo):
            p = mock.patch.object(alvo, "DATA", self.dir.name)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(oraculo.recolher, False, True)

    def test_sobe_uma_vez_e_registra_o_job(self):
        chamadas = []

        def docker(*args, **kw):
            chamadas.append(args)
            return mock.Mock(returncode=1 if args[0] == "inspect" else 0, stdout="", stderr="")
        with mock.patch.object(sandbox, "docker", side_effect=docker), mock.patch.object(sandbox, "mode", return_value="docker"), \
                mock.patch.object(sandbox, "ATTACH", ""), mock.patch.object(sandbox, "VOLUME", ""), mock.patch.object(sandbox, "DATA_HOST", "/host"), \
                mock.patch.object(oraculo.entrada, "pasta_repo", return_value="/data/entrada/dw3"):
            self.assertTrue(oraculo.garantir(self.TASK, self.CONFIG, lambda _: None))
            run = next(a for a in chamadas if a[0] == "run")
            # Na segunda vez o contêiner já está de pé com a mesma versão: não sobe outro.
            versao = oraculo._ativos["7"]["versao"]
            chamadas.clear()
            with mock.patch.object(sandbox, "docker", side_effect=lambda *a, **k: mock.Mock(returncode=0, stdout=f"running {versao}", stderr="")) as d2:
                self.assertTrue(oraculo.garantir({**self.TASK, "job": {"id": 78}}, self.CONFIG, lambda _: None))
                self.assertFalse(any(c.args[0] == "run" for c in d2.call_args_list))
        args = " ".join(run)
        self.assertIn("src=/host/cadernos/projeto-7,dst=/cadernos", args)
        self.assertIn("dst=/entrada,readonly", args)
        self.assertIn("vvbuilder_worker.servico_projeto_srv", args)
        self.assertIn("-e SERVICO_MODULOS=vvbuilder_worker.oraculo_servico", args)
        self.assertIn("--cap-drop ALL", args)
        # O rootfs é só leitura e o Java ignora o HOME: a configuração do Ghidra vai para a pasta gravável do oráculo.
        self.assertIn("-e XDG_CONFIG_HOME=/oraculo/home/.config", args)
        self.assertEqual(oraculo._jobs[77], ("7", "item-4"))
        self.assertEqual(oraculo._jobs[78], ("7", "item-4"))

    def test_sem_projeto_ou_sem_config(self):
        with mock.patch.object(sandbox, "mode", return_value="docker"):
            self.assertFalse(oraculo.garantir({**self.TASK, "projeto": {}}, self.CONFIG, lambda _: None))
            self.assertFalse(oraculo.garantir(self.TASK, None, lambda _: None))

    def test_recolhe_o_ocioso(self):
        with oraculo._lock:
            oraculo._ativos["8"] = {"nome": "x", "chave": "k", "versao": "v", "uso": time.time() - 10 * 3600}
            oraculo._ativos["9"] = {"nome": "y", "chave": "k", "versao": "v", "uso": time.time()}
            oraculo._jobs[1] = ("8", "item-1")
        with mock.patch.object(sandbox, "docker") as d:
            self.assertEqual(oraculo.recolher(), ["8"])
            self.assertNotIn(1, oraculo._jobs)
            self.assertEqual(oraculo.recolher(rodando=False, drenando=True), ["9"])
        self.assertEqual(d.call_count, 2)


class Ferramentas(unittest.TestCase):
    def test_mcp_entra_para_qualquer_modelo_e_fora_da_investigacao(self):
        task = {"_oraculo": True, "_mcps": mcps.do_passo({"_oraculo": True}, valor="")}
        self.assertEqual(list(task["_mcps"]), ["oraculo"])
        self.assertTrue(mcps.liberado(ext_oraculo.SERVIDOR, None))
        with mock.patch.object(steps.mecanismos, "ligado", return_value=False):
            self.assertEqual(list(steps.mcp_externos(task)), ["oraculo"])
        self.assertIn("oraculo", mcps.para("claude-sonnet", task["_mcps"]))
        self.assertNotIn("oraculo", mcps.do_passo({}, valor=""))

    def test_png_so_dentro_da_pasta_do_job(self):
        with self.assertRaises(ValueError):
            oraculo_mcp.destino_png("../fora.png", "/tmp/job")
        with self.assertRaises(ValueError):
            oraculo_mcp.destino_png("tela.txt", "/tmp/job")
        self.assertTrue(oraculo_mcp.destino_png(None, "/tmp/job").startswith(os.path.realpath("/tmp/job")))

    def test_portao_passa_a_url(self):
        self.assertTrue(gateway.sandbox_env(99, "http://gw:8399")["VVBUILDER_ORACULO_URL"].startswith("http://gw:8399/oraculo/vvb-"))
        gateway.revoke(99)

    def test_manifesto(self):
        with tempfile.TemporaryDirectory() as d:
            def carregar(o):
                with open(os.path.join(d, "vvbuilder.json"), "w") as f:
                    json.dump({"app": {"command": ["true"]}, "oraculo": o}, f)
                return manifest.load(d)
            self.assertEqual(carregar({"emulador": {"bios": "b.bin", "iso": "j.cue"}}).extras["oraculo"]["emulador"]["iso"], "j.cue")
            # "pasta": "" é a raiz do preparo, como no exemplo de vvpost/docs/vvbuilder-json.md (o DW3 caiu nele).
            self.assertEqual(carregar({"ghidra": {"preparo": "ghidra", "pasta": "", "projeto": "DW3"}}).extras["oraculo"]["ghidra"]["pasta"], "")
            for ruim in ({}, {"ghidra": {"preparo": "ghidra"}}, {"emulador": {"bios": "/etc/x", "iso": "j"}}, {"outro": {}},
                         {"ghidra": {"preparo": "", "projeto": "DW3"}}):
                with self.assertRaises(manifest.ManifestError):
                    carregar(ruim)


if __name__ == "__main__":
    unittest.main()

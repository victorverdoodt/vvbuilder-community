"""O agente só alcança os MCPs pela ponte e não tem o código do worker (vvpost/docs/isolamento.md):

    cd worker && python3 -m unittest tests.test_isolamento

Os testes com Docker (o contêiner do agente de verdade) só rodam onde o docker responde.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from vvbuilder_worker import agente_remoto, mcps, ponte_mcp

# Um servidor MCP de mentira: responde cada linha com o eco dela, e diz no fim quantas leu.
ECO = "import sys\nfor l in sys.stdin:\n    sys.stdout.write('eco ' + l)\n    sys.stdout.flush()\n"


def docker_ok() -> bool:
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "image", "inspect", "node:22-bookworm-slim"], capture_output=True).returncode == 0


class Catalogo(unittest.TestCase):
    def test_todo_mcp_do_catalogo_diz_o_lugar_e_nenhum_e_o_agente(self):
        for nome, s in mcps.CATALOGO.items():
            self.assertIn("lugar", s, f"{nome} sem lugar")
            self.assertEqual(mcps.lugar(s), "ferramentas")
        with self.assertRaisesRegex(ValueError, "lugar 'agente'"):
            mcps.lugar({"command": "x", "lugar": "agente"})

    def test_todo_mcp_em_python_sobe_com_o_ambiente_que_a_ponte_da(self):
        # A ponte passa só AMBIENTE_BASE e o env do servidor (mcps.para): sem o PYTHONPATH, o -P não acha o pacote e o
        # servidor morre calado (visao e oraculo no job 469 do DW3, 07/11).
        base = {k: os.environ[k] for k in ponte_mcp.AMBIENTE_BASE if os.environ.get(k)}
        with tempfile.TemporaryDirectory() as d:
            for nome, s in mcps.para("deepseek/x", {n: {**c, "todos": True} for n, c in mcps.CATALOGO.items()}).items():
                args = s["args"]
                if "-m" not in args or not args[args.index("-m") + 1].startswith("vvbuilder_worker."):
                    continue
                modulo = args[args.index("-m") + 1]
                r = subprocess.run([sys.executable, "-P", "-s", "-c", f"import importlib.util as u; assert u.find_spec({modulo!r})"],
                                   cwd=d, env={**base, **s["env"]}, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, f"{nome}: {r.stderr[-300:]}")

    def test_o_script_da_imagem_procura_cada_mcp_do_catalogo(self):
        script = agente_remoto.proibidos(mcps.CATALOGO)
        for esperado in ("/opt/vvbuilder", "/opt/vvpost", "command -v rea", "import vvbuilder_worker"):
            self.assertIn(esperado, script)


@unittest.skipUnless(shutil.which("node"), "sem node")
class Ponte(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        ponte_mcp.medidas()
        self.ponte = ponte_mcp.Ponte({"eco": {"command": sys.executable, "args": ["-c", ECO], "lugar": "ferramentas"}},
                                     "127.0.0.1", self.tmp.name, lambda _: None)

    def tearDown(self):
        self.ponte.fechar()
        self.tmp.cleanup()

    def cliente(self, nome="eco", token=None):
        c = self.ponte.config()["eco"]
        args = list(c["args"])
        if token is not None:
            args[-1] = f"{token} {nome}"
        return subprocess.run([c["command"], *args], input='{"method":"tools/call"}\n{"x":1}\n', capture_output=True,
                              text=True, timeout=30)

    def test_a_cli_recebe_o_cliente_generico_sem_o_comando_do_servidor(self):
        c = self.ponte.config()["eco"]
        self.assertEqual(c["command"], "node")
        self.assertNotIn(sys.executable, json.dumps(c))

    def test_o_servidor_responde_pela_ponte_e_deixa_a_medida(self):
        r = self.cliente()
        self.assertEqual(r.stdout.splitlines(), ['eco {"method":"tools/call"}', 'eco {"x":1}'])
        for _ in range(50):
            if m := ponte_mcp.medidas(limpar=False):
                break
            time.sleep(0.1)
        self.assertEqual(m[0]["mcp"], "eco")
        self.assertEqual(m[0]["chamadas"], 1)
        self.assertGreater(m[0]["bytes_saida"], 0)

    def test_o_servidor_que_morre_calado_deixa_o_motivo(self):
        linhas = []
        ponte = ponte_mcp.Ponte({"morto": {"command": sys.executable, "args": ["-c", "import sys; sys.exit('sem o pacote')"],
                                           "lugar": "ferramentas"}}, "127.0.0.1", self.tmp.name, linhas.append)
        try:
            c = ponte.config()["morto"]
            subprocess.run([c["command"], *c["args"]], input='{"method":"initialize"}\n', capture_output=True, text=True,
                           timeout=30)
            for _ in range(50):
                if m := [x for x in ponte_mcp.medidas(limpar=False) if x["mcp"] == "morto"]:
                    break
                time.sleep(0.1)
        finally:
            ponte.fechar()
        self.assertIsNone(m[0]["partida_s"])
        self.assertEqual(m[0]["erro"], "sem o pacote")
        self.assertTrue(any("morto saiu sem responder: sem o pacote" in l for l in linhas))

    def test_token_errado_nao_abre_o_servidor(self):
        r = self.cliente(token="0" * 32)
        self.assertEqual(r.stdout, "")


@unittest.skipUnless(shutil.which("node"), "sem node")
class Servico(unittest.TestCase):
    """O MCP que o núcleo pôs no serviço do projeto: a CLI recebe o cliente apontado para lá, e o anfitrião do serviço só
    abre o servidor para o token que o worker registrou."""

    def test_o_cliente_aponta_para_o_servico_e_o_anfitriao_atende_o_token_registrado(self):
        with tempfile.TemporaryDirectory() as d:
            anfitriao = ponte_mcp.Ponte({}, "", d, lambda _: None)
            try:
                token = "a" * 48
                anfitriao.registrar(token, {"web": {"command": sys.executable, "args": ["-c", ECO]}}, d)
                no_job = ponte_mcp.Ponte({"web": {"command": "nao-roda-aqui", "servico": {"host": "127.0.0.1",
                                                  "porta": anfitriao.porta, "token": token}}}, "127.0.0.1", d, lambda _: None)
                c = no_job.config()["web"]
                self.assertEqual(c["args"][-3:], ["127.0.0.1", str(anfitriao.porta), f"{token} web"])
                r = subprocess.run([c["command"], *c["args"]], input="oi\n", capture_output=True, text=True, timeout=30)
                self.assertEqual(r.stdout, "eco oi\n")
                anfitriao.remover(token)
                r = subprocess.run([c["command"], *c["args"]], input="oi\n", capture_output=True, text=True, timeout=30)
                self.assertEqual(r.stdout, "")
                no_job.fechar()
            finally:
                anfitriao.fechar()


class Kit(unittest.TestCase):
    def test_roda_so_o_que_esta_no_kit_e_dentro_do_job(self):
        from vvbuilder_worker import kit_mcp
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError, "fora do kit"):
                kit_mcp.executar({"ferramenta": "sh", "argumentos": ["-c", "id"]}, d)
            with self.assertRaisesRegex(ValueError, "dentro do job"):
                kit_mcp._dentro(d, "../..")
            self.assertEqual(kit_mcp._dentro(d, "sub"), os.path.realpath(os.path.join(d, "sub")))

    def test_o_kit_entra_no_passo_com_o_agente_separado_e_sai_pelo_nucleo(self):
        from unittest import mock
        task = {"job": {"id": 7}, "step": "code", "_agente_remoto": True}
        with mock.patch.object(mcps, "_kit_na_maquina", return_value=True), mock.patch.dict(os.environ, {"VVBUILDER_MCPS": ""}):
            self.assertIn("kit", mcps.do_passo(task))
            self.assertNotIn("kit", mcps.do_passo({**task, "_agente_remoto": False}))
            self.assertTrue(mcps.do_passo({**task, "mcp_desligados": ["kit"]})["kit"]["sob_demanda"])
            self.assertNotIn("kit", mcps.do_passo({**task, "mcp_desligados": ["kit"], "mecanismos": {"sob_demanda": False}}))


    def test_o_kit_entra_no_relay_com_a_regra_do_passo(self):
        from unittest import mock
        regra = {"permitir": ["plugin:vvpost-ferramenta-blender/*"], "bloquear": []}
        task = {"job": {"id": 7, "agent": "acp-relay"}, "step": "code", "ferramentas": regra}
        with mock.patch.object(mcps, "_kit_na_maquina", return_value=True), mock.patch.dict(os.environ, {"VVBUILDER_MCPS": ""}), \
             mock.patch("vvbuilder_worker.clis.conduzido", side_effect=lambda a: a == "acp-relay"):
            kit = mcps.do_passo(task)["kit"]
            self.assertEqual(json.loads(kit["env"]["VVBUILDER_KIT_REGRA"]), regra)
            self.assertNotIn("kit", mcps.do_passo({**task, "job": {"id": 7, "agent": "claude-code"}}))
            self.assertNotIn("VVBUILDER_KIT_REGRA", mcps.do_passo({**task, "ferramentas": None})["kit"]["env"])

    def test_o_kit_aplica_a_regra_do_passo_pelo_plugin(self):
        from unittest import mock
        from vvbuilder_worker import kit_mcp
        with tempfile.TemporaryDirectory() as d:
            for nome in ("vv-blender", "ffmpeg"):
                with open(os.path.join(d, nome), "w") as f:
                    f.write(f"#!/bin/sh\necho {nome} \"$@\" > saida.txt\n")
                os.chmod(os.path.join(d, nome), 0o755)
            kit = {"vv-blender": {"uso": "render: PNG", "kit": "blender", "plugin": "vvpost-ferramenta-blender", "caminho": None},
                   "ffmpeg": {"uso": "converte", "kit": "midia", "plugin": "vvpost-ferramenta-midia", "caminho": os.path.join(d, "ffmpeg")}}
            regra = {"permitir": ["plugin:vvpost-ferramenta-blender/*"], "bloquear": []}
            with mock.patch.object(kit_mcp, "KIT", kit), mock.patch.object(kit_mcp, "REGRA", regra), \
                 mock.patch.dict(os.environ, {"PATH": d + os.pathsep + os.environ.get("PATH", "")}):
                self.assertEqual(kit_mcp.disponiveis(), {"vv-blender": "render: PNG"})
                lista = kit_mcp.ferramentas({}, d)
                self.assertIn("- vv-blender (plugin vvpost-ferramenta-blender): render: PNG", lista)
                self.assertIn("1 ferramenta(s) de kit fora das regras", lista)
                self.assertEqual(kit_mcp._ferramentas_mcp()[0]["inputSchema"]["properties"]["ferramenta"]["enum"], ["vv-blender"])
                with self.assertRaisesRegex(ValueError, "fora das regras deste passo"):
                    kit_mcp.executar({"ferramenta": "ffmpeg"}, d)
                self.assertTrue(kit_mcp.executar({"ferramenta": "vv-blender", "argumentos": ["render", "a.obj"]}, d).startswith("saída 0"))
                with open(os.path.join(d, "saida.txt")) as f:
                    self.assertEqual(f.read().strip(), "vv-blender render a.obj")
            # Sem regra, nenhuma ferramenta de plugin entra; liberado por *, o do caminho absoluto (fora do PATH) também
            # roda; regra que não se lê não libera nada.
            with mock.patch.object(kit_mcp, "KIT", kit), mock.patch.object(kit_mcp, "REGRA", None):
                self.assertEqual(kit_mcp.disponiveis(), {})
                with self.assertRaisesRegex(ValueError, "libere com plugin:<id>/\\* em permitir"):
                    kit_mcp.executar({"ferramenta": "ffmpeg"}, d)
            with mock.patch.object(kit_mcp, "KIT", kit), mock.patch.object(kit_mcp, "REGRA", {"permitir": ["*"]}):
                self.assertIn("ffmpeg", kit_mcp.disponiveis())
                self.assertTrue(kit_mcp.executar({"ferramenta": "ffmpeg"}, d).startswith("saída 0"))
            # O passo só ganha o MCP kit quando a regra libera alguma ferramenta desta máquina.
            from vvbuilder_worker import mcps
            with mock.patch.object(kit_mcp, "KIT", kit), mock.patch.dict(os.environ, {"PATH": d + os.pathsep + os.environ.get("PATH", "")}):
                self.assertFalse(mcps._kit_na_maquina(None))
                self.assertFalse(mcps._kit_na_maquina({"permitir": ["leitura"], "bloquear": []}))
                self.assertTrue(mcps._kit_na_maquina({"permitir": ["plugin:vvpost-ferramenta-blender/*"]}))
            with mock.patch.dict(os.environ, {"VVBUILDER_KIT_REGRA": "{quebrada"}):
                self.assertFalse(kit_mcp.kits.permitido("vv-blender", "vvpost-ferramenta-blender", kit_mcp._regra()))


class Processo(unittest.TestCase):
    """O passo (inside.py) pede a execução e lê a saída que volta pela entrada, como de um Popen."""

    def test_a_saida_e_o_codigo_voltam_pela_entrada(self):
        r, w = os.pipe()
        emitidos = []
        agente_remoto.usar_canal(lambda t, **f: emitidos.append({"t": t, **f}), os.fdopen(r))
        try:
            p = agente_remoto.Processo(["claude", "-p", "x"], "/data/work/job-1/repo",
                                       {"PATH": "/usr/bin", "VVPOST_MCP": "/opt/vvpost/out/main/mcp.js", "PYTHONPATH": "/opt/vvbuilder"})
            pedido = emitidos[0]
            self.assertEqual((pedido["t"], pedido["cmd"]), ("exec", ["claude", "-p", "x"]))
            self.assertEqual(pedido["env"], {"PATH": "/usr/bin"})  # nada que aponte para o código do worker ou do VVPost
            with os.fdopen(w, "w") as entrada:
                entrada.write(json.dumps({"t": "exec_out", "id": pedido["id"], "l": "oi\n"}) + "\n")
                entrada.write(json.dumps({"t": "exec_fim", "id": pedido["id"], "code": 3}) + "\n")
            self.assertEqual(list(p.stdout), ["oi\n"])
            self.assertEqual((p.wait(5), p.poll()), (3, 3))
        finally:
            agente_remoto._canal = None


@unittest.skipUnless(docker_ok(), "sem docker com a node:22-bookworm-slim")
class ConteinerDoAgente(unittest.TestCase):
    def setUp(self):
        self.nome = f"vvb-agt-teste-{os.getpid()}"
        subprocess.run(["docker", "run", "-d", "--init", "--name", self.nome, "--user", "10002:10002", "--cap-drop", "ALL",
                        "--security-opt", "no-new-privileges", "--read-only", "--tmpfs", "/tmp:rw,exec,nosuid,size=64m",
                        "node:22-bookworm-slim", "sleep", "infinity"], check=True, capture_output=True)

    def tearDown(self):
        subprocess.run(["docker", "rm", "-f", self.nome], capture_output=True)

    def docker(self, *args, timeout=120):
        return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)

    def test_a_imagem_sem_o_worker_passa_e_com_ele_nao(self):
        agente_remoto.verificar_imagem(self.docker, "node:22-bookworm-slim", mcps.CATALOGO)
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "Dockerfile"), "w") as f:
                f.write("FROM node:22-bookworm-slim\nRUN mkdir -p /opt/vvpost/out\n")
            img = f"vvb-agente-sujo:{os.getpid()}"
            self.assertEqual(self.docker("build", "-q", "-t", img, d, timeout=300).returncode, 0)
            try:
                with self.assertRaisesRegex(RuntimeError, "/opt/vvpost"):
                    agente_remoto.verificar_imagem(self.docker, img, mcps.CATALOGO)
            finally:
                self.docker("rmi", "-f", img)

    def test_roda_a_cli_no_conteiner_e_mata_o_grupo(self):
        respostas = []
        fim = threading.Event()

        def responder(msg):
            respostas.append(msg)
            if msg["t"] == "exec_fim":
                fim.set()

        ex = agente_remoto.Execucoes(self.nome, responder, lambda _: None)
        ex.tratar({"t": "exec", "id": "a1", "cmd": ["sh", "-c", "echo $OLA; id -u; ls /opt/vvbuilder 2>&1; exit 4"],
                   "cwd": "/tmp", "env": {"OLA": "mundo"}})
        self.assertTrue(fim.wait(60))
        saida = "".join(m["l"] for m in respostas if m["t"] == "exec_out")
        self.assertIn("mundo\n10002\n", saida)
        self.assertIn("No such file", saida)
        self.assertEqual(respostas[-1], {"t": "exec_fim", "id": "a1", "code": 4})

        respostas.clear()
        fim.clear()
        ex.tratar({"t": "exec", "id": "b2", "cmd": ["sh", "-c", "sleep 300 & sleep 300; echo nunca"], "cwd": "/", "env": {}})
        time.sleep(2)
        ex.tratar({"t": "exec_kill", "id": "b2"})
        self.assertTrue(fim.wait(30))
        sobrou = self.docker("exec", self.nome, "sh", "-c", "cat /proc/[0-9]*/comm 2>/dev/null | grep -c '^sleep$' || true").stdout.strip()
        self.assertEqual(sobrou, "1")  # só o sleep infinity do contêiner


if __name__ == "__main__":
    unittest.main()

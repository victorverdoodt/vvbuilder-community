"""O preparo do repositório (preparo.py): o worker prepara a partir da principal, reaproveita pela chave, não repete
a falha, troca a geração de uma vez, e o ccache dos gates só lê o da principal.

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import extensoes, manifest, preparo, sandbox

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def sh(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True, env=ENV).stdout


VVB = {"app": {"command": ["true"]}, "ccache": True,
       "preparar": [{"nome": "ghidra", "command": ["analisar"], "depende": ["tools/**"]}, {"nome": "build", "command": ["make"]}]}


class Preparo(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = self.data = self.dir.name
        src = os.path.join(d, "src")
        os.makedirs(os.path.join(src, "tools"))
        sh(d, "init", "-q", "-b", "main", src)
        with open(os.path.join(src, "vvbuilder.json"), "w") as f:
            json.dump(VVB, f)
        with open(os.path.join(src, "tools", "a.py"), "w") as f:
            f.write("1\n")
        sh(src, "add", "-A")
        sh(src, "commit", "-qm", "base")
        os.makedirs(os.path.join(d, "repos"))
        sh(d, "clone", "-q", "--bare", src, os.path.join(d, "repos", "dw3.git"))
        self.src = src
        for alvo, valor in ((preparo, "DATA"), (preparo, "DIR")):
            p = mock.patch.object(alvo, valor, d if valor == "DATA" else os.path.join(d, "preparo"))
            p.start()
            self.addCleanup(p.stop)
        self.task = {"repo": {"name": "dw3", "kind": "local", "default_branch": "main"}, "job": {"id": 1}}
        self.rodadas = []

    def rodar(self, ok=True, porque="saiu com 2"):
        def f(repo, fonte, item, ccache, gen, log, basedir=None, fonte_sub=None, debug=False):
            self.rodadas.append(item["nome"])
            with open(os.path.join(self.data, preparo.sub_pronto(repo), gen, "saida.txt"), "w") as fh:
                fh.write(item["nome"])
            return ok, "ok" if ok else porque
        return mock.patch.object(preparo, "_rodar", side_effect=f)

    def test_prepara_uma_vez_e_reaproveita(self):
        with self.rodar():
            r = preparo.garantir(self.task, lambda _: None)
            self.assertEqual(r, {"itens": ["ghidra", "build"], "ccache": True})
            preparo.garantir(self.task, lambda _: None)
        self.assertEqual(self.rodadas, ["ghidra", "build"])
        base = os.path.join(self.data, preparo.sub_pronto("dw3"))
        self.assertEqual(open(os.path.join(base, "ghidra", "saida.txt")).read(), "ghidra")
        self.assertTrue(os.path.islink(os.path.join(base, "ghidra")))
        self.assertTrue(os.path.isdir(os.path.join(base, "ccache")))
        self.assertTrue(preparo.existe("dw3"))

    def test_muda_so_o_que_depende(self):
        with self.rodar():
            preparo.garantir(self.task, lambda _: None)
            with open(os.path.join(self.src, "tools", "a.py"), "w") as f:
                f.write("2\n")
            sh(self.src, "commit", "-qam", "tools")
            sh(self.src, "push", "-q", os.path.join(self.data, "repos", "dw3.git"), "main")
            preparo.garantir(self.task, lambda _: None)
        # O ghidra depende de tools/** e o build (sem depende) do commit: os dois refazem; a geração velha fica.
        self.assertEqual(self.rodadas, ["ghidra", "build", "ghidra", "build"])
        base = os.path.join(self.data, preparo.sub_pronto("dw3"))
        self.assertEqual(len([e for e in os.listdir(base) if e.startswith("gen-")]), 4)

    def test_ferramentas_no_lugar_da_imagem(self):
        ferr = os.path.join(self.data, "opt", "ghidra", "application.properties")
        os.makedirs(os.path.dirname(ferr))
        with open(ferr, "w") as f:
            f.write("application.version=11.4\n")
        item = {"nome": "ghidra", "depende": [], "raw": {"nome": "ghidra", "command": ["a"], "ferramentas": [os.path.join(self.data, "opt", "**", "*.properties")]}}
        fonte = self.src
        with mock.patch.dict(os.environ, {"VVBUILDER_SANDBOX_IMAGE": "vvbuilder-worker:aaa"}):
            k1 = preparo.chave(fonte, item, None)
        with mock.patch.dict(os.environ, {"VVBUILDER_SANDBOX_IMAGE": "vvbuilder-worker:bbb"}):
            self.assertEqual(preparo.chave(fonte, item, None), k1)  # a imagem nova, as mesmas ferramentas
            with open(ferr, "w") as f:
                f.write("application.version=12.0\n")
            self.assertNotEqual(preparo.chave(fonte, item, None), k1)  # o Ghidra mudou
            sem = {**item, "raw": {"nome": "ghidra", "command": ["a"]}}
            k_bbb = preparo.chave(fonte, sem, None)
        with mock.patch.dict(os.environ, {"VVBUILDER_SANDBOX_IMAGE": "vvbuilder-worker:ccc"}):
            self.assertNotEqual(preparo.chave(fonte, sem, None), k_bbb)  # sem ferramentas, a imagem conta

    def test_falha_nao_repete(self):
        logs = []
        with self.rodar(ok=False):
            self.assertEqual(preparo.garantir(self.task, logs.append)["itens"], [])
            preparo.garantir(self.task, logs.append)
        self.assertEqual(self.rodadas, ["ghidra", "build"])
        self.assertTrue(any("falhou com esta mesma chave" in l for l in logs))

    def test_falha_de_infraestrutura_tenta_de_novo_logo_e_a_do_comando_horas_depois(self):
        with self.rodar(ok=False, porque=preparo.TRANSITORIA + "saiu com 137"):
            preparo.garantir(self.task, lambda _: None)
            preparo.garantir(self.task, lambda _: None)  # dentro dos minutos: não repete
            self.assertEqual(self.rodadas, ["ghidra", "build"])
            with mock.patch.object(preparo, "RETRY_TRANSITORIA_S", 0):
                preparo.garantir(self.task, lambda _: None)
        self.assertEqual(self.rodadas, ["ghidra", "build", "ghidra", "build"])
        meta = {"erro": "saiu com 2", "em": 1000.0}
        self.assertFalse(preparo.tentar_de_novo(meta, 1000.0 + 3600))
        self.assertTrue(preparo.tentar_de_novo(meta, 1000.0 + preparo.RETRY_H * 3600))

    def test_o_que_conta_como_infraestrutura(self):
        self.assertTrue(preparo.transitoria(137, ""))
        self.assertTrue(preparo.transitoria(125, ""))
        self.assertTrue(preparo.transitoria(1, "write: No space left on device"))
        self.assertFalse(preparo.transitoria(2, "error: undefined reference"))

    def test_sem_preparar_nao_faz_nada(self):
        with open(os.path.join(self.src, "vvbuilder.json"), "w") as f:
            json.dump({"app": {"command": ["true"]}}, f)
        sh(self.src, "commit", "-qam", "sem")
        sh(self.src, "push", "-q", os.path.join(self.data, "repos", "dw3.git"), "main")
        with self.rodar():
            self.assertIsNone(preparo.garantir(self.task, lambda _: None))
        self.assertFalse(preparo.existe("dw3"))

    def test_principal_invalida_avisa(self):
        # Regressão do DW3: um bloco inválido (oraculo.ghidra) desligava preparo e oráculo só com uma linha no log.
        with open(os.path.join(self.src, "vvbuilder.json"), "w") as f:
            json.dump({**VVB, "oraculo": {"ghidra": {"projeto": ""}}}, f)
        sh(self.src, "commit", "-qam", "ruim")
        sh(self.src, "push", "-q", os.path.join(self.data, "repos", "dw3.git"), "main")
        # A seção é de uma extensão (o oráculo da ferramenta re): a validação dela recusa o bloco.
        def recusa(_v, arquivo):
            raise ValueError(f"{arquivo}: oraculo.ghidra.projeto é o nome do projeto do Ghidra")
        with self.rodar(), mock.patch.dict(extensoes.secoes, {"oraculo": recusa}):
            r = preparo.garantir(self.task, lambda _: None)
        self.assertEqual((r["itens"], r["ccache"]), ([], False))
        self.assertIn("vvbuilder.json da principal não abriu", r["erro"])

    def test_job_de_branch_antigo_confere_a_principal(self):
        # Regressão do DW3: o 313 retomado tinha o vvbuilder.json do branch dele, de antes do preparo, e não o ganhou.
        job = os.path.join(self.data, "job")
        sh(self.data, "clone", "-q", os.path.join(self.data, "repos", "dw3.git"), job)
        with open(os.path.join(job, "vvbuilder.json"), "w") as f:
            json.dump({"app": {"command": ["true"]}}, f)
        preparo._conferido.pop("dw3", None)
        with mock.patch.object(preparo, "steps_workdir", return_value=job):
            self.assertTrue(preparo.conferir(self.task))
            self.assertFalse(preparo.conferir(self.task))  # conferida agora: a próxima espera CONFERIR_S
        sh(job, "rev-parse", "refs/vvbuilder/principal")

    def test_declarado(self):
        self.assertTrue(preparo.declarado(self.src))
        self.assertFalse(preparo.declarado(os.path.join(self.data, "nada")))

    def test_montagens_do_sandbox(self):
        with self.rodar():
            preparo.garantir(self.task, lambda _: None)
        with mock.patch.object(sandbox, "VOLUME", ""), mock.patch.object(sandbox, "DATA_HOST", "/host"), \
                mock.patch.object(sandbox.entrada, "pasta_repo", return_value=None):
            args = " ".join(sandbox._mount_args(9, "dw3"))
        self.assertIn("src=/host/preparo/dw3/pronto,dst=/preparo,readonly", args)
        self.assertIn("src=/host/preparo/dw3/ccache-agentes,dst=/ccache", args)
        self.assertIn("src=/host/work/job-9/.build-cache,dst=/build-cache", args)  # gravável, o mesmo caminho em todo job

    def test_semear_copia_a_saida_para_o_build_cache_do_job(self):
        vvb = {**VVB, "preparar": [{**VVB["preparar"][1], "semear": True}]}
        with open(os.path.join(self.src, "vvbuilder.json"), "w") as f:
            json.dump(vvb, f)
        sh(self.src, "commit", "-qam", "semear")
        sh(self.src, "push", "-q", os.path.join(self.data, "repos", "dw3.git"), "main")
        logs = []
        with self.rodar(), mock.patch.object(sandbox, "DATA", self.data):
            r = preparo.garantir(self.task, logs.append)
            self.assertEqual(r["semear"], ["build"])
            self.assertEqual(preparo.semear(self.task, r, logs.append), ["build"])
            copia = os.path.join(sandbox.build_cache_dir(1), "build", "saida.txt")
            self.assertEqual(open(copia).read(), "build")
            with open(copia, "w") as f:
                f.write("do job")
            # Já semeado: a cópia é do job (a build dele a atualiza), não volta a ser copiada.
            self.assertEqual(preparo.semear(self.task, r, logs.append), [])
            self.assertEqual(open(copia).read(), "do job")
        self.assertTrue(any("semeado" in l for l in logs))
        self.assertEqual(preparo.semear(self.task, {"itens": ["build"]}, logs.append), [])  # sem semear, nada


class SemBloquear(unittest.TestCase):
    """ "bloqueia": false: a chave nova roda em segundo plano e o passo segue com a geração anterior (pedido do DW3: o
    evidence esperou 20 min o build-recomp de uma chave nova)."""

    rodar = Preparo.rodar

    def setUp(self):
        Preparo.setUp(self)
        vvb = {"app": {"command": ["true"]}, "preparar": [{"nome": "build", "command": ["make"], "bloqueia": False}]}
        with open(os.path.join(self.src, "vvbuilder.json"), "w") as f:
            json.dump(vvb, f)
        self.commit("bloqueia false")
        self.liberar = __import__("threading").Event()
        self.fontes = []

    def commit(self, msg):
        sh(self.src, "add", "-A")
        sh(self.src, "commit", "-qm", msg)
        sh(self.src, "push", "-q", os.path.join(self.data, "repos", "dw3.git"), "main")

    def rodar_lento(self):
        def f(repo, fonte, item, ccache, gen, log, basedir=None, fonte_sub=None, debug=False):
            self.fontes.append(fonte_sub)
            self.assertTrue(self.liberar.wait(10))
            with open(os.path.join(self.data, preparo.sub_pronto(repo), gen, "saida.txt"), "w") as fh:
                fh.write(gen)
            return True, "ok"
        return mock.patch.object(preparo, "_rodar", side_effect=f)

    def esperar_fundo(self):
        for t in [t for t in __import__("threading").enumerate() if t.name.startswith("preparo-")]:
            t.join(10)

    def test_passo_segue_sem_esperar_e_usa_o_novo_depois(self):
        logs = []
        with self.rodar_lento():
            r = preparo.garantir(self.task, logs.append)  # nada pronto ainda: segue sem ele
            self.assertEqual(r["itens"], [])
            self.assertTrue(any("segundo plano" in l and "sem ele" in l for l in logs))
            # Outro passo com o primeiro ainda rodando: não começa outro.
            preparo.garantir(self.task, logs.append)
            self.assertTrue(any("já está em segundo plano" in l for l in logs))
            self.liberar.set()
            self.esperar_fundo()
        self.assertEqual(len(self.fontes), 1)
        self.assertTrue(self.fontes[0].endswith("fundo-build"))  # uma cópia da principal, não a fonte
        self.assertEqual(preparo._fundo, {})
        self.assertFalse(os.path.exists(os.path.join(self.data, self.fontes[0])))
        base = os.path.join(self.data, preparo.sub_pronto("dw3"))
        primeira = os.readlink(os.path.join(base, "build"))
        # Chave nova: o passo usa a geração anterior enquanto a nova roda.
        with open(os.path.join(self.src, "x.c"), "w") as f:
            f.write("int x;\n")
        self.commit("x")
        self.liberar.clear()
        with self.rodar_lento():
            r = preparo.garantir(self.task, logs.append)
            self.assertEqual(r["itens"], ["build"])
            self.assertEqual(os.readlink(os.path.join(base, "build")), primeira)
            self.liberar.set()
            self.esperar_fundo()
        self.assertNotEqual(os.readlink(os.path.join(base, "build")), primeira)
        with self.rodar():
            self.assertEqual(preparo.garantir(self.task, logs.append)["itens"], ["build"])
        self.assertEqual(self.rodadas, [])  # a chave nova já está pronta

    def test_bloqueia_nao_muda_a_chave(self):
        item = {"nome": "b", "depende": ["tools/**"], "raw": {"nome": "b", "command": ["make"], "depende": ["tools/**"]}}
        sem = {**item, "raw": {**item["raw"], "bloqueia": False}}
        self.assertEqual(preparo.chave(self.src, item, None), preparo.chave(self.src, sem, None))


class Conteiner(unittest.TestCase):
    def test_sem_rede_fonte_e_saida(self):
        item = manifest.load.__globals__["Step"](["analisar", "--tudo"], {"X": "1"}, 60)
        visto = {}

        def run(cmd, **kw):
            visto["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, 0, "feito\n", "")
        with mock.patch.object(sandbox, "VOLUME", ""), mock.patch.object(sandbox, "DATA_HOST", "/host"), \
                mock.patch.object(sandbox, "docker"), mock.patch.object(preparo.subprocess, "run", side_effect=run), \
                mock.patch.object(preparo.entrada, "pasta_repo", return_value="/data/entrada/dw3"), \
                mock.patch.object(preparo.shutil, "which", return_value="/usr/bin/ccache"):
            ok, _ = preparo._rodar("dw3", "/f", {"nome": "ghidra", "step": item}, True, "gen-1", lambda _: None)
        cmd = " ".join(visto["cmd"])
        self.assertTrue(ok)
        self.assertIn("--network none", cmd)
        self.assertIn("src=/host/preparo/dw3/fonte,dst=/fonte", cmd)
        self.assertIn("src=/host/preparo/dw3/pronto/gen-1,dst=/saida", cmd)
        self.assertIn("src=/host/preparo/dw3/pronto/gen-1,dst=/build-cache/ghidra", cmd)  # o caminho fixo do job
        self.assertIn("src=/host/preparo/dw3/pronto,dst=/preparo,readonly", cmd)
        self.assertIn("dst=/entrada,readonly", cmd)
        self.assertIn("CCACHE_REMOTE_STORAGE=file:/ccache-preparo", cmd)
        self.assertTrue(cmd.endswith("analisar --tudo"))


class Ambiente(unittest.TestCase):
    def test_gates_so_leem_o_da_principal(self):
        with mock.patch.object(preparo.shutil, "which", return_value="/usr/bin/ccache"):
            g = preparo.ambiente_do_passo("gates", {"ccache": True}, "/data/work/job-1/repo")
            c = preparo.ambiente_do_passo("code", {"ccache": True}, "/data/work/job-1/repo")
        self.assertEqual(g["CCACHE_REMOTE_ONLY"], "true")
        self.assertEqual(g["CCACHE_REMOTE_STORAGE"], "file:/preparo/ccache|read-only")
        self.assertNotEqual(g["CCACHE_DIR"], "/ccache")
        self.assertEqual(c["CCACHE_DIR"], "/ccache")
        self.assertNotIn("CCACHE_REMOTE_ONLY", c)
        # A pasta do job e a fonte do preparo têm caminhos diferentes: o diretório não entra na chave.
        self.assertEqual((g["CCACHE_NOHASHDIR"], c["CCACHE_NOHASHDIR"]), ("true", "true"))
        with mock.patch.object(preparo.shutil, "which", return_value="/usr/bin/ccache"):
            self.assertEqual(preparo.ambiente_preparo({"step": mock.Mock(env={})}, True)["CCACHE_NOHASHDIR"], "true")
        self.assertEqual(preparo.ambiente_do_passo("code", {"ccache": False}, "/x"), {})


class Manifesto(unittest.TestCase):
    def carregar(self, data):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "vvbuilder.json"), "w") as f:
                json.dump(data, f)
            return manifest.load(d)

    def test_valida(self):
        m = self.carregar(VVB)
        self.assertEqual([p["nome"] for p in m.preparar], ["ghidra", "build"])
        self.assertEqual(m.preparar[0]["step"].timeout, 3600)
        self.assertTrue(m.ccache)
        for bom in (True, "/build-cache/b"):
            self.assertTrue(self.carregar({"app": {"command": ["true"]}, "preparar": [{"nome": "b", "command": ["x"], "semear": bom}]}).preparar[0]["semear"])
        for ruim in ([{"nome": "ccache", "command": ["x"]}], [{"nome": "A", "command": ["x"]}],
                     [{"nome": "a", "command": ["x"], "depende": ["../x"]}], {"nome": "a"},
                     [{"nome": "a", "command": ["x"], "bloqueia": "não"}],
                     [{"nome": "a", "command": ["x"], "semear": "/outro"}]):
            with self.assertRaises(manifest.ManifestError):
                self.carregar({"app": {"command": ["true"]}, "preparar": ruim})


class BaseDir(unittest.TestCase):
    def test_basedir_do_vvbuilder_json_vale_nas_tres_pontas(self):
        load = manifest.load
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "vvbuilder.json"), "w") as f:
                json.dump({"app": {"command": ["true"]}, "ccache": {"basedir": "/build-cache"}}, f)
            m = load(d)
            self.assertEqual((m.ccache, m.ccache_basedir), (True, "/build-cache"))
            for ruim in ({"basedir": "/"}, {"basedir": "relativo"}, {"basedir": "/a/../b"}, {"outra": 1}, "sim"):
                with open(os.path.join(d, "vvbuilder.json"), "w") as f:
                    json.dump({"app": {"command": ["true"]}, "ccache": ruim}, f)
                with self.assertRaises(manifest.ManifestError, msg=str(ruim)):
                    load(d)
        with mock.patch.object(preparo.shutil, "which", return_value="/usr/bin/ccache"):
            self.assertEqual(preparo.ambiente_preparo({"step": mock.Mock(env={})}, True, "/")["CCACHE_BASEDIR"], "/")
            self.assertEqual(preparo.ambiente_preparo({"step": mock.Mock(env={})}, True)["CCACHE_BASEDIR"], "/fonte")
            g = preparo.ambiente_do_passo("gates", {"ccache": True, "ccache_basedir": "/"}, "/data/work/job-1/repo")
            p = preparo.ambiente_do_passo("gates", {"ccache": True}, "/data/work/job-1/repo")
        self.assertEqual((g["CCACHE_BASEDIR"], p["CCACHE_BASEDIR"]), ("/", "/data/work/job-1/repo"))

    def test_estatistica_dos_gates(self):
        saida = "cache_miss\t3\ndirect_cache_hit\t8\npreprocessed_cache_hit\t1\nremote_storage_hit\t9\nstats_updated_timestamp\t1\n"
        with mock.patch.dict(os.environ, {"CCACHE_DIR": "/tmp/cc"}), mock.patch.object(preparo.shutil, "which", return_value="/usr/bin/ccache"), \
                mock.patch.object(preparo.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, saida, "")):
            self.assertEqual(preparo.estatistica_ccache(), {"acertos": 9, "faltas": 3, "remoto": 9, "taxa": 0.75})
        with mock.patch.dict(os.environ, {"CCACHE_DIR": "/tmp/cc"}), mock.patch.object(preparo.shutil, "which", return_value="/usr/bin/ccache"), \
                mock.patch.object(preparo.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "cache_miss\t0\n", "")):
            self.assertIsNone(preparo.estatistica_ccache())  # sem compilação, nada a dizer


class ChaveDoCcache(unittest.TestCase):
    """DW3, 04/11: o mesmo comando no preparo e nos gates e 3 a 4% de acerto. O que o ccache põe na chave e muda entre os
    sandboxes (o locale) fica de fora nas duas pontas, com a mesma lista."""

    def test_sloppiness_igual_nas_duas_pontas(self):
        with mock.patch.object(preparo.shutil, "which", return_value="/usr/bin/ccache"):
            p = preparo.ambiente_preparo({"step": mock.Mock(env={})}, True, "/build-cache")
            g = preparo.ambiente_do_passo("gates", {"ccache": True, "ccache_basedir": "/build-cache"}, "/data/work/job-1/repo")
            c = preparo.ambiente_do_passo("code", {"ccache": True, "ccache_basedir": "/build-cache"}, "/data/work/job-1/repo")
        self.assertEqual(p["CCACHE_SLOPPINESS"], g["CCACHE_SLOPPINESS"])
        self.assertEqual(p["CCACHE_SLOPPINESS"], c["CCACHE_SLOPPINESS"])
        self.assertIn("locale", p["CCACHE_SLOPPINESS"])
        self.assertNotIn("CCACHE_DEBUG", p)
        self.assertNotIn("CCACHE_DEBUG", g)

    def test_debug_nas_duas_pontas_pelo_manifesto(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "vvbuilder.json"), "w") as f:
                json.dump({"app": {"command": ["true"]}, "ccache": {"basedir": "/build-cache", "debug": True}}, f)
            self.assertTrue(manifest.load(d).ccache_debug)
            with open(os.path.join(d, "vvbuilder.json"), "w") as f:
                json.dump({"app": {"command": ["true"]}, "ccache": {"debug": "sim"}}, f)
            with self.assertRaises(manifest.ManifestError):
                manifest.load(d)
        with mock.patch.object(preparo.shutil, "which", return_value="/usr/bin/ccache"), \
                mock.patch.dict(os.environ, {"TMPDIR": "/job/.tmp"}):
            p = preparo.ambiente_preparo({"step": mock.Mock(env={})}, True, "/build-cache", debug=True)
            g = preparo.ambiente_do_passo("gates", {"ccache": True, "ccache_debug": True}, "/r")
        self.assertEqual((p["CCACHE_DEBUG"], p["CCACHE_DEBUGDIR"]), ("true", "/saida/.ccache-debug"))
        self.assertEqual((g["CCACHE_DEBUG"], g["CCACHE_DEBUGDIR"]), ("true", "/job/.tmp/ccache-debug"))

    @unittest.skipUnless(preparo.shutil.which("ccache") and preparo.shutil.which("gcc"), "sem ccache ou gcc")
    def test_gates_acertam_o_que_o_preparo_gravou_com_outro_locale(self):
        with tempfile.TemporaryDirectory() as d:
            fonte = os.path.join(d, "build-cache")
            os.makedirs(fonte)
            with open(os.path.join(fonte, "a.c"), "w") as f:
                f.write("int f(void) { return 1; }\n")
            loja = os.path.join(d, "loja")

            def compila(env, cc_dir):
                base = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **env, "CCACHE_DIR": cc_dir,
                        "CCACHE_REMOTE_STORAGE": f"file:{loja}", "CCACHE_BASEDIR": fonte, "CCACHE_CONFIGPATH": os.devnull}
                subprocess.run(["ccache", "gcc", "-c", "a.c", "-o", "a.o"], cwd=fonte, env=base, check=True, capture_output=True)
                r = subprocess.run(["ccache", "--print-stats"], env=base, capture_output=True, text=True)
                return {k: int(v) for k, _, v in (l.partition("\t") for l in r.stdout.splitlines()) if v.strip().isdigit()}
            with mock.patch.object(preparo.shutil, "which", return_value="/usr/bin/ccache"):
                p = preparo.ambiente_preparo({"step": mock.Mock(env={})}, True, fonte)
                g = preparo.ambiente_do_passo("gates", {"ccache": True, "ccache_basedir": fonte}, fonte)
            chaves = ("CCACHE_REMOTE_ONLY", "CCACHE_NOHASHDIR", "CCACHE_SLOPPINESS")
            compila({**{k: p[k] for k in chaves}, "LANG": "C"}, os.path.join(d, "cc-preparo"))
            v = compila({**{k: g[k] for k in chaves}, "LANG": "C.UTF-8"}, os.path.join(d, "cc-gates"))
            self.assertEqual(v.get("direct_cache_hit", 0) + v.get("preprocessed_cache_hit", 0), 1)


if __name__ == "__main__":
    unittest.main()

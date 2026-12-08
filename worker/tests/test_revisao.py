"""O que o worker prepara para o Revisor (revisao.py): a checagem mecânica de escopo e de artefatos, que barra sem
rodar o agente, e a conferência visual com os quadros da evidência.

    cd worker && python3 -m unittest discover tests
"""

import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import revisao, steps, visao

ENV = {**os.environ, **steps.GIT_ENV}
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True, env=ENV).stdout


def escreve(repo, nome, conteudo, modo="w"):
    os.makedirs(os.path.dirname(os.path.join(repo, nome)) or repo, exist_ok=True)
    with open(os.path.join(repo, nome), modo) as f:
        f.write(conteudo)


class Mecanico(unittest.TestCase):
    def test_fora_do_escopo_e_artefato_regravado(self):
        achados = revisao.mecanico(["src/m2/ram.py", "tests/test_skeleton.py", "evidencias/recomp.json"],
                                   ["src/m2/*", "evidencias/*"], ["evidencias/*.json"])
        self.assertEqual([a["mecanico"] for a in achados], ["escopo", "artefatos"])
        self.assertIn("tests/test_skeleton.py", achados[0]["texto"])
        self.assertTrue(all(a["gravidade"] == "bloqueante" for a in achados))

    def test_sem_configuracao_nada(self):
        self.assertEqual(revisao.mecanico(["qualquer.py"], [], []), [])

    def test_o_que_o_item_produz_tem_de_existir(self):
        achados = revisao.mecanico(["roteiro.md"], [], [], ["prototipo/*"])
        self.assertEqual([a["mecanico"] for a in achados], ["produz"])
        self.assertIn("prototipo/*", achados[0]["texto"])
        existentes = "roteiro.md\nprototipo/index.html\npesquisa/fatos.md\n"
        g = lambda args, cwd: existentes
        self.assertEqual(revisao.nao_produzidos("/r", ["prototipo/*", "roteiro.md", "pesquisa/", "docs/*.md"], g), ["docs/*.md"])
        self.assertEqual(revisao.nao_produzidos("/r", [], g), [])


class NoRepositorio(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = self.tmp.name
        git("init", "-q", "-b", "main", cwd=self.repo)
        escreve(self.repo, "vvbuilder.json", json.dumps({"artefatos": ["evidencias/*.json"]}))
        escreve(self.repo, "src/m2/ram.py", "a\n")
        git("add", "-A", cwd=self.repo)
        git("commit", "-qm", "base", cwd=self.repo)
        self.base = git("rev-parse", "HEAD", cwd=self.repo).strip()
        self.logs = []

    def g(self, args, cwd):
        return git(*args, cwd=cwd)

    def test_checar_barra_o_artefato_e_deixa_o_resto(self):
        escreve(self.repo, "src/m2/ram.py", "b\n")
        git("add", "-A", cwd=self.repo)
        self.assertIsNone(revisao.checar(self.repo, self.base, {"escopo": ["src/*"]}, self.g, self.logs.append))
        escreve(self.repo, "evidencias/recomp.json", "{}")
        git("add", "-A", cwd=self.repo)
        r = revisao.checar(self.repo, self.base, {}, self.g, self.logs.append)
        self.assertEqual((r["veredito"], r["mecanico"], r["achados"][0]["mecanico"]), ("mudar", True, "artefatos"))

    def test_sha256_que_o_canal_grava_nao_conta_como_artefato_regravado(self):
        # Job 704 do DW3 (26/11): o canal (canal.publicar) grava o sha256 ao lado do caminho da mídia no JSON de evidência
        # a cada gate; a checagem mecânica barrava isso como mudança do agente, e o Fixer não tinha como voltar.
        citacao = {"evidencias": {"gif": "evidencias/midia/recomp-campo.gif", "midia_versionada": False}, "frames": 9}
        escreve(self.repo, "evidencias/recomp.json", json.dumps(citacao))
        git("add", "-A", cwd=self.repo)
        git("commit", "-qm", "evidencia", cwd=self.repo)
        base = git("rev-parse", "HEAD", cwd=self.repo).strip()
        so_canal = json.loads(json.dumps(citacao))
        so_canal["evidencias"]["sha256"] = "9b08" * 16
        escreve(self.repo, "evidencias/recomp.json", json.dumps(so_canal, indent=2))
        git("add", "-A", cwd=self.repo)
        self.assertIsNone(revisao.checar(self.repo, base, {}, self.g, self.logs.append))
        # O agente mudar o resto do artefato continua barrado, com ou sem o sha256 do canal.
        so_canal["frames"] = 10
        escreve(self.repo, "evidencias/recomp.json", json.dumps(so_canal))
        git("add", "-A", cwd=self.repo)
        r = revisao.checar(self.repo, base, {}, self.g, self.logs.append)
        self.assertEqual(r["achados"][0]["mecanico"], "artefatos")

    def test_sha256_fora_de_citacao_de_midia_conta(self):
        # Um "sha256" que não está ao lado de um caminho de evidencias/midia/ não é do canal: mudar é mudar o artefato.
        escreve(self.repo, "evidencias/recomp.json", json.dumps({"binario": {"arquivo": "build/dw3", "sha256": "aa"}}))
        git("add", "-A", cwd=self.repo)
        git("commit", "-qm", "evidencia", cwd=self.repo)
        base = git("rev-parse", "HEAD", cwd=self.repo).strip()
        escreve(self.repo, "evidencias/recomp.json", json.dumps({"binario": {"arquivo": "build/dw3", "sha256": "bb"}}))
        git("add", "-A", cwd=self.repo)
        r = revisao.checar(self.repo, base, {}, self.g, self.logs.append)
        self.assertEqual(r["achados"][0]["mecanico"], "artefatos")

    def test_critique_barrado_nao_chama_o_agente(self):
        escreve(self.repo, "evidencias/recomp.json", "{}")
        task = {"step": "critique", "job": {"id": 9, "agent": "opencode", "issue": "i"}, "repo": {"default_branch": "main"},
                "prompt": "{{diff}}{{visual}}{{foco}}"}
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "base_do_item", return_value=self.base), \
                mock.patch.object(steps, "_revisar") as agente, mock.patch.object(steps, "audit"):
            r = steps.step_critique(task, self.logs.append)
        agente.assert_not_called()
        self.assertEqual((r["veredito"], r["mecanico"]), ("mudar", True))

    def test_segunda_revisao_le_so_o_que_mudou(self):
        escreve(self.repo, "vvbuilder.json", "{}")
        escreve(self.repo, "src/m2/ram.py", "b\n")
        task = {"step": "critique", "job": {"id": 9, "agent": "opencode", "issue": "i"}, "repo": {"default_branch": "main"},
                "prompt": "{{diff}}{{visual}}{{foco}}", "reviewer": {"agent": "opencode"}}
        vistos = []

        def revisar(agent, who, t, prompt, *a, **k):
            vistos.append(prompt)
            return {"veredito": "aprovar", "resumo": "", "achados": []}
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "base_do_item", return_value=self.base), \
                mock.patch.object(steps, "_revisar", side_effect=revisar), mock.patch.object(steps, "audit"):
            r1 = steps.step_critique(task, self.logs.append)
            escreve(self.repo, "src/m2/novo.py", "fix\n")
            steps.step_critique({**task, "arvore_anterior": r1["arvore"]}, self.logs.append)
        self.assertIn("ram.py", vistos[0])
        # O diff diz de onde sai (o ponto comum com a principal), para o Revisor não comparar com a ponta da origin/main.
        self.assertIn(f"git diff --cached {self.base[:12]}", vistos[0])
        self.assertIn("Não compare com a ponta da origin/main", vistos[0])
        self.assertIn("novo.py", vistos[1])
        self.assertNotIn("+b", vistos[1])
        self.assertIn("Só o que mudou", vistos[1])

    def test_visual_lista_os_quadros_da_midia(self):
        escreve(self.repo, "evidencias/midia/cena.png", PNG, "wb")
        with mock.patch.object(revisao.shutil, "which", return_value=None):
            bloco = revisao.visual(self.repo, self.base, {"criterio": "o boss aparece"}, self.g, self.logs.append)
        self.assertIn("Conferência visual (obrigatória)", bloco)
        self.assertIn(".vvbuilder/revisor-quadros/evidencias_midia_cena.png", bloco)
        self.assertTrue(os.path.isfile(os.path.join(self.repo, ".vvbuilder/revisor-quadros/evidencias_midia_cena.png")))

    def test_visual_acusa_midia_duplicada(self):
        # DW3, job 431: o m7-invocacao.gif era cópia byte a byte do m7-campo.gif.
        escreve(self.repo, "evidencias/midia/a.png", PNG, "wb")
        escreve(self.repo, "evidencias/midia/b.png", PNG, "wb")
        with mock.patch.object(revisao.shutil, "which", return_value=None):
            bloco = revisao.visual(self.repo, self.base, {"criterio": "o boss aparece"}, self.g, self.logs.append)
        self.assertIn("idênticos byte a byte", bloco)
        c = revisao.conferencia(bloco, 1, self.repo)
        self.assertEqual((c["visual_arquivos"], len(c["visual_duplicados"][0])), (2, 2))

    def test_critique_conta_os_quadros_que_o_revisor_abriu(self):
        # A conferência visual que falha fechada (orquestrador graph.visual_inconclusiva) precisa saber se o Revisor
        # chamou o MCP visao: o "bate" sem nenhuma chamada é um Revisor que não viu.
        escreve(self.repo, "evidencias/midia/cena.png", PNG, "wb")
        task = {"step": "critique", "job": {"id": 9, "agent": "opencode", "issue": "i"}, "repo": {"default_branch": "main"},
                "prompt": "{{diff}}{{visual}}{{foco}}", "reviewer": {"agent": "opencode"}, "criterio": "o boss aparece"}
        visual = {"imagem_mostra": "o boss", "criterio_pede": "o boss", "bate": True}

        def revisar(chamadas):
            def f(*a, **k):
                for _ in range(chamadas):
                    visao.atender(9, b"{}", None)  # o PNG vazio é recusado, mas a chamada conta
                return {"veredito": "aprovar", "resumo": "", "achados": [], "criterio_provado": True, "visual": visual}
            return f
        for chamadas in (0, 2):
            visao.configurar(9, None, 10)
            with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "base_do_item", return_value=self.base), \
                    mock.patch.object(revisao.shutil, "which", return_value=None), \
                    mock.patch.object(steps, "_revisar", side_effect=revisar(chamadas)), mock.patch.object(steps, "audit"):
                r = steps.step_critique(task, self.logs.append)
            self.assertEqual((r["visual_exigido"], r["visual_quadros"], r["visual_vistos"]), (True, True, chamadas))

    def test_critique_sem_tela_nao_diz_nada_da_conferencia(self):
        self.assertEqual(revisao.conferencia("", 3), {})
        self.assertEqual(revisao.conferencia("## Conferência visual\n\nsem imagem", 0),
                         {"visual_exigido": True, "visual_quadros": False, "visual_vistos": 0})

    def test_midia_de_outros_itens_fica_de_fora(self):
        # A da principal que não mudou e a de antes da pasta do job são de outros itens (job #320 do DW3).
        escreve(self.repo, "evidencias/midia/item19.png", PNG, "wb")
        git("add", "-f", "evidencias/midia/item19.png", cwd=self.repo)
        git("commit", "-qm", "midia do 19", cwd=self.repo)
        base = git("rev-parse", "HEAD", cwd=self.repo).strip()
        escreve(self.repo, "evidencias/midia/velha.png", PNG, "wb")
        os.utime(os.path.join(self.repo, "evidencias/midia/velha.png"), (1, 1))
        self.assertEqual(revisao.visual(self.repo, base, {"criterio": "a RAM em 0x80 vale 3"}, self.g, self.logs.append), "")
        escreve(self.repo, "evidencias/midia/item20.png", PNG, "wb")
        with mock.patch.object(revisao.shutil, "which", return_value=None):
            bloco = revisao.visual(self.repo, base, {"criterio": "a RAM em 0x80 vale 3"}, self.g, self.logs.append)
        self.assertIn("item20.png", bloco)
        self.assertNotIn("item19", bloco)
        self.assertNotIn("velha", bloco)

    def test_midia_citada_pelo_json_de_evidencia_do_item_vem_sozinha(self):
        # Job #401 do DW3: os gates regravaram a mídia de todos os itens depois do clone; o m8.json do diff cita só a dele.
        for n in ("app-janela.png", "m8-oferta.png", "m8-troca.png"):
            escreve(self.repo, f"evidencias/midia/{n}", PNG, "wb")
        escreve(self.repo, "evidencias/m8.json", json.dumps({"midia": {"arquivo": "evidencias/midia/m8-troca.png", "quadros": [1, 2]},
                                                              "outro": ["../fora.png", "evidencias/midia/nao-existe.png"]}))
        git("add", "evidencias/m8.json", cwd=self.repo)
        with mock.patch.object(revisao.shutil, "which", return_value=None):
            bloco = revisao.visual(self.repo, self.base, {"criterio": "a troca aparece"}, self.g, self.logs.append)
        self.assertIn("m8-troca.png", bloco)
        self.assertNotIn("app-janela", bloco)
        self.assertNotIn("m8-oferta", bloco)
        self.assertIn(os.path.join(self.repo, ".vvbuilder/revisor-quadros/"), bloco)

    def test_criterio_de_tela_sem_imagem_avisa_e_sem_tela_nada(self):
        aviso = revisao.visual(self.repo, self.base, {"criterio": "o sprite aparece na tela"}, self.g, self.logs.append)
        self.assertIn("não tem imagem", aviso)
        self.assertEqual(revisao.visual(self.repo, self.base, {"criterio": "a RAM em 0x80 vale 3"}, self.g, self.logs.append), "")


if __name__ == "__main__":
    unittest.main()

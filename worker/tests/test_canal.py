"""Os anexos do canal do lado do worker (canal.py): a mídia citada na evidência sobe com o sha256 gravado no JSON, e
volta para o mesmo caminho numa pasta limpa; o que o canal não tem vira aviso.

    cd worker && python3 -m unittest tests.test_canal
"""

import hashlib
import json
import os
import tempfile
import unittest

from vvbuilder_worker import canal

GIF = b"GIF89a" + b"\x00" * 40


def grava(repo, rel, conteudo):
    caminho = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    with open(caminho, "wb" if isinstance(conteudo, bytes) else "w") as f:
        f.write(conteudo)


class Canal(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.repo = self.dir.name
        self.guardados: dict[str, bytes] = {}
        self.logs: list[str] = []
        canal._no_canal.clear()

    def tearDown(self):
        self.dir.cleanup()

    def subir(self, nome, conteudo):
        sha = hashlib.sha256(conteudo).hexdigest()
        self.guardados[sha] = conteudo
        return sha

    def evidencia(self, **extra):
        grava(self.repo, "evidencias/midia/m6.gif", GIF)
        grava(self.repo, "evidencias/m6.json", json.dumps({"item": 70, "midia": {"arquivo": "evidencias/midia/m6.gif", "quadros": 3, **extra}}))

    def ler(self):
        with open(os.path.join(self.repo, "evidencias/m6.json")) as f:
            return json.load(f)

    def test_publicar_grava_o_sha_no_json(self):
        self.evidencia()
        feitos = canal.publicar(self.repo, self.subir, self.logs.append)
        sha = hashlib.sha256(GIF).hexdigest()
        self.assertEqual(feitos, {"evidencias/midia/m6.gif": sha})
        self.assertEqual(self.ler()["midia"], {"arquivo": "evidencias/midia/m6.gif", "quadros": 3, "sha256": sha})

    def test_json_igual_ao_do_commit_nao_ganha_o_sha(self):
        # Job 704 do DW3 (26/11): o JSON já versionado e não mudado pelo agente não é regravado; a mídia sobe mesmo assim.
        self.evidencia()
        with open(os.path.join(self.repo, "evidencias/m6.json")) as f:
            commit = f.read()
        feitos = canal.publicar(self.repo, self.subir, self.logs.append, lambda rel: commit if rel == "evidencias/m6.json" else None)
        self.assertEqual(feitos, {})
        self.assertNotIn("sha256", self.ler()["midia"])
        self.assertIn(hashlib.sha256(GIF).hexdigest(), self.guardados)

    def test_json_mudado_pelo_agente_ganha_o_sha(self):
        self.evidencia()
        antigo = json.dumps({"item": 70, "midia": {"arquivo": "evidencias/midia/m6.gif", "quadros": 2}})
        canal.publicar(self.repo, self.subir, self.logs.append, lambda rel: antigo)
        self.assertEqual(self.ler()["midia"]["sha256"], hashlib.sha256(GIF).hexdigest())

    def test_publicar_de_novo_nao_sobe(self):
        self.evidencia()
        canal.publicar(self.repo, self.subir, self.logs.append)
        self.guardados.clear()
        self.assertEqual(canal.publicar(self.repo, self.subir, self.logs.append), {})
        self.assertEqual(self.guardados, {})

    def test_midia_com_sha_de_antes_do_canal_sobe_uma_vez(self):
        """Job 704 do DW3: o JSON já tinha o sha256 certo, então nada subia, e cada passo noutra pasta avisava."""
        sha = hashlib.sha256(GIF).hexdigest()
        self.evidencia(sha256=sha)
        self.assertEqual(canal.materializar(self.repo, lambda s: None, self.logs.append, self.subir), [])
        self.assertEqual(list(self.guardados), [sha])
        self.guardados.clear()
        canal.materializar(self.repo, lambda s: None, self.logs.append, self.subir)
        canal.publicar(self.repo, self.subir, self.logs.append)
        self.assertEqual(self.guardados, {})
        os.remove(os.path.join(self.repo, "evidencias/midia/m6.gif"))
        self.assertEqual(canal.materializar(self.repo, {sha: GIF}.get, self.logs.append, self.subir), [])

    def test_publicar_sobe_a_midia_que_ja_tinha_o_sha(self):
        sha = hashlib.sha256(GIF).hexdigest()
        self.evidencia(sha256=sha)
        self.assertEqual(canal.publicar(self.repo, self.subir, self.logs.append), {})
        self.assertEqual(list(self.guardados), [sha])

    def test_objeto_com_duas_midias_nao_e_citacao(self):
        grava(self.repo, "evidencias/midia/a.gif", GIF)
        grava(self.repo, "evidencias/midia/b.gif", GIF + b"b")
        grava(self.repo, "evidencias/x.json", json.dumps({"antes": "evidencias/midia/a.gif", "depois": "evidencias/midia/b.gif"}))
        self.assertEqual(canal.publicar(self.repo, self.subir, self.logs.append), {})

    def test_materializar_em_pasta_limpa(self):
        self.evidencia()
        canal.publicar(self.repo, self.subir, self.logs.append)
        os.remove(os.path.join(self.repo, "evidencias/midia/m6.gif"))
        avisos = canal.materializar(self.repo, self.guardados.get, self.logs.append)
        self.assertEqual(avisos, [])
        with open(os.path.join(self.repo, "evidencias/midia/m6.gif"), "rb") as f:
            self.assertEqual(f.read(), GIF)

    def test_arquivo_diferente_e_trocado_pelo_citado(self):
        self.evidencia()
        canal.publicar(self.repo, self.subir, self.logs.append)
        grava(self.repo, "evidencias/midia/m6.gif", b"GIF89a outro")
        canal.materializar(self.repo, self.guardados.get, self.logs.append)
        with open(os.path.join(self.repo, "evidencias/midia/m6.gif"), "rb") as f:
            self.assertEqual(f.read(), GIF)

    def test_anexo_ausente_vira_aviso(self):
        grava(self.repo, "evidencias/m6.json", json.dumps({"midia": {"arquivo": "evidencias/midia/m6.gif", "sha256": "ab" * 32}}))
        avisos = canal.materializar(self.repo, lambda sha: None, self.logs.append)
        self.assertEqual(len(avisos), 1)
        self.assertIn("não está no canal", avisos[0])

    def test_conteudo_que_nao_confere_nao_e_gravado(self):
        grava(self.repo, "evidencias/m6.json", json.dumps({"midia": {"arquivo": "evidencias/midia/m6.gif", "sha256": "ab" * 32}}))
        avisos = canal.materializar(self.repo, lambda sha: GIF, self.logs.append)
        self.assertIn("outro conteúdo", avisos[0])
        self.assertFalse(os.path.exists(os.path.join(self.repo, "evidencias/midia/m6.gif")))

    def test_caminho_para_fora_nao_e_citacao(self):
        grava(self.repo, "evidencias/m6.json", json.dumps({"midia": {"arquivo": "evidencias/midia/../../x.gif", "sha256": "ab" * 32}}))
        self.assertEqual(canal.materializar(self.repo, lambda sha: GIF, self.logs.append), [])

    def test_pasta_de_midia_link_para_fora_nao_recebe(self):
        fora = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(fora))
        os.makedirs(os.path.join(self.repo, "evidencias"))
        os.symlink(fora, os.path.join(self.repo, "evidencias/midia"))
        sha = hashlib.sha256(GIF).hexdigest()
        grava(self.repo, "evidencias/m6.json", json.dumps({"midia": {"arquivo": "evidencias/midia/m6.gif", "sha256": sha}}))
        avisos = canal.materializar(self.repo, lambda s: GIF, self.logs.append)
        self.assertIn("fora da pasta", avisos[0])
        self.assertEqual(os.listdir(fora), [])

    def test_sem_evidencias(self):
        self.assertEqual(canal.materializar(self.repo, lambda s: None, self.logs.append), [])
        self.assertEqual(canal.publicar(self.repo, self.subir, self.logs.append), {})


if __name__ == "__main__":
    unittest.main()

"""O caderno do item de projeto (caderno.py): passa de uma tentativa para a próxima, fora do repositório."""

import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

from vvbuilder_worker import caderno, sandbox, steps, visao

TASK = {"job": {"id": 7}, "repo": {"name": "d/r"}, "projeto": {"id": 3, "fase": "execucao", "item": "6"}}


class _ComPasta(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.data, True)
        p = mock.patch.multiple(caderno, DATA=self.data, DIR=os.path.join(self.data, "cadernos"))
        p.start()
        self.addCleanup(p.stop)


class Caderno(_ComPasta):
    def test_so_item_de_projeto_tem_caderno(self):
        self.assertEqual(caderno.sub(TASK), "cadernos/projeto-3/item-6")
        self.assertIsNone(caderno.sub({"projeto": {"id": 3, "fase": "planejamento"}}))
        self.assertIsNone(caderno.sub({}))
        self.assertEqual(caderno.sub({"projeto": {"id": 3, "item": "../x"}}), "cadernos/projeto-3/item-.._x")

    def test_pasta_cria_states_e_a_nota_traz_as_notas(self):
        d = caderno.pasta(TASK)
        self.assertTrue(os.path.isdir(os.path.join(d, "states")))
        self.assertIn("atualize", caderno.nota(d))
        with open(os.path.join(d, "NOTAS.md"), "w") as f:
            f.write("HP do Digimon em 0x800A1234")
        open(os.path.join(d, "states", "menu.sstate"), "wb").close()
        nota = caderno.nota(d)
        self.assertIn("0x800A1234", nota)
        self.assertIn("menu.sstate", nota)
        self.assertEqual(caderno.nota(None), "")

    def test_notas_longas_vao_cortadas(self):
        d = caderno.pasta(TASK)
        with open(os.path.join(d, "NOTAS.md"), "w") as f:
            f.write("x" * (caderno.NOTAS_NO_PROMPT + 500))
        self.assertIn("o começo", caderno.nota(d))
        # O caminho do caderno (pasta temporária, de nome aleatório) aparece no texto e pode ter "x".
        self.assertLess(caderno.nota(d).replace(d, "").count("x"), caderno.NOTAS_NO_PROMPT + 10)

    def test_podar_apaga_os_states_mais_antigos_e_guarda_as_notas(self):
        d = caderno.pasta(TASK)
        with open(os.path.join(d, "NOTAS.md"), "w") as f:
            f.write("notas")
        agora = time.time()
        for i, nome in enumerate(["a.sstate", "b.sstate", "c.sstate"]):
            p = os.path.join(d, "states", nome)
            with open(p, "wb") as f:
                f.write(b"\0" * 1024 * 1024)
            os.utime(p, (agora - 100 + i, agora - 100 + i))
        with mock.patch.object(caderno, "MAX_MB", 2.1):
            self.assertEqual(caderno.podar(d, lambda _: None), 1)
        self.assertEqual(sorted(os.listdir(os.path.join(d, "states"))), ["b.sstate", "c.sstate"])
        self.assertTrue(os.path.exists(os.path.join(d, "NOTAS.md")))

    def test_prompt_e_guarda_do_passo(self):
        d = caderno.pasta(TASK)
        with open(os.path.join(d, "states", "cena.sstate"), "wb") as f:
            f.write(b"RAM")
        with mock.patch.dict(os.environ, {"VVBUILDER_INSIDE_SANDBOX": ""}), mock.patch.object(steps.entrada, "local", return_value=None):
            self.assertIn(f"Caderno deste item em {d}", steps.com_entrada("faça X", TASK))
            self.assertEqual([i["nome"] for i in steps.protegidos(TASK)], ["cena.sstate"])
            self.assertEqual(steps.com_entrada("faça X", {"job": {"id": 1}}), "faça X")

    def test_no_sandbox_le_o_caminho_montado(self):
        with mock.patch.dict(os.environ, {"VVBUILDER_INSIDE_SANDBOX": "1", "VVBUILDER_CADERNO": "/caderno"}):
            self.assertEqual(caderno.local(TASK), "/caderno")
        with mock.patch.dict(os.environ, {"VVBUILDER_INSIDE_SANDBOX": "1"}):
            os.environ.pop("VVBUILDER_CADERNO", None)
            self.assertIsNone(caderno.local(TASK))


class NotasPeloOrquestrador(_ComPasta):
    def test_enviar_manda_so_as_notas(self):
        d = caderno.pasta(TASK)
        enviados = []
        self.assertFalse(caderno.enviar(d, lambda *a: enviados.append(a), lambda _: None))
        with open(os.path.join(d, "NOTAS.md"), "w") as f:
            f.write("menu em 0x800B0000")
        open(os.path.join(d, "states", "x.sstate"), "wb").close()
        self.assertTrue(caderno.enviar(d, lambda *a: enviados.append(a), lambda _: None))
        self.assertEqual(enviados, [("NOTAS.md", "caderno", "menu em 0x800B0000")])

    def test_receber_grava_em_outro_worker_e_nao_pisa_na_versao_nova(self):
        d = caderno.pasta(TASK)
        p = os.path.join(d, "NOTAS.md")
        self.assertTrue(caderno.receber(d, "do outro worker", time.time(), lambda _: None))
        with open(p) as f:
            self.assertEqual(f.read(), "do outro worker")
        # A cópia local mais nova (o passo anterior caiu antes de mandar) fica.
        with open(p, "w") as f:
            f.write("local mais nova")
        self.assertFalse(caderno.receber(d, "velha", time.time() - 3600, lambda _: None))
        with open(p) as f:
            self.assertEqual(f.read(), "local mais nova")
        self.assertFalse(caderno.receber(d, "", time.time(), lambda _: None))
        self.assertFalse(caderno.receber(None, "x", time.time(), lambda _: None))


class Montagem(unittest.TestCase):
    def test_sandbox_monta_o_caderno_para_escrita(self):
        with mock.patch.object(sandbox, "VOLUME", "vvb-data"), mock.patch.object(sandbox.entrada, "pasta_repo", return_value=None):
            args = sandbox._mount_args(7, "d/r", "cadernos/projeto-3/item-6")
        self.assertIn("type=volume,src=vvb-data,dst=/caderno,volume-subpath=cadernos/projeto-3/item-6", args)
        self.assertNotIn("readonly", [a for a in args if "/caderno" in a][0])
        with mock.patch.object(sandbox, "VOLUME", ""), mock.patch.object(sandbox, "DATA_HOST", "/srv/vvb"), \
                mock.patch.object(sandbox.entrada, "pasta_repo", return_value=None):
            self.assertIn("type=bind,src=/srv/vvb/cadernos/projeto-3/item-6,dst=/caderno", sandbox._mount_args(7, "d/r", "cadernos/projeto-3/item-6"))
            self.assertFalse(any("/caderno" in a for a in sandbox._mount_args(7, "d/r")))


class AvisoDaVisao(unittest.TestCase):
    def test_avisa_antes_do_teto(self):
        visao.configurar(9201, "claude-haiku-5-5", 10)
        try:
            chamar = lambda *a: (200, {"content": [{"type": "text", "text": "menu"}], "usage": {}})
            corpo = b'{"imagem": "iVBORw0KGgo=", "pergunta": "?"}'
            with mock.patch.object(visao, "validar"):
                textos = [visao.atender(9201, corpo, chamar)[1]["texto"] for _ in range(10)]
        finally:
            visao.relatar(9201, lambda r: None)
        self.assertNotIn("restam", textos[0])
        self.assertIn("restam 3 de 10", textos[6])
        self.assertIn("save state", textos[-1])


if __name__ == "__main__":
    unittest.main()

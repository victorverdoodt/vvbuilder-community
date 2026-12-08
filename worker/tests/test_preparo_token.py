"""O token que vence enquanto o passo espera o preparo (job 420 do DW3): o git recusado por credencial pede um token novo
uma vez e repete; outro erro do git, ou sem token novo, sobe como antes.

    cd worker && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from vvbuilder_worker import main, preparo, steps

RECUSA = RuntimeError("git fetch falhou: fatal: could not read Username for 'https://github.com': terminal prompts disabled")


class Token(unittest.TestCase):
    def setUp(self):
        self.task = {"id": 7, "repo": {"name": "d/r", "token": "velho"}}
        self.logs = []
        self.tokens = []

    def git(self, *falhas):
        falhas = list(falhas)

        def f(args, cwd, auth=None):
            self.tokens.append(auth["token"])
            if falhas:
                raise falhas.pop(0)
            return ""
        return mock.patch.object(steps, "git", side_effect=f)

    def test_recusa_renova_e_repete(self):
        limpou = []
        with self.git(RECUSA), mock.patch.object(preparo, "renovar_token", lambda t: "ghs_novo"):
            preparo._git_com_token(["fetch", "-q", "origin", "main"], "/x", self.task, self.logs.append,
                                   antes_de_repetir=lambda: limpou.append(1))
        self.assertEqual(self.tokens, ["velho", "ghs_novo"])
        self.assertEqual(self.task["repo"]["token"], "ghs_novo")  # o resto do passo (o clone do sandbox) usa o novo
        self.assertEqual(limpou, [1])
        self.assertIn("renovado", self.logs[0])
        self.assertNotIn("ghs_novo", self.logs[0])

    def test_outro_erro_ou_sem_token_sobe(self):
        outro = RuntimeError("git fetch falhou: fatal: couldn't find remote ref main")
        with self.git(outro), mock.patch.object(preparo, "renovar_token", lambda t: "ghs_novo"):
            with self.assertRaises(RuntimeError):
                preparo._git_com_token(["fetch"], "/x", self.task, self.logs.append)
        with self.git(RECUSA), mock.patch.object(preparo, "renovar_token", lambda t: None):
            with self.assertRaises(RuntimeError):
                preparo._git_com_token(["fetch"], "/x", self.task, self.logs.append)
        with self.git(RECUSA, RECUSA), mock.patch.object(preparo, "renovar_token", lambda t: "ghs_novo"):
            with self.assertRaises(RuntimeError):  # repete uma vez só
                preparo._git_com_token(["fetch"], "/x", self.task, self.logs.append)
        self.assertEqual(self.task["repo"]["token"], "ghs_novo")

    def test_main_liga_e_pede_pela_rota_do_passo(self):
        self.assertIs(preparo.renovar_token, main.renovar_token)
        with mock.patch.object(main, "api", return_value={"token": "t2"}) as api:
            self.assertEqual(main.renovar_token(self.task), "t2")
        api.assert_called_once_with("GET", "/tasks/7/repo-token")
        with mock.patch.object(main, "api", side_effect=OSError("fora")):
            self.assertIsNone(main.renovar_token(self.task))


if __name__ == "__main__":
    unittest.main()

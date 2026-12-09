"""O cabeçalho do git com o token do passo: usuário x-access-token no GitHub e o que o orquestrador manda (oauth2 no GitLab)."""

import base64
import unittest

from vvbuilder_worker import steps


class GitAuth(unittest.TestCase):
    def usuario(self, repo):
        valor = steps.git_auth(repo)["GIT_CONFIG_VALUE_0"]
        return base64.b64decode(valor.split("Basic ")[1]).decode()

    def test_github_e_gitlab(self):
        self.assertEqual(self.usuario({"token": "t1"}), "x-access-token:t1")
        self.assertEqual(self.usuario({"token": "glpat-x", "auth_user": "oauth2"}), "oauth2:glpat-x")
        self.assertEqual(steps.git_auth({"kind": "local"}), {})


if __name__ == "__main__":
    unittest.main()

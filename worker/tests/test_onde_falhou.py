"""O log das chamadas que não chegam ao orquestrador (util.onde_falhou): host, IP resolvido, porta e o erro de cada
recusa, para separar a rede da máquina do orquestrador fora do ar. Nada de usuário, senha ou query da URL.

    cd worker && python3 -m unittest tests.test_onde_falhou
"""

import socket
import unittest
import urllib.error
import urllib.request

from vvbuilder_worker.util import onde_falhou


def _porta_fechada() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    porta = s.getsockname()[1]
    s.close()
    return porta


class OndeFalhou(unittest.TestCase):
    def test_recusa_traz_host_ip_porta_e_errno(self):
        porta = _porta_fechada()
        url = f"http://127.0.0.1:{porta}/api/worker/claim"
        with self.assertRaises(urllib.error.URLError) as ctx:
            urllib.request.urlopen(url, timeout=5)
        texto = onde_falhou(url, ctx.exception)
        self.assertIn(f"http://127.0.0.1:{porta}", texto)
        self.assertIn("ip=127.0.0.1", texto)
        self.assertIn("ConnectionRefusedError", texto)
        self.assertIn("errno=", texto)

    def test_porta_padrao_do_esquema(self):
        texto = onde_falhou("https://localhost/api/worker/claim", ConnectionRefusedError(111, "Connection refused"))
        self.assertIn("https://localhost:443", texto)
        self.assertIn("errno=111", texto)

    def test_sem_usuario_senha_nem_query(self):
        texto = onde_falhou("https://robo:segredo@localhost:8443/api/worker/logs?token=abc", OSError("x"))
        self.assertNotIn("segredo", texto)
        self.assertNotIn("robo", texto)
        self.assertNotIn("token", texto)
        self.assertIn("https://localhost:8443", texto)

    def test_dns_que_falha_aparece(self):
        texto = onde_falhou("https://nao-existe.invalid:8443/x", OSError("x"))
        self.assertIn("sem DNS", texto)


if __name__ == "__main__":
    unittest.main()

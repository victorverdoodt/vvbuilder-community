"""O canal mTLS pós-quântico (conexao.tls_local): o worker diz no heartbeat se o OpenSSL do Python dele oferece a troca
de chaves híbrida X25519MLKEM768, e isso tem de bater com o que o handshake faz de verdade. O servidor de teste é o
scripts/pq-check.mjs --servir, que só aceita o grupo híbrido. Sem rede:

    cd worker && python3 -m unittest discover tests
"""

import os
import shutil
import socket
import ssl
import subprocess
import unittest

from vvbuilder_worker import conexao

PQ_CHECK = os.path.join(os.path.dirname(__file__), "..", "..", "scripts", "pq-check.mjs")


class TlsLocal(unittest.TestCase):
    def test_openssl_3_5_oferece_o_hibrido(self):
        self.assertEqual(conexao.tls_local("OpenSSL 3.5.9 29 Sep 2026", (3, 5, 9, 0, 0)), {"openssl": "OpenSSL 3.5.9 29 Sep 2026", "hibrido": True})
        self.assertTrue(conexao.tls_local("OpenSSL 4.0.0 1 Apr 2027", (4, 0, 0, 0, 0))["hibrido"])

    def test_openssl_3_0_do_bookworm_e_so_classico(self):
        self.assertFalse(conexao.tls_local("OpenSSL 3.0.17 1 Jul 2025", (3, 0, 17, 0, 0))["hibrido"])

    def test_libressl_nao_conta(self):
        # O LibreSSL numera diferente (o macOS antigo): não dá para concluir pela versão.
        self.assertFalse(conexao.tls_local("LibreSSL 3.3.6", (3, 3, 6, 0, 0))["hibrido"])


class HandshakeDeVerdade(unittest.TestCase):
    def test_o_que_o_heartbeat_diz_e_o_que_o_handshake_faz(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("sem node")
        openssl_do_node = subprocess.run([node, "-p", "process.versions.openssl"], capture_output=True, text=True).stdout.strip()
        if tuple(int(x) for x in openssl_do_node.split(".")[:2]) < (3, 5):
            self.skipTest(f"o node daqui tem OpenSSL {openssl_do_node}: o servidor de teste não fala o grupo híbrido")
        servidor = subprocess.Popen([node, PQ_CHECK, "--servir", "0"], stdout=subprocess.PIPE, text=True)
        try:
            porta = int(servidor.stdout.readline().split()[1])
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            try:
                with ctx.wrap_socket(socket.create_connection(("127.0.0.1", porta), timeout=8)) as s:
                    s.recv(8)
                conectou = True
            except (ssl.SSLError, ConnectionError):
                conectou = False
            self.assertEqual(conectou, conexao.tls_local()["hibrido"], ssl.OPENSSL_VERSION)
        finally:
            servidor.kill()
            servidor.wait()


if __name__ == "__main__":
    unittest.main()

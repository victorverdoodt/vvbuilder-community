"""Canal mTLS com a CA dos orquestradores de antes da v0.18.1, sem os identificadores de chave (SKI/AKI). O Python 3.13 da
imagem do worker (Debian trixie) liga o X509_STRICT no contexto padrão e recusaria essa CA: machine.context() o desliga."""

import datetime as dt
import os
import socket
import ssl
import tempfile
import threading
import unittest
from unittest import mock

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
except ImportError:  # pragma: no cover - o CI instala o cryptography (requirements do orquestrador)
    x509 = None

from vvbuilder_worker import machine


def _pem(obj) -> bytes:
    if isinstance(obj, x509.Certificate):
        return obj.public_bytes(serialization.Encoding.PEM)
    return obj.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def _cert(cn, key, issuer, issuer_key, *, ca=False, server=False, sans=()):
    agora = dt.datetime.now(dt.timezone.utc)
    b = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])).issuer_name(issuer)
         .public_key(key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(agora - dt.timedelta(minutes=5)).not_valid_after(agora + dt.timedelta(days=30)))
    if ca:
        b = (b.add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
              .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True))
    elif server:
        b = (b.add_extension(x509.SubjectAlternativeName([x509.DNSName(s) for s in sans]), critical=False)
              .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False))
    else:
        b = (b.add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
              .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False))
    return b.sign(issuer_key, hashes.SHA256())


@unittest.skipIf(x509 is None, "sem o cryptography")
class CaAntiga(unittest.TestCase):
    def setUp(self):
        # Como o pki.py antigo gerava: CA, servidor e máquina, nenhum com SubjectKeyIdentifier nem AuthorityKeyIdentifier.
        self.dir = tempfile.mkdtemp()
        ca_key = ec.generate_private_key(ec.SECP256R1())
        ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "VVBuilder CA")])
        ca = _cert("VVBuilder CA", ca_key, ca_name, ca_key, ca=True)
        srv_key, cli_key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
        self.files = {"ca.pem": _pem(ca), "server.pem": _pem(_cert("vvbuilder-orchestrator", srv_key, ca_name, ca_key, server=True, sans=["localhost"])),
                      "server.key": _pem(srv_key), "cert.pem": _pem(_cert("pc", cli_key, ca_name, ca_key)), "key.pem": _pem(cli_key)}
        for nome, dados in self.files.items():
            with open(os.path.join(self.dir, nome), "wb") as f:
                f.write(dados)

    def _conversa(self, ctx: ssl.SSLContext) -> str:
        srv = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        srv.load_cert_chain(os.path.join(self.dir, "server.pem"), os.path.join(self.dir, "server.key"))
        srv.load_verify_locations(os.path.join(self.dir, "ca.pem"))
        srv.verify_mode = ssl.CERT_REQUIRED
        lst = socket.create_server(("127.0.0.1", 0))
        visto = {}

        def servir():
            conn, _ = lst.accept()
            try:
                with srv.wrap_socket(conn, server_side=True) as s:
                    visto["cn"] = dict(x[0] for x in s.getpeercert()["subject"])["commonName"]
                    s.sendall(b"ok")
            except (ssl.SSLError, OSError):
                pass

        th = threading.Thread(target=servir, daemon=True)
        th.start()
        try:
            with socket.create_connection(lst.getsockname()) as raw, ctx.wrap_socket(raw, server_hostname="localhost") as s:
                s.recv(2)
        finally:
            th.join(5)
            lst.close()
        return visto["cn"]

    def test_o_contexto_da_maquina_aceita_a_ca_sem_identificadores(self):
        with mock.patch.object(machine, "TLS", self.dir), mock.patch.object(machine, "_context", None):
            ctx = machine.context()
        self.assertFalse(ctx.verify_flags & ssl.VERIFY_X509_STRICT)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(self._conversa(ctx), "pc")

    @unittest.skipUnless(ssl.create_default_context().verify_flags & ssl.VERIFY_X509_STRICT, "o Python deste ambiente não liga o X509_STRICT (3.13+)")
    def test_o_contexto_padrao_do_python_313_recusaria(self):
        ctx = ssl.create_default_context(cafile=os.path.join(self.dir, "ca.pem"))
        ctx.load_cert_chain(os.path.join(self.dir, "cert.pem"), os.path.join(self.dir, "key.pem"))
        with self.assertRaises(ssl.SSLCertVerificationError):
            self._conversa(ctx)


if __name__ == "__main__":
    unittest.main()

"""O envelope v2 das credenciais (seal.mjs): X25519 e ML-KEM-768 juntos, para quem grava o envelope hoje não abrir
depois com um computador quântico. Com o seal.mjs de verdade; precisa do ML-KEM do node:crypto (Node 24.7+):

    cd worker && python3 -m unittest tests.test_envelope_pq
"""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import agent_keys, machine


def node_com_mlkem() -> bool:
    if not shutil.which("node"):
        return False
    r = subprocess.run(["node", "-e", "require('crypto').generateKeyPairSync('ml-kem-768')"], capture_output=True)
    return r.returncode == 0


@unittest.skipUnless(node_com_mlkem(), "Node sem ML-KEM (precisa do 24.7+, o da imagem do worker)")
class EnvelopeV2(unittest.TestCase):
    def setUp(self):
        self.par = machine.seal("keygen", {})

    def test_keygen_traz_as_duas_chaves(self):
        self.assertEqual(sorted(self.par), ["privateKey", "privateKeyPq", "publicKey", "publicKeyPq"])
        self.assertEqual(len(self.par["publicKeyPq"]), 1580)  # 1184 bytes da ML-KEM-768 crua

    def test_com_a_chave_pq_sai_v2_e_abre(self):
        env = machine.seal("seal", {"publicKey": self.par["publicKey"], "publicKeyPq": self.par["publicKeyPq"], "plain": {"K": "segredo"}})
        self.assertEqual(env["v"], 2)
        self.assertEqual(len(env["ct"]), 1452)  # 1088 bytes do texto cifrado do ML-KEM
        self.assertNotIn("segredo", json.dumps(env))
        self.assertEqual(machine.seal("open", {"privateKey": self.par["privateKey"], "privateKeyPq": self.par["privateKeyPq"], "sealed": env}), {"K": "segredo"})

    def test_sem_a_chave_pq_do_destino_continua_v1(self):
        env = machine.seal("seal", {"publicKey": self.par["publicKey"], "plain": {"K": "x"}})
        self.assertEqual(env["v"], 1)
        self.assertEqual(machine.seal("open", {"privateKey": self.par["privateKey"], "sealed": env}), {"K": "x"})

    def test_v2_nao_abre_sem_a_privada_pq_nem_com_o_ct_trocado(self):
        env = machine.seal("seal", {"publicKey": self.par["publicKey"], "publicKeyPq": self.par["publicKeyPq"], "plain": {"K": "x"}})
        with self.assertRaises(RuntimeError):
            machine.seal("open", {"privateKey": self.par["privateKey"], "sealed": env})
        outro = machine.seal("seal", {"publicKey": self.par["publicKey"], "publicKeyPq": self.par["publicKeyPq"], "plain": {"K": "y"}})
        with self.assertRaises(RuntimeError):
            machine.seal("open", {"privateKey": self.par["privateKey"], "privateKeyPq": self.par["privateKeyPq"], "sealed": {**env, "ct": outro["ct"]}})

    def test_v2_de_outro_destino_nao_abre(self):
        outro = machine.seal("keygen", {})
        env = machine.seal("seal", {"publicKey": outro["publicKey"], "publicKeyPq": outro["publicKeyPq"], "plain": {"K": "x"}})
        with self.assertRaises(RuntimeError):
            machine.seal("open", {"privateKey": self.par["privateKey"], "privateKeyPq": self.par["privateKeyPq"], "sealed": env})


@unittest.skipUnless(node_com_mlkem(), "Node sem ML-KEM (precisa do 24.7+, o da imagem do worker)")
class ParAntigo(unittest.TestCase):
    """O worker do Compose com o par só X25519 de antes ganha o ML-KEM na primeira leitura, sem trocar a X25519: os
    envelopes v1 já guardados para ele continuam abrindo."""

    def test_ganha_o_ml_kem_e_guarda(self):
        with tempfile.TemporaryDirectory() as d:
            caminho = os.path.join(d, "agent-keys.json")
            antigo = {k: v for k, v in machine.seal("keygen", {}).items() if not k.endswith("Pq")}
            json.dump(antigo, open(caminho, "w"))
            with mock.patch.object(agent_keys, "KEYPAIR", caminho), mock.patch.object(agent_keys, "_keys", None), \
                 mock.patch.object(machine, "installed", return_value=False):
                v1 = machine.seal("seal", {"publicKey": antigo["publicKey"], "plain": {"K": "v1"}})
                self.assertEqual(agent_keys.public_key(), antigo["publicKey"])
                self.assertEqual(len(agent_keys.public_key_pq()), 1580)
                self.assertEqual(agent_keys.abrir(v1), {"K": "v1"})
                v2 = machine.seal("seal", {"publicKey": antigo["publicKey"], "publicKeyPq": agent_keys.public_key_pq(), "plain": {"K": "v2"}})
                self.assertEqual(agent_keys.abrir(v2), {"K": "v2"})
            gravado = json.load(open(caminho))
            self.assertEqual(gravado["publicKey"], antigo["publicKey"])
            self.assertEqual(len(gravado["publicKeyPq"]), 1580)
            self.assertIn("privateKeyPq", gravado)


if __name__ == "__main__":
    unittest.main()

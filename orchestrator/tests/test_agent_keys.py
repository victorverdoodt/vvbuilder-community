"""Chaves dos agentes coladas no painel (agent_keys.py e static/envelope.js). Sem banco (o db é trocado por dublês); o
envelope do navegador é aberto pelo seal.mjs do worker quando há Node:

    cd orchestrator && python3 -m unittest discover tests
"""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from app import agent_keys

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
ENVELOPE = os.path.join(ROOT, "orchestrator", "app", "static", "envelope.js")
SEAL = os.path.join(ROOT, "worker", "vvbuilder_worker", "seal.mjs")
MLKEM = os.path.join(ROOT, "orchestrator", "app", "static", "mlkem768.js")
ENV_OK = {"v": 1, "epk": "QUJD", "iv": "QUJD", "data": "QUJD", "tag": "QUJD"}


class Gravar(unittest.TestCase):
    def put(self, var, sealed, workers=("w1",)):
        writes = []
        with mock.patch.object(agent_keys, "recipients", return_value=[{"name": w} for w in workers]), \
             mock.patch.object(agent_keys.db, "q", side_effect=lambda *a: writes.append(a) or []), \
             mock.patch.object(agent_keys.db, "log"):
            agent_keys.set_key(var, agent_keys.Sealed(sealed=sealed))
        return writes

    def test_grava_um_envelope_por_worker(self):
        writes = self.put("ANTHROPIC_API_KEY", {"w1": ENV_OK, "w2": ENV_OK}, ("w1", "w2"))
        self.assertEqual([w[1:3] for w in writes], [("w1", "ANTHROPIC_API_KEY"), ("w2", "ANTHROPIC_API_KEY")])

    def test_deepseek_do_opencode_vale(self):
        self.assertEqual(len(self.put("DEEPSEEK_API_KEY", {"w1": ENV_OK})), 1)

    def test_recusa_variavel_fora_da_lista(self):
        with self.assertRaises(HTTPException) as e:
            self.put("PATH", {"w1": ENV_OK})
        self.assertEqual(e.exception.status_code, 422)

    def test_recusa_worker_sem_chave_publica(self):
        with self.assertRaises(HTTPException):
            self.put("ANTHROPIC_API_KEY", {"intruso": ENV_OK})

    def test_recusa_chave_em_texto(self):
        for bad in ({"ANTHROPIC_API_KEY": "sk-ant-..."}, {**ENV_OK, "v": 2}, {**ENV_OK, "data": "não é base64"}):
            with self.assertRaises(HTTPException, msg=bad):
                self.put("ANTHROPIC_API_KEY", {"w1": bad})

    def test_heartbeat_leva_os_envelopes_do_worker(self):
        with mock.patch.object(agent_keys.db, "q", return_value=[{"var": "ANTHROPIC_API_KEY", "sealed": ENV_OK}]):
            self.assertEqual(agent_keys.for_worker("w1"), {"ANTHROPIC_API_KEY": ENV_OK})


@unittest.skipUnless(shutil.which("node"), "sem Node")
@unittest.skipUnless((Path(__file__).parents[1] / "app" / "static").is_dir(), "o painel web é da nuvem (app/painel.py)")
class EnvelopeDoNavegador(unittest.TestCase):
    def node(self, *args, stdin=""):
        return subprocess.run(["node", *args], input=stdin, capture_output=True, text=True, check=True).stdout

    def test_o_worker_abre_o_que_o_painel_cifrou(self):
        keys = json.loads(self.node(SEAL, "keygen"))
        script = (f"require({json.dumps(ENVELOPE)}); vvEnvelope.seal({json.dumps(keys['publicKey'])}, "
                  "{ANTHROPIC_API_KEY: 'sk-ant-teste'}).then((e) => process.stdout.write(JSON.stringify(e)))")
        sealed = json.loads(self.node("-e", script))
        self.assertTrue(agent_keys.valid_envelope(sealed))
        self.assertNotIn("sk-ant-teste", json.dumps(sealed))
        opened = json.loads(self.node(SEAL, "open", stdin=json.dumps({"privateKey": keys["privateKey"], "sealed": sealed})))
        self.assertEqual(opened, {"ANTHROPIC_API_KEY": "sk-ant-teste"})

    def test_v2_o_ml_kem_do_navegador_abre_no_worker(self):
        """O envelope v2 (pós-quântico): o ML-KEM do @noble/post-quantum no painel e o do node:crypto no worker."""
        keys = json.loads(self.node(SEAL, "keygen"))
        if "publicKeyPq" not in keys:
            self.skipTest("Node sem ML-KEM (precisa do 24.7+, o da imagem do worker)")
        script = (f"require({json.dumps(MLKEM)}); require({json.dumps(ENVELOPE)}); vvEnvelope.seal({json.dumps(keys['publicKey'])}, "
                  f"{{ANTHROPIC_API_KEY: 'sk-ant-teste'}}, {json.dumps(keys['publicKeyPq'])}).then((e) => process.stdout.write(JSON.stringify(e)))")
        sealed = json.loads(self.node("-e", script))
        self.assertEqual(sealed["v"], 2)
        self.assertTrue(agent_keys.valid_envelope(sealed))
        opened = json.loads(self.node(SEAL, "open", stdin=json.dumps({"privateKey": keys["privateKey"], "privateKeyPq": keys["privateKeyPq"], "sealed": sealed})))
        self.assertEqual(opened, {"ANTHROPIC_API_KEY": "sk-ant-teste"})


class EnvelopeValido(unittest.TestCase):
    def test_v2_com_ct_e_sem_ct(self):
        self.assertTrue(agent_keys.valid_envelope({**ENV_OK, "v": 2, "ct": "QUJD"}))
        self.assertFalse(agent_keys.valid_envelope({**ENV_OK, "v": 2}))
        self.assertFalse(agent_keys.valid_envelope({**ENV_OK, "v": 2, "ct": "A" * 1456}))
        self.assertFalse(agent_keys.valid_envelope({**ENV_OK, "v": 3, "ct": "QUJD"}))

    def test_repasse_leva_a_chave_pq_de_quem_tem(self):
        workers = [{"name": "operador", "public_key": "pk-o"}, {"name": "pc", "public_key": "pk-pc", "public_key_pq": "pq-pc"}]
        with mock.patch.object(agent_keys, "recipients", return_value=workers), \
             mock.patch.object(agent_keys.db, "q", return_value=[{"var": "ANTHROPIC_API_KEY"}]), \
             mock.patch.object(agent_keys.db, "one", return_value=None):
            self.assertEqual(agent_keys.a_repassar("operador"),
                             [{"name": "pc", "public_key": "pk-pc", "vars": ["ANTHROPIC_API_KEY"], "public_key_pq": "pq-pc"}])



class Invalidas(unittest.TestCase):
    def test_so_a_recusada_e_colada_no_painel(self):
        workers = [{"name": "operador", "vars": ["DEEPSEEK_API_KEY"], "chaves": {
            "DEEPSEEK_API_KEY": {"ok": False, "erro": "inválida (401: Authentication Fails)", "em": "2026-11-03T09:50:00Z"},
            "OPENAI_API_KEY": {"ok": False, "erro": "inválida (401)"}}},  # tirada do painel: não conta
                   {"name": "pc", "vars": ["DEEPSEEK_API_KEY"], "chaves": {"DEEPSEEK_API_KEY": {"ok": True}}}]
        with mock.patch.object(agent_keys.db, "q", return_value=workers):
            out = agent_keys.invalidas()
        self.assertEqual([(o["worker"], o["var"]) for o in out], [("operador", "DEEPSEEK_API_KEY")])
        self.assertIn("Authentication Fails", out[0]["erro"])

if __name__ == "__main__":
    unittest.main()


class Repassar(unittest.TestCase):
    """Colar uma vez vale para todas as máquinas: o worker que tem a chave do painel a cifra para quem não tem (o
    orquestrador só guarda o envelope)."""

    def setUp(self):
        self.rows = {("operador", "ANTHROPIC_API_KEY"): None}
        self.inseridos = []

        def q(sql, *a):
            if sql.startswith("SELECT var FROM agent_keys WHERE worker"):
                return [{"var": v} for (w, v) in self.rows if w == a[0]]
            return []

        def one(sql, *a):
            if sql.startswith("SELECT 1 FROM agent_keys"):
                return {"?": 1} if (a[0], a[1]) in self.rows else None
            if sql.lstrip().startswith("INSERT INTO agent_keys"):
                if (a[0], a[1]) in self.rows:
                    return None
                self.rows[(a[0], a[1])] = a[3]
                self.inseridos.append(a)
                return {"worker": a[0]}
            return None
        workers = [{"name": n, "public_key": f"pk-{n}"} for n in ("operador", "pc-casa-2")]
        self.patches = [mock.patch.object(agent_keys.db, "q", side_effect=q), mock.patch.object(agent_keys.db, "one", side_effect=one),
                        mock.patch.object(agent_keys.db, "log"), mock.patch.object(agent_keys, "recipients", return_value=workers),
                        mock.patch.object(agent_keys.extensoes, "identidade", return_value=None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def post(self, dest, var, de="operador", env=ENV_OK):
        return agent_keys.repassar(dest, var, agent_keys.Repasse(de=de, sealed=env), mock.Mock())

    def test_heartbeat_diz_a_quem_falta(self):
        self.assertEqual(agent_keys.a_repassar("operador"),
                         [{"name": "pc-casa-2", "public_key": "pk-pc-casa-2", "vars": ["ANTHROPIC_API_KEY"]}])
        # Quem não tem a chave no painel não repassa.
        self.assertEqual(agent_keys.a_repassar("pc-casa-2"), [])

    def test_repasse_grava_o_envelope_com_a_origem_e_nao_repete(self):
        self.assertEqual(self.post("pc-casa-2", "ANTHROPIC_API_KEY"), {"ok": True})
        self.assertEqual(self.inseridos[0][3], "operador")
        self.assertEqual(agent_keys.a_repassar("operador"), [])
        self.assertEqual(self.post("pc-casa-2", "ANTHROPIC_API_KEY"), {"ok": False})

    def test_recusa_quem_nao_tem_a_chave_envelope_aberto_e_destino_desconhecido(self):
        with self.assertRaises(HTTPException) as e:
            self.post("operador", "ANTHROPIC_API_KEY", de="pc-casa-2")
        self.assertEqual(e.exception.status_code, 409)
        with self.assertRaises(HTTPException):
            self.post("pc-casa-2", "ANTHROPIC_API_KEY", env={"ANTHROPIC_API_KEY": "sk-em-texto"})
        with self.assertRaises(HTTPException):
            self.post("revogada", "ANTHROPIC_API_KEY")
        self.assertEqual(self.inseridos, [])

    def test_maquina_pareada_so_repassa_em_nome_dela(self):
        with mock.patch.object(agent_keys.extensoes, "identidade", return_value="outra"), self.assertRaises(HTTPException) as e:
            self.post("pc-casa-2", "ANTHROPIC_API_KEY")
        self.assertEqual(e.exception.status_code, 403)

"""Chaves dos agentes que chegam do painel no heartbeat (agent_keys.apply), com o seal.mjs de verdade:

    cd worker && python3 -m unittest discover tests
"""

import os
import shutil
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import agent_keys, agents, machine


@unittest.skipUnless(shutil.which("node"), "sem Node")
class ChavesDoPainel(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patches = [mock.patch.object(agent_keys, "KEYPAIR", os.path.join(self.dir.name, "agent-keys.json")),
                        mock.patch.object(agent_keys, "_keys", None), mock.patch.object(agent_keys, "_applied", {}),
                        mock.patch.object(agent_keys, "_before", {}),
                        mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "do-env"}, clear=False)]
        for p in self.patches:
            p.start()
        os.environ.pop("DEEPSEEK_API_KEY", None)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.dir.cleanup()

    def sealed(self, var, value):
        return machine.seal("seal", {"publicKey": agent_keys.public_key(), "plain": {var: value}})

    def test_par_do_worker_do_compose_fica_no_disco_e_e_o_mesmo(self):
        pub = agent_keys.public_key()
        self.assertTrue(os.path.exists(agent_keys.KEYPAIR))
        self.assertEqual(oct(os.stat(agent_keys.KEYPAIR).st_mode & 0o777), "0o600")
        agent_keys._keys = None
        self.assertEqual(agent_keys.public_key(), pub)

    def test_chave_do_painel_vale_mais_que_a_do_env_e_tirar_volta_a_do_env(self):
        env = self.sealed("ANTHROPIC_API_KEY", "do-painel")
        self.assertEqual(agent_keys.apply({"ANTHROPIC_API_KEY": env}), ["ANTHROPIC_API_KEY"])
        self.assertEqual(os.environ["ANTHROPIC_API_KEY"], "do-painel")
        self.assertEqual(agent_keys.apply({"ANTHROPIC_API_KEY": env}), [])  # o mesmo envelope não reabre
        self.assertEqual(agent_keys.apply({}), ["ANTHROPIC_API_KEY"])
        self.assertEqual(os.environ["ANTHROPIC_API_KEY"], "do-env")

    def test_deepseek_do_painel_deixa_o_opencode_pronto_e_tirar_apaga(self):
        opencode = agents.AGENTS["opencode"]
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "", "OPENAI_API_KEY": "", "OPENROUTER_API_KEY": "", "GOOGLE_GENERATIVE_AI_API_KEY": ""}):
            agent_keys.apply({"DEEPSEEK_API_KEY": self.sealed("DEEPSEEK_API_KEY", "sk-deepseek")})
            self.assertTrue(opencode.capability()["configured"])
            self.assertIn("DEEPSEEK_API_KEY", opencode.capability()["note"])
            agent_keys.apply({})
            self.assertNotIn("DEEPSEEK_API_KEY", os.environ)

    def test_ignora_variavel_fora_da_lista_e_envelope_de_outro_worker(self):
        self.assertEqual(agent_keys.apply({"PATH": self.sealed("PATH", "/tmp")}), [])
        other = machine.seal("keygen", {})
        foreign = machine.seal("seal", {"publicKey": other["publicKey"], "plain": {"ANTHROPIC_API_KEY": "x"}})
        self.assertEqual(agent_keys.apply({"ANTHROPIC_API_KEY": foreign}), [])
        self.assertEqual(os.environ["ANTHROPIC_API_KEY"], "do-env")


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(shutil.which("node"), "sem Node")
class Repassar(unittest.TestCase):
    """Colar uma vez vale para todas as máquinas (03/11): o worker que tem a chave do painel a cifra para quem não tem."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patches = [mock.patch.object(agent_keys, "KEYPAIR", os.path.join(self.dir.name, "agent-keys.json")),
                        mock.patch.object(agent_keys, "_keys", None), mock.patch.object(agent_keys, "_applied", {}),
                        mock.patch.object(agent_keys, "_before", {}),
                        mock.patch.dict(os.environ, {"OPENAI_API_KEY": "do-env-do-operador"}, clear=False)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.dir.cleanup()

    def test_cifra_so_a_chave_do_painel_para_quem_falta(self):
        agent_keys.apply({"ANTHROPIC_API_KEY": machine.seal("seal", {"publicKey": agent_keys.public_key(),
                                                                       "plain": {"ANTHROPIC_API_KEY": "sk-do-painel"}})})
        outro = machine.seal("keygen", {})
        enviados = []
        n = agent_keys.repassar([{"name": "pc-casa-2", "public_key": outro["publicKey"],
                                  "vars": ["ANTHROPIC_API_KEY", "OPENAI_API_KEY"]}],
                                lambda dest, var, env: enviados.append((dest, var, env)), log=lambda m: None)
        # A do .env do operador não vai; a do painel vai cifrada, e só o destino abre.
        self.assertEqual(n, 1)
        self.assertEqual([(d, v) for d, v, _ in enviados], [("pc-casa-2", "ANTHROPIC_API_KEY")])
        env = enviados[0][2]
        self.assertNotIn("sk-do-painel", str(env))
        aberto = machine.seal("open", {"privateKey": outro["privateKey"], "sealed": env})
        self.assertEqual(aberto, {"ANTHROPIC_API_KEY": "sk-do-painel"})

    def test_falha_no_envio_nao_derruba(self):
        agent_keys.apply({"ANTHROPIC_API_KEY": machine.seal("seal", {"publicKey": agent_keys.public_key(),
                                                                       "plain": {"ANTHROPIC_API_KEY": "sk"}})})
        outro = machine.seal("keygen", {})

        def falha(*a):
            raise RuntimeError("rede")
        logs = []
        n = agent_keys.repassar([{"name": "b", "public_key": outro["publicKey"], "vars": ["ANTHROPIC_API_KEY"]}], falha, logs.append)
        self.assertEqual(n, 0)
        self.assertIn("não consegui repassar", logs[-1])

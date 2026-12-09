"""O tempo de parede da execução vira continuação (agents.CONTINUACOES_TEMPO), o teto de visão por passo (visao.teto_do_passo)
e o PCSX-Redux sem limitador de quadros (kits/ps1/pcsx-redux, no vvbuilder privado)."""

import os
import shutil
import signal
import stat
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import agents, visao

PS1 = os.path.join(os.path.dirname(__file__), "..", "..", "kits", "ps1")  # o kit de PS1, no vvbuilder privado


def _stream(turns=3, session="s1", cost=0.4):
    return mock.Mock(session=session, tool_calls=turns, turns=turns, cost=cost)


def _attempt_com(resultados):
    it = iter(resultados)

    def attempt(*a, **kw):
        return next(it)
    return attempt


# timeout=1: o deadline da execução já passou quando o _attempt (simulado) volta, como depois do SIGKILL do worker.
MORTO = -signal.SIGKILL


class ContinuacaoPorTempo(unittest.TestCase):
    def test_parada_por_tempo_retoma_a_sessao_numa_janela_nova(self):
        info = {}
        r = [(MORTO, "", "", _stream()), (0, "feito", "", _stream())]
        with mock.patch.object(agents, "_attempt", side_effect=_attempt_com(r)) as m:
            out = agents.run_agent("opencode", "faça X", "/r", None, lambda _: None, timeout=1, info=info,
                                   limits={"max_turns": 80, "budget_usd": 2.0})
        self.assertEqual(out, (0, "feito"))
        segunda = m.call_args_list[1].args
        self.assertEqual(segunda[1], agents.RETOMADA_TEMPO)
        self.assertEqual(segunda[8], "s1")
        self.assertEqual(segunda[7]["budget_usd"], 1.6)
        self.assertEqual(info["continuacoes_tempo"], 1)

    def test_para_depois_de_continuacoes_tempo(self):
        r = [(MORTO, "", "", _stream()) for _ in range(agents.CONTINUACOES_TEMPO + 1)]
        with mock.patch.object(agents, "_attempt", side_effect=_attempt_com(r)) as m:
            out = agents.run_agent("opencode", "faça X", "/r", None, lambda _: None, timeout=1)
        self.assertEqual(out[0], MORTO)
        self.assertEqual(m.call_count, agents.CONTINUACOES_TEMPO + 1)

    def test_sem_nenhum_turno_nao_continua(self):
        with mock.patch.object(agents, "_attempt", side_effect=_attempt_com([(MORTO, "", "", _stream(turns=0))])) as m:
            out = agents.run_agent("opencode", "faça X", "/r", None, lambda _: None, timeout=1)
        self.assertEqual(out[0], MORTO)
        self.assertEqual(m.call_count, 1)

    def test_sem_orcamento_nao_continua(self):
        r = [(MORTO, "", "", _stream(cost=2.5))]
        with mock.patch.object(agents, "_attempt", side_effect=_attempt_com(r)) as m:
            agents.run_agent("opencode", "faça X", "/r", None, lambda _: None, timeout=1, limits={"budget_usd": 2.0})
        self.assertEqual(m.call_count, 1)

    def test_continuar_false_nao_continua(self):
        with mock.patch.object(agents, "_attempt", side_effect=_attempt_com([(MORTO, "", "", _stream())])) as m:
            agents.run_agent("opencode", "revise", "/r", None, lambda _: None, timeout=1, continuar=False)
        self.assertEqual(m.call_count, 1)

    def test_morto_antes_do_tempo_nao_e_tempo(self):
        # SIGKILL de fora (OOM) no meio da janela não é o tempo da execução.
        with mock.patch.object(agents, "_attempt", side_effect=_attempt_com([(MORTO, "", "", _stream())])) as m:
            agents.run_agent("opencode", "faça X", "/r", None, lambda _: None, timeout=600)
        self.assertEqual(m.call_count, 1)

    def test_sem_sessao_manda_o_prompt_inteiro(self):
        r = [(MORTO, "", "", _stream(session=None)), (0, "feito", "", _stream())]
        with mock.patch.object(agents, "_attempt", side_effect=_attempt_com(r)) as m:
            agents.run_agent("opencode", "faça X", "/r", None, lambda _: None, timeout=1)
        self.assertTrue(m.call_args_list[1].args[1].startswith("faça X"))
        self.assertIn(agents.RETOMADA_TEMPO, m.call_args_list[1].args[1])
        self.assertIsNone(m.call_args_list[1].args[8])

    def test_sessao_que_nao_abre_recebe_o_prompt_inteiro(self):
        # A retomada manda só a nota; se a sessão não abre, a sessão nova precisa do prompt original também.
        r = [(MORTO, "", "", _stream()), (1, "", "erro", _stream(turns=0)), (0, "feito", "", _stream())]
        with mock.patch.object(agents, "_attempt", side_effect=_attempt_com(r)) as m:
            out = agents.run_agent("opencode", "faça X", "/r", None, lambda _: None, timeout=1)
        self.assertEqual(out, (0, "feito"))
        terceira = m.call_args_list[2].args
        self.assertTrue(terceira[1].startswith("faça X"))
        self.assertIn(agents.RETOMADA_TEMPO, terceira[1])
        self.assertIsNone(terceira[8])


class TetoDaVisao(unittest.TestCase):
    def test_do_projeto_vale(self):
        self.assertEqual(visao.teto_do_passo(80, 40), 80)
        self.assertEqual(visao.teto_do_passo(999, None), 300)

    def test_pela_estimativa(self):
        self.assertEqual(visao.teto_do_passo(None, 160), 80)
        self.assertEqual(visao.teto_do_passo(None, 20), visao.MAX_CHAMADAS)
        self.assertEqual(visao.teto_do_passo(None, 1000), visao.TETO)
        self.assertEqual(visao.teto_do_passo(None, None), visao.MAX_CHAMADAS)

    def test_atender_respeita_o_teto_do_passo(self):
        visao.configurar(9101, "claude-haiku-5-5", 2)
        try:
            with mock.patch.object(visao, "validar"):
                chamar = lambda *a: (200, {"content": [{"type": "text", "text": "menu"}], "usage": {}})
                corpo = b'{"imagem": "iVBORw0KGgo=", "pergunta": "?"}'
                self.assertEqual(visao.atender(9101, corpo, chamar)[0], 200)
                self.assertEqual(visao.atender(9101, corpo, chamar)[0], 200)
                status, out = visao.atender(9101, corpo, chamar)
            self.assertEqual(status, 429)
            self.assertIn("limite de 2", out["erro"])
        finally:
            visao.relatar(9101, lambda r: None)


# O pcsx-redux é do kit de PS1, que fica fora do community: o teste só roda onde o kit está.
@unittest.skipUnless(os.path.exists(os.path.join(PS1, "pcsx-redux")), "sem o kit de PS1 (kits/ps1)")
class EmuladorSemLimitador(unittest.TestCase):
    def _rodar(self, env=None):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        os.makedirs(os.path.join(d, "bin"))
        falso = os.path.join(d, "bin", "pcsx-redux")
        with open(falso, "w") as f:
            f.write('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done\n')
        os.chmod(falso, os.stat(falso).st_mode | stat.S_IEXEC)
        with open(os.path.join(PS1, "pcsx-redux")) as f:
            script = f.read().replace("/opt/pcsx-redux", d)
        wrapper = os.path.join(d, "wrapper")
        with open(wrapper, "w") as f:
            f.write(script)
        r = subprocess.run(["sh", wrapper, "-no-ui", "-exec", "dofile('x.lua')"], capture_output=True, text=True,
                           env={"PATH": os.environ["PATH"], "VVBUILDER_PCSX_INTERPRETER": "0", **(env or {})})
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.splitlines()

    def test_velocidade_maxima_por_padrao_antes_do_exec_do_agente(self):
        args = self._rodar()
        i = args.index("PCSX.settings.spu.Speed = 0")
        self.assertEqual(args[i - 1], "-exec")
        self.assertLess(i, args.index("dofile('x.lua')"))

    def test_tempo_real_pela_variavel(self):
        self.assertIn("PCSX.settings.spu.Speed = 1", self._rodar({"VVBUILDER_PCSX_VELOCIDADE": "1"}))

    def test_valor_invalido_nao_vira_lua(self):
        args = self._rodar({"VVBUILDER_PCSX_VELOCIDADE": "1; os.exit()"})
        self.assertIn("PCSX.settings.spu.Speed = 0", args)


if __name__ == "__main__":
    unittest.main()

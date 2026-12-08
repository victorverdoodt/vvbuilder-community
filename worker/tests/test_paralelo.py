"""O Revisor em paralelo com os gates (paralelo.py): a cópia da pasta, o resultado com os gates aprovados e a parada
com os gates reprovados.

    cd worker && python3 -m unittest discover tests
"""

import os
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from vvbuilder_worker import paralelo, steps, util

ENV = {**os.environ, **steps.GIT_ENV}


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True, env=ENV).stdout


class Paralelo(unittest.TestCase):
    def setUp(self):
        self.job = tempfile.mkdtemp()
        self.repo = os.path.join(self.job, "repo")
        os.makedirs(self.repo)
        git("init", "-q", cwd=self.repo)
        with open(os.path.join(self.repo, "a.py"), "w") as f:
            f.write("a\n")
        git("add", "-A", cwd=self.repo)
        git("commit", "-qm", "base", cwd=self.repo)
        with open(os.path.join(self.repo, "a.py"), "w") as f:
            f.write("mudou\n")
        with open(os.path.join(self.repo, "novo.py"), "w") as f:
            f.write("novo\n")
        self.task = {"step": "gates", "key": "gates-0", "job": {"id": 7, "agent": "simulado"}, "revisor": {"key": "critique-paralelo", "prompt": "p"}}
        self.logs = []

    def test_copia_tem_o_que_o_agente_deixou_e_o_indice_do_job_nao_muda(self):
        vistos = {}

        def critique(sub, log):
            vistos["pasta"] = sub["_pasta"]
            with open(os.path.join(sub["_pasta"], "a.py")) as f:
                vistos["a"] = f.read()
            vistos["novo"] = os.path.exists(os.path.join(sub["_pasta"], "novo.py"))
            vistos["sub"] = sub
            return {"veredito": "aprovar", "resumo": "", "achados": []}
        r = paralelo.Revisor(self.task, self.repo, self.logs.append, critique)
        out = r.fim(True)
        self.assertEqual(out["veredito"], "aprovar")
        self.assertEqual((vistos["a"], vistos["novo"]), ("mudou\n", True))
        self.assertEqual(vistos["pasta"], os.path.join(self.job, "revisao"))
        self.assertEqual((vistos["sub"]["step"], vistos["sub"]["key"], vistos["sub"]["sem_visual"]), ("critique", "critique-paralelo", True))
        self.assertNotIn("revisor", vistos["sub"])
        # O índice do job ficou como estava (nada adicionado) e a cópia saiu.
        self.assertEqual(git("diff", "--cached", "--name-only", cwd=self.repo), "")
        self.assertFalse(os.path.exists(vistos["pasta"]))

    def test_gates_reprovados_param_o_revisor(self):
        comecou = threading.Event()

        def critique(sub, log):
            comecou.set()
            while not util.cancelled():
                threading.Event().wait(0.05)
            raise util.Cancelled("parado")
        r = paralelo.Revisor(self.task, self.repo, self.logs.append, critique)
        comecou.wait(5)
        out = r.fim(False)
        self.assertEqual(out["descartada"], "os gates falharam")
        self.assertFalse(r.thread.is_alive())

    def test_o_primeiro_gate_reprovado_para_o_revisor_sem_esperar_o_resto(self):
        # DW3, 7 dias até 08/11: US$ 21 dos US$ 45 dos gates foram de Revisores em rodadas cujos gates falharam.
        comecou, parou = threading.Event(), threading.Event()

        def critique(sub, log):
            comecou.set()
            while not util.cancelled():
                threading.Event().wait(0.05)
            parou.set()
            raise util.Cancelled("parado")

        def gates(t, log, upload, ao_smoke=None, ao_falhar=None):
            self.assertTrue(comecou.wait(5))
            ao_falhar("tests/g1")
            ao_falhar("contract_run")  # só o primeiro conta
            # O resto dos gates (o contrato) ainda roda, com o Revisor já parado.
            self.assertTrue(parou.wait(5))
            return {"ok": False, "gates": {"tests": {"ok": False}}}
        with mock.patch.object(steps, "workdir", return_value=self.repo), \
                mock.patch.object(steps, "_step_gates", side_effect=gates), \
                mock.patch.object(steps, "step_critique", side_effect=critique):
            r = steps.step_gates(self.task, self.logs.append, lambda *a: None)
        self.assertEqual(r["revisao"]["descartada"], "os gates falharam")
        self.assertEqual((r["revisao"]["parada_no_gate"], r["revisao"]["comecou"]), ("tests/g1", True))
        self.assertEqual(sum("o Revisor para agora" in l for l in self.logs), 1, self.logs)
        self.assertTrue(any("tests/g1" in l for l in self.logs))
        self.assertFalse(os.path.exists(os.path.join(self.job, "revisao")))

    def test_gate_reprovado_antes_do_smoke_nao_comeca_o_revisor(self):
        chamado = threading.Event()
        critique = lambda sub, log: chamado.set() or {"veredito": "aprovar", "resumo": "", "achados": []}
        r = paralelo.Revisor(self.task, self.repo, self.logs.append, critique, adiar=True)
        r.gate_falhou("contract_lint")
        r.comecar({"ok": True})
        self.assertFalse(r.comecou)
        out = r.fim(False)
        self.assertEqual((out["descartada"], out["parada_no_gate"], out["comecou"]), ("os gates falharam", "contract_lint", False))
        self.assertTrue(any("nem começou: o gate contract_lint reprovou" in l for l in self.logs), self.logs)
        self.assertFalse(chamado.is_set())

    def test_step_gates_leva_a_revisao_no_resultado(self):
        critique = lambda sub, log: {"veredito": "mudar", "resumo": "", "achados": [{"gravidade": "bloqueante"}]}
        with mock.patch.object(steps, "workdir", return_value=self.repo), \
                mock.patch.object(steps, "_step_gates", return_value={"ok": True, "gates": {}}), \
                mock.patch.object(steps, "step_critique", side_effect=critique):
            r = steps.step_gates(self.task, self.logs.append, lambda *a: None)
        self.assertEqual(r["revisao"]["veredito"], "mudar")
        with mock.patch.object(steps, "workdir", return_value=self.repo), \
                mock.patch.object(steps, "_step_gates", return_value={"ok": True, "gates": {}}):
            r = steps.step_gates({k: v for k, v in self.task.items() if k != "revisor"}, self.logs.append, lambda *a: None)
        self.assertNotIn("revisao", r)

    def test_com_smoke_o_revisor_espera_o_smoke_passar(self):
        # DW3, 05/11: no 423 o smoke falhou em 11 de 12 rodadas e o Revisor de cada uma (444 s) foi descartado.
        chamado = threading.Event()
        critique = lambda sub, log: chamado.set() or {"veredito": "aprovar", "resumo": "", "achados": []}
        task = {**self.task, "smoke_antes": True}

        def smoke_falha(t, log, upload, ao_smoke=None, ao_falhar=None):
            return {"ok": False, "gates": {"smoke": {"ok": False}}}
        with mock.patch.object(steps, "workdir", return_value=self.repo), \
                mock.patch.object(steps, "_step_gates", side_effect=smoke_falha), \
                mock.patch.object(steps, "step_critique", side_effect=critique):
            r = steps.step_gates(task, self.logs.append, lambda *a: None)
        self.assertFalse(chamado.is_set())
        self.assertEqual(r["revisao"]["descartada"], "os gates falharam")
        self.assertTrue(any("nem começou" in l for l in self.logs), self.logs)
        self.assertFalse(os.path.exists(os.path.join(self.job, "revisao")))

        vistos = {}

        def smoke_passa(t, log, upload, ao_smoke=None, ao_falhar=None):
            # O Revisor só começa quando o smoke passou, e lê a cópia de antes dos gates.
            vistos["antes"] = chamado.is_set()
            with open(os.path.join(self.repo, "a.py"), "w") as f:
                f.write("o smoke gravou\n")
            ao_smoke()
            return {"ok": True, "gates": {}}

        def critique_le(sub, log):
            with open(os.path.join(sub["_pasta"], "a.py")) as f:
                vistos["a"] = f.read()
            chamado.set()
            return {"veredito": "aprovar", "resumo": "", "achados": []}
        with mock.patch.object(steps, "workdir", return_value=self.repo), \
                mock.patch.object(steps, "_step_gates", side_effect=smoke_passa), \
                mock.patch.object(steps, "step_critique", side_effect=critique_le):
            r = steps.step_gates(task, self.logs.append, lambda *a: None)
        self.assertEqual((vistos["antes"], vistos["a"], r["revisao"]["veredito"]), (False, "mudou\n", "aprovar"))

    def test_o_revisor_le_a_evidencia_que_o_smoke_gravou_agora(self):
        # DW3, 06/11: no gates-25 do 423 o smoke passou com as 4 trocas, o Revisor leu a evidência antiga do Fixer e pediu
        # mudança (um fix a mais).
        import time
        evid = os.path.join(self.repo, "evid")
        os.makedirs(evid)
        with open(os.path.join(evid, "r.json"), "w") as f:
            f.write('{"resultado": "nao_alcancado"}')  # a evidência velha que o Fixer deixou
        vistos = {}

        def smoke_passa(t, log, upload, ao_smoke=None, ao_falhar=None):
            inicio = time.time()
            with open(os.path.join(evid, "r.json"), "w") as f:
                f.write('{"resultado": "ok", "trocas": 4}')
            with open(os.path.join(evid, "tela2.png"), "wb") as f:
                f.write(b"png")
            ao_smoke({"ok": True, "exitCode": 0, "output": "4 trocas nas duas telas", "evidencias": ["evid/r.json"], "inicio": inicio})
            return {"ok": True, "gates": {}}

        def critique_le(sub, log):
            with open(os.path.join(sub["_pasta"], "evid", "r.json")) as f:
                vistos["r"] = f.read()
            vistos["png"] = os.path.exists(os.path.join(sub["_pasta"], "evid", "tela2.png"))
            vistos["smoke"] = sub.get("smoke_rodada")
            return {"veredito": "aprovar", "resumo": "", "achados": []}
        with mock.patch.object(steps, "workdir", return_value=self.repo), \
                mock.patch.object(steps, "_step_gates", side_effect=smoke_passa), \
                mock.patch.object(steps, "step_critique", side_effect=critique_le):
            steps.step_gates({**self.task, "smoke_antes": True}, self.logs.append, lambda *a: None)
        self.assertIn('"trocas": 4', vistos["r"])
        self.assertTrue(vistos["png"])
        self.assertEqual(sorted(vistos["smoke"]["evidencias"]), ["evid/r.json", "evid/tela2.png"])
        texto = steps.smoke_da_rodada(vistos["smoke"])
        self.assertIn("vale o smoke", texto)
        self.assertIn("4 trocas nas duas telas", texto)
        self.assertEqual(steps.smoke_da_rodada(None), "")

    def test_sem_smoke_o_revisor_comeca_junto(self):
        comecou = threading.Event()
        critique = lambda sub, log: comecou.set() or {"veredito": "aprovar", "resumo": "", "achados": []}

        def gates(t, log, upload, ao_smoke=None, ao_falhar=None):
            self.assertTrue(comecou.wait(5))
            return {"ok": True, "gates": {}}
        with mock.patch.object(steps, "workdir", return_value=self.repo), \
                mock.patch.object(steps, "_step_gates", side_effect=gates), \
                mock.patch.object(steps, "step_critique", side_effect=critique):
            r = steps.step_gates(self.task, self.logs.append, lambda *a: None)
        self.assertEqual(r["revisao"]["veredito"], "aprovar")

    def test_so_visual_sem_midia_nem_tela_nao_chama_o_agente(self):
        task = {"step": "critique", "so_visual": True, "criterio": "a RAM em 0x80 vale 3", "job": {"id": 7, "agent": "opencode"},
                "repo": {"default_branch": "main"}, "prompt": "{{diff}}{{visual}}{{foco}}"}
        base = git("rev-parse", "HEAD", cwd=self.repo).strip()
        with mock.patch.object(steps, "workdir", return_value=self.repo), mock.patch.object(steps, "base_do_item", return_value=base), \
                mock.patch.object(steps, "_revisar") as agente:
            r = steps.step_critique(task, self.logs.append)
        agente.assert_not_called()
        self.assertEqual((r["veredito"], r["so_visual"]), ("aprovar", True))


if __name__ == "__main__":
    unittest.main()

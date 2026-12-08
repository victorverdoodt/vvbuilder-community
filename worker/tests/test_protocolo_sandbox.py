"""O protocolo do sandbox (inside.emit, sandbox._run_step) com um aviso sem fim de linha no mesmo cano (job #301).

O stdout e o stderr do `docker exec` chegam juntos ao worker. O aviso da auditoria do tenant saía em duas escritas (o
texto e o \\n), e o resultado do passo entrou entre elas: a linha começou com o aviso, o worker não a reconheceu e o job
falhou com "o sandbox saiu com 0 sem devolver o resultado".
"""

import io
import json
import subprocess
import sys
import unittest
from unittest import mock

from vvbuilder_worker import sandbox, steps, tenant

NONCE = "ab" * 16

# O lado de dentro de mentira: o aviso sem \n no stderr, o resultado no stdout, e o \n do aviso depois.
INSIDE = """import json, sys
data = json.load(sys.stdin)
sys.stderr.write("[tenant] auditoria falhou (evidence.done): HTTP 403 em http://localhost:8080/api/v1/audit/events: ")
sys.stderr.flush()
sys.stdout.write(json.dumps({"n": data["nonce"], "t": "log", "line": "antes"}) + "\\n")
sys.stdout.write(json.dumps({"n": data["nonce"], "t": "result", "value": {"files": ["a.py"]}}) + "\\n")
sys.stdout.flush()
sys.stderr.write("\\n")
sys.stderr.flush()
"""


class LinhaDoProtocolo(unittest.TestCase):
    def msg(self, **campos):
        return json.dumps({"n": NONCE, "t": "result", **campos}, ensure_ascii=False)

    def test_linha_inteira(self):
        self.assertEqual(sandbox.linha_do_protocolo(self.msg(value=1), NONCE), ("", {"n": NONCE, "t": "result", "value": 1}))

    def test_aviso_colado_antes_da_mensagem(self):
        antes = "[sandbox] [tenant] auditoria falhou (evidence.done): HTTP 403 em http://x/api/v1/audit/events: "
        prefixo, msg = sandbox.linha_do_protocolo(antes + self.msg(value={"ok": True}), NONCE)
        self.assertEqual(prefixo, antes)
        self.assertEqual(msg["value"], {"ok": True})

    def test_sem_mensagem_ou_com_outro_nonce(self):
        self.assertEqual(sandbox.linha_do_protocolo("um print qualquer", NONCE), ("um print qualquer", None))
        outro = json.dumps({"n": "cd" * 16, "t": "result"})
        self.assertEqual(sandbox.linha_do_protocolo(outro, NONCE), (outro, None))

    def test_mensagem_cortada_e_so_log(self):
        linha = self.msg(value="x")[:-3]
        self.assertEqual(sandbox.linha_do_protocolo(linha, NONCE), (linha, None))


class AvisoSemFimDeLinha(unittest.TestCase):
    def test_o_resultado_volta_e_o_aviso_vira_log(self):
        real = subprocess.Popen
        logs = []
        with mock.patch.object(sandbox, "ensure", return_value="vvb-sbx"), mock.patch.object(sandbox, "TokenRefresher"), \
             mock.patch.object(sandbox.subprocess, "Popen", side_effect=lambda *a, **k: real([sys.executable, "-c", INSIDE], **k)):
            valor = sandbox.run_step({"step": "evidence", "job": {"id": 301}}, logs.append, lambda *a: None, lambda _: None, None)
        self.assertEqual(valor, {"files": ["a.py"]})
        self.assertIn("antes", logs)
        self.assertTrue(any("auditoria falhou" in l for l in logs), logs)
        self.assertNotIn("", logs)


class AvisoDaAuditoria(unittest.TestCase):
    def test_uma_escrita_so_terminada_em_fim_de_linha(self):
        t = tenant.TenantClient("http://cp", "", "", "")
        err = io.StringIO()
        with mock.patch.object(t, "call", side_effect=RuntimeError("HTTP 403 em http://cp/api/v1/audit/events:\n{}")), \
             mock.patch.object(tenant.sys, "stderr", err), mock.patch.object(err, "write", wraps=err.write) as escrita:
            t.audit("proj", "evidence.done")
        self.assertEqual(escrita.call_count, 1)
        texto = err.getvalue()
        self.assertTrue(texto.startswith("[tenant] auditoria falhou (evidence.done): HTTP 403"), texto)
        self.assertEqual(texto.count("\n"), 1)
        self.assertTrue(texto.endswith("\n"))


class AuditoriaSemProjetoNoVVPost(unittest.TestCase):
    def task(self, vvpost=None):
        return {"job": {"id": 301, "repo": "victorverdoodt/dw3-online", "agent": "claude"},
                "repo": {"name": "victorverdoodt/dw3-online", **({"vvpost": vvpost} if vvpost else {})}}

    def test_repositorio_sem_projeto_nao_chama_o_control_plane(self):
        t = mock.Mock()
        with mock.patch.object(steps, "tenant", return_value=t), mock.patch.object(steps, "project_for_repo", return_value=None):
            steps.audit(self.task(), "evidence.done", files=1)
        t.audit.assert_not_called()

    def test_projeto_do_painel_audita(self):
        t = mock.Mock()
        with mock.patch.object(steps, "tenant", return_value=t), mock.patch.object(steps, "project_for_repo", return_value=None):
            steps.audit(self.task({"project": "dw3"}), "evidence.done", files=1)
        t.audit.assert_called_once()
        self.assertEqual(t.audit.call_args.args[:2], ("dw3", "evidence.done"))


if __name__ == "__main__":
    unittest.main()


# O lado de dentro de verdade, com o passo trocado por um que devolve se a nota viva está ligada nesta thread.
DENTRO_NOTA = """import io, json, os, sys, tempfile
os.environ["WORKER_DATA"] = tempfile.mkdtemp()
from vvbuilder_worker import inside, notas_gerente, steps
steps.dispatch = lambda task, log, upload: {"viva": bool(getattr(notas_gerente._local, "viva", False))}
sys.stdin = io.StringIO(json.dumps({"nonce": "%s", "task": {"step": "fix", "nota_viva": True, "job": {"id": 7}}}))
inside.main()
"""


class NotaVivaNoSandbox(unittest.TestCase):
    def test_o_lado_de_dentro_liga_a_nota_viva(self):
        # O agente roda dentro do sandbox: a nota viva tem de estar ligada lá, não só no worker de fora (fix-18 do 423).
        r = subprocess.run([sys.executable, "-c", DENTRO_NOTA % NONCE], capture_output=True, text=True, timeout=60)
        msgs = [m for _, m in (sandbox.linha_do_protocolo(l, NONCE) for l in r.stdout.splitlines()) if m]
        self.assertEqual([m["value"] for m in msgs if m["t"] == "result"], [{"viva": True}], r.stderr[-2000:])

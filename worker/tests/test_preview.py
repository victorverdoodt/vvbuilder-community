import os
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import json
import urllib.request
import uuid
from pathlib import Path
from vvbuilder_worker import preview as p


class Preview(unittest.TestCase):
    def test_reject(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for field in ["privileged: true", "network_mode: host", "volumes: [/tmp:/data]",
                          "environment: {SECRET: abc}", "depends_on: [app]", "build: ../"]:
                (root / "compose.yaml").write_text("services:\n  app:\n    build: .\n    " + field)
                with self.assertRaises(ValueError):
                    p.plan(root)

    def test_expiry(self):
        name = "vvb-dev-" + "a" * 24
        payload = json.dumps({p.LABEL: name, p.LABEL + ".until": "1"})
        with patch.object(p, "docker", side_effect=["gone current", payload, payload]), \
                patch.object(p, "resources", return_value=([], ["current"], [])), patch.object(p, "destroy") as drop:
            p.expire()
            drop.assert_called_once_with(name)

    def test_privacy(self):
        self.assertEqual(p.sanitize("ok\nAuthorization: Bearer abc"), "ok\n[ocultado]")
        self.assertNotEqual(p.project({"repo": {"name": "a"}}), p.project({"repo": {"name": "b"}}))

    @unittest.skipUnless(os.getenv("VV_TEST_CONTAINER"), "needs Docker")
    def test_stack(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "Dockerfile").write_text("FROM python:3.12-slim\nRUN uname -r > /kernel-do-build\nUSER 65532\nHEALTHCHECK CMD python -c \"import socket,urllib.request as r;socket.create_connection(('cache',6379),1);socket.create_connection(('db',5432),1);r.urlopen('http://side:9000');r.urlopen('http://127.0.0.1:8080')\"\nCMD echo online; echo preview >/tmp/index.html; python -m http.server 8080 -d /tmp\n")
            (root / "compose.yaml").write_text("""services:
  app:
    build: .
    depends_on: [side, db, cache]
    expose: [8080]
  db:
    image: postgres:16-alpine
  cache:
    image: redis:7-alpine
  side:
    image: python:3.12-slim
    command: ["sh", "-c", "echo side >/tmp/index.html; python -m http.server 9000 -d /tmp"]
""")
            def git(*args):
                subprocess.check_call(["git", "-C", d, *args])
            git("init", "-q")
            git("add", ".")
            git("-c", "user.email=a@b.c", "-c", "user.name=test", "commit", "-qm", "start")
            task = {"repo": {"name": uuid.uuid4().hex}}
            def op(action):
                task["preview"] = {"action": action, "port": 8080, "minutes": 5}
                ok, text = p.operate(task, root, print)
                self.assertTrue(ok, text)
                return text
            try:
                url = re.search("http://127[.0-9]+:[0-9]+", op("start")).group()
                print(url)
                self.assertIn("healthy", op("status"))
                ids = p.resources(p.project(task))[0]
                if p.previa_isolada.isolado():
                    # Todo contêiner da prévia no gVisor, e os RUN do build também (o kernel do gVisor, não o do host).
                    for ident in ids:
                        self.assertEqual(p.docker("inspect", "-f", "{{.HostConfig.Runtime}}", ident), p.previa_isolada.RUNTIME)
                    app = next(i for i in ids if p.docker("inspect", "-f", '{{index .Config.Labels "vvbuilder.preview.service"}}', i) == "app")
                    self.assertNotEqual(p.docker("exec", app, "cat", "/kernel-do-build"), os.uname().release)
                self.assertIn("online", op("logs"))
                with urllib.request.urlopen(url, timeout=6) as res:
                    self.assertEqual(res.read().strip(), b"preview")
                op("stop")
                op("restart")
            finally:
                op("destroy")
                self.assertEqual(p.resources(p.project(task)), ([], [], []))

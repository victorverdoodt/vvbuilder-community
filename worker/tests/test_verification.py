import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vvbuilder_worker import verification as v


class Verification(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.git("init", "-q")
        self.dockerfile = self.repo / "Dockerfile"
        self.dockerfile.write_text("FROM alpine:3\nUSER 65532\nHEALTHCHECK CMD test -f /tmp/ready\nCMD touch /tmp/ready && sleep 60\n")
        self.git("add", ".")
        self.git("-c", "user.email=test@example.org", "-c", "user.name=Test", "commit", "-qm", "initial")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo).decode().strip()

    def test_index(self):
        before = self.git("write-tree")
        (self.repo / "extra").write_text("new")
        self.assertNotEqual(before, v.snapshot(self.repo))
        self.assertEqual(before, self.git("write-tree"))

    def test_unavailable_blocks_push(self):
        with patch.object(v.security_review, "KIT", self.repo):
            with self.assertRaises(RuntimeError):
                v.before_push({"required_checks": {"security": {"controls": ["baseline"]}}},
                              self.repo, self.git("rev-parse", "HEAD"), print)

    def test_cleanup(self):
        with patch.object(v, "docker", side_effect=[OSError(), None, None]) as docker, \
                patch.object(v.previa_isolada, "exigir"), patch.object(v.previa_isolada, "construir") as build:
            self.assertEqual(v.healthcheck(self.repo, v.snapshot(self.repo)), "início indisponível")
            build.assert_called_once()
            self.assertEqual([x.args[0] for x in docker.call_args_list], ["run", "rm", "image"])
            self.assertIn("--runtime=runsc", docker.call_args_list[0].args)

    def test_sem_gvisor_nao_constroi(self):
        with patch.object(v.previa_isolada, "docker", return_value='{"runc":{}}'), \
                patch.object(v.previa_isolada, "construir") as build, patch.object(v, "docker"):
            self.assertIn("runsc", v.healthcheck(self.repo, v.snapshot(self.repo)))
            build.assert_not_called()

    @unittest.skipUnless(os.getenv("VV_TEST_CONTAINER"), "needs Docker")
    def test_runtime(self):
        self.assertEqual(v.healthcheck(self.repo, v.snapshot(self.repo)), "passed")

    def test_levels(self):
        levels = [{"severity": x} for x in ("medium", "HIGH", None)]
        self.assertEqual(v.security_review.blocking(levels, "high"), levels[1:])
        self.assertEqual(v.security_review.blocking(levels, "critical"), levels[2:])

    def test_baseline(self):
        (self.repo / "check.py").write_text('print(\'{"findings":[{"severity":"medium"}],"checks":[{"name":"node-lock","passed":false}]}\')')
        with patch.object(v.security_review, "KIT", self.repo):
            sha = self.git("rev-parse", "HEAD")
            self.assertEqual(v.security_review.recheck(self.repo, sha, "baseline")["status"], "failed")
            self.assertEqual(v.security_review.recheck(self.repo, sha, "baseline", "high")["status"], "passed")

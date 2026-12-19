import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from vvbuilder_worker import security_review as sec


class Revalidation(unittest.TestCase):
    def test_commit_not_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args]).decode().strip()
            git("init", "-q")
            (root / "check.py").write_text('import json, pathlib\nprint(json.dumps({"checks":[{"name":"env-ignore","passed":pathlib.Path("test").read_text()=="ok"}],"findings":[]}))')
            (root / "test").write_text("ok")
            git("add", "test")
            git("-c", "user.name=test", "-c", "user.email=test@example.org", "commit", "-qm", "fixture")
            sha = git("rev-parse", "HEAD")
            (root / "test").write_text("changed")
            with patch.object(sec, "KIT", root):
                self.assertEqual(sec.recheck(tmp, sha, "env-ignore")["status"], "passed")
                self.assertEqual(sec.recheck(tmp, sha, "node-lock")["status"], "unavailable")
                self.assertEqual(sec.recheck(tmp, sha, "unknown")["status"], "unavailable")
                self.assertEqual(sec.recheck(tmp, "HEAD", "env-ignore")["status"], "unavailable")

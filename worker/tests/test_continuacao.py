"""Continuação no PR (orchestrator conversa.py): o job parte da branch do job anterior e entrega nela.

    cd worker && python3 -m unittest discover tests
"""

import os
import subprocess
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import steps


class Branch(unittest.TestCase):
    def test_so_branch_de_job(self):
        self.assertEqual(steps.branch({"id": 9}), "vvbuilder/job-9")
        self.assertEqual(steps.branch({"id": 9, "continue_from": "vvbuilder/job-5"}), "vvbuilder/job-5")
        for ruim in ("main", "vvbuilder/job-5; rm -rf /", "../x", ""):
            self.assertEqual(steps.branch({"id": 9, "continue_from": ruim}), "vvbuilder/job-9")

    def test_pasta_parte_da_branch_anterior(self):
        with tempfile.TemporaryDirectory() as d:
            env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
            src = os.path.join(d, "src")
            os.makedirs(src)
            run = lambda *a: subprocess.run(["git", *a], cwd=src, env=env, check=True, capture_output=True)
            run("init", "-q", "-b", "main")
            open(os.path.join(src, "a.txt"), "w").write("base\n")
            run("add", "-A"); run("commit", "-q", "-m", "base")
            run("checkout", "-q", "-b", "vvbuilder/job-5")
            open(os.path.join(src, "a.txt"), "w").write("do job 5\n")
            run("commit", "-q", "-am", "job 5"); run("checkout", "-q", "main")
            bare = os.path.join(d, "r.git")
            subprocess.run(["git", "clone", "-q", "--bare", src, bare], check=True, capture_output=True)
            task = {"job": {"id": 9, "continue_from": "vvbuilder/job-5"},
                    "repo": {"kind": "git", "clone_url": bare, "default_branch": "main", "name": "acme/api"}}
            with mock.patch.object(steps, "DATA", d), mock.patch.object(steps.screenshots, "ignore_request"):
                repo = steps.workdir(task)
            self.assertEqual(open(os.path.join(repo, "a.txt")).read(), "do job 5\n")
            head = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
            self.assertEqual(head, "vvbuilder/job-5")


if __name__ == "__main__":
    unittest.main()

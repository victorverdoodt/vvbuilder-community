"""A issue de origem fecha quando o PR do job entra no repositório: o "Closes #N" do PR só fecha num merge na branch
padrão, e com deploy por branch o PR entra na develop. Sem banco (o db e o GitHub são trocados por dublês):

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from app import graph, tickets
from extensao import so_vvcloud, vvcloud

pipeline = vvcloud("pipeline")

ISSUE = {"kind": "github_issues", "source_id": 1, "external_id": "#73", "url": "https://github.com/acme/api/issues/73"}


class FecharTicket(unittest.TestCase):
    def close(self, ticket: dict | None, falha: Exception | None = None):
        logs = []
        with mock.patch.object(tickets.db, "one", return_value={"ticket": ticket, "connection_id": 5, "full_name": "acme/api"}), \
             mock.patch.object(tickets.db, "log", side_effect=lambda *a: logs.append(a)), \
             mock.patch.object(tickets.github, "close_issue", side_effect=falha) as close_issue:
            tickets.close(7)
        return close_issue, logs

    def test_issue_do_github_fecha(self):
        close_issue, _ = self.close(ISSUE)
        close_issue.assert_called_once_with(5, "acme/api", 73)

    def test_outros_trackers_e_job_sem_ticket_nao_mexem(self):
        for ticket in ({"kind": "jira", "source_id": 2, "external_id": "ENG-1"}, {"kind": "merge_conflict"}, None):
            close_issue, _ = self.close(ticket)
            close_issue.assert_not_called()

    def test_falha_no_github_nao_derruba_o_job(self):
        _, logs = self.close(ISSUE, tickets.github.GitHubError("403"))
        self.assertIn("não fechou o ticket do job #7", logs[0][1])


@so_vvcloud
class PromoverFecha(unittest.TestCase):
    REPO = {"id": 3, "connection_id": 5, "full_name": "acme/api", "default_branch": "main"}

    def promote(self, delivery: dict):
        with mock.patch.object(graph.db, "one", return_value={"ticket": ISSUE}), \
             mock.patch.object(graph.db, "event"), mock.patch.object(graph.db, "set_job"), \
             mock.patch.object(graph.github, "merge_pull_request", return_value={"sha": "abc"}) as merge, \
             mock.patch.object(graph.github, "open_pull_request", return_value={"number": 79}), \
             mock.patch.object(pipeline, "mark_deployed"), \
             mock.patch.object(graph.tickets, "notify"), \
             mock.patch.object(graph.tickets, "close") as close:
            graph.promote({"id": 140, "title": "t"}, self.REPO, delivery, {"staging": "develop", "production": "main"})
        return merge, close

    def test_pr_juntado_na_develop_fecha_a_issue(self):
        merge, close = self.promote({"pr_number": 78, "pr_url": "https://github.com/acme/api/pull/78"})
        self.assertEqual(merge.call_args_list[0].args[2], 78)
        close.assert_called_once_with(140)

    def test_sem_pr_do_job_nao_fecha(self):
        _, close = self.promote({})
        close.assert_not_called()


if __name__ == "__main__":
    unittest.main()

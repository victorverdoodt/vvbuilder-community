import unittest
from unittest.mock import patch
from app import api_jobs as api


class SecurityIntegration(unittest.TestCase):
    def test_control_enum(self):
        fields = dict(repo="fixture", title="test", issue="example")
        self.assertEqual(api.JobInput(**fields, security_control="osv").security_control, "osv")
        with self.assertRaises(ValueError):
            api.JobInput(**fields, security_control="other")

    def test_page(self):
        with patch.object(api.db, "one", return_value={"id": 5}), patch.object(api.db, "q", return_value=[{"id": i} for i in range(101)]) as query:
            data = api.security_history(5, 17)
            self.assertTrue(data["more"])
            self.assertEqual(len(data["events"]), 100)
            self.assertEqual(query.call_args_list[0].args[1:], (5, 17))
            self.assertNotIn("text", query.call_args_list[0].args[0])

    def test_dispatch_control_at_delivery(self):
        from app import graph, grafo_entrega
        job = dict(id=8, repo="fixture", security_control="env-ignore")
        with patch.object(graph.db, "one", side_effect=[job, None]) as query, \
             patch.object(graph, "continuacao_sem_pr", return_value=None), \
             patch.object(graph, "dispatch", side_effect=RuntimeError("dispatched")) as dispatch:
            with self.assertRaisesRegex(RuntimeError, "dispatched"):
                grafo_entrega.deliver({"job_id": 8, "approval": {"by": "test"}})
            self.assertIn("security_control", query.call_args_list[0].args[0])
            self.assertEqual(dispatch.call_args.args[3]["security_control"], "env-ignore")

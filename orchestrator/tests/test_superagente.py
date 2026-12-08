"""O que veio do estudo do superagente da DeepSeek: "Pedir mudança" na revisão do painel (a nota vai para o Fixer) e o
job que para quando a issue fecha ou uma pessoa abre um PR com a mesma correção. Sem banco (db e GitHub são dublês):

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from app import github, graph, hooks, tickets

JOB = {"id": 7, "title": "t", "issue": "i", "repo": "r", "require_approval": False, "max_fixes": 2, "agent": "claude-code"}
ISSUE = {"kind": "github_issues", "source_id": 1, "external_id": "#12"}


class PedirMudanca(unittest.TestCase):
    def review(self, state: dict, decision: dict, ticket: dict | None = None, outro: dict | None = None):
        events = []
        with mock.patch.object(graph, "job_of", return_value=JOB), \
             mock.patch.object(graph.db, "one", return_value={"ticket": ticket or {}}), \
             mock.patch.object(graph.db, "event", side_effect=lambda *a: events.append(a)), mock.patch.object(graph.db, "set_job"), \
             mock.patch.object(graph.esteira, "regras", return_value={"auto_approve_score": 90}), \
             mock.patch.object(graph, "pr_de_outra_pessoa", return_value=outro), \
             mock.patch.object(graph, "interrupt", return_value=decision) as interrupt:
            out = graph.review({"job_id": 7, "score": 95, "gates": {"ok": True}, **state})
        return out, interrupt, events

    def test_pedido_de_mudanca_vai_para_o_fixer(self):
        # Sem pedido anterior, score 95 com require_approval=False aprova sem perguntar.
        out, _, _ = self.review({}, {"approved": False})
        self.assertTrue(out["approval"]["approved"])
        out, interrupt, _ = self.review({"human_review": True}, {"approved": False, "changes": True, "note": "trate o 404", "by": "victor"})
        interrupt.assert_called_once()
        self.assertEqual(out["human_changes"], "trate o 404")
        self.assertTrue(out["human_review"])
        self.assertEqual(graph.after_review({"gates": {"ok": True}, **out}), "fix")

    def test_depois_de_um_pedido_nao_aprova_sozinho(self):
        _, interrupt, events = self.review({"human_review": True}, {"approved": True, "by": "victor"})
        interrupt.assert_called_once()
        self.assertTrue(any("pediu mudança" in e[2] for e in events))

    def test_recusar_e_aprovar_seguem_iguais(self):
        self.assertEqual(graph.after_review({"gates": {"ok": True}, "approval": {"approved": False}}), "rejected")
        self.assertEqual(graph.after_review({"gates": {"ok": True}, "approval": {"approved": True}}), "deliver")
        self.assertEqual(graph.after_review({"gates": {"ok": False}, "human_changes": "x"}), "gates_failed")

    def test_fixer_recebe_a_nota_e_limpa(self):
        calls = []
        state = {"job_id": 7, "gates": {"ok": True}, "critique": {"findings": [{"gravidade": "bloqueante", "texto": "achado-do-revisor"}]},
                 "human_changes": "trate o 404", "approval": {"by": "victor", "changes": True}, "fixes": 2}
        with mock.patch.object(graph, "job_of", return_value=JOB), \
             mock.patch.object(graph, "dispatch", side_effect=lambda *a, **k: calls.append(a) or {"summary": "feito"}), \
             mock.patch.object(graph, "guarded", return_value=[]):
            out = graph.fix(state)
        failures = calls[0][3]["failures"]
        self.assertIn("trate o 404", failures)
        self.assertIn("victor", failures)
        self.assertNotIn("achado-do-revisor", failures)
        self.assertEqual(out["human_changes"], "")
        self.assertEqual(out["attempts"][-1]["reason"], "o pedido de mudança da revisão")


class PrDeOutraPessoa(unittest.TestCase):
    def test_pr_de_pessoa_para_o_job(self):
        outro = {"number": 30, "author": "ana"}
        out, interrupt, _ = PedirMudanca.review(PedirMudanca(), {}, {"approved": True}, ISSUE, outro)
        interrupt.assert_not_called()
        self.assertEqual(graph.after_review({"gates": {"ok": True}, **out}), "superseded")
        with mock.patch.object(graph.db, "set_job") as set_job, mock.patch.object(graph.db, "event"), \
             mock.patch.object(graph.tickets, "notify") as notify:
            graph.superseded({"job_id": 7, "superseded": outro})
        self.assertEqual(set_job.call_args.kwargs["status"], "cancelled")
        self.assertIn("#30 de @ana", notify.call_args.args[1])

    def prs(self, lista: list):
        with mock.patch.object(github, "installation_token", return_value="t"), mock.patch.object(github, "call", return_value=lista):
            return github.pr_que_fecha(5, "acme/api", 12)

    def test_palavras_que_fecham(self):
        pessoa = {"login": "ana", "type": "User"}
        self.assertEqual(self.prs([{"number": 30, "body": "Fixes #12", "user": pessoa}])["number"], 30)
        self.assertEqual(self.prs([{"number": 31, "title": "resolves: #12 e mais", "user": pessoa}])["number"], 31)
        self.assertIsNone(self.prs([{"number": 32, "body": "Closes #123", "user": pessoa}]))
        self.assertIsNone(self.prs([{"number": 33, "body": "ver #12", "user": pessoa}]))

    def test_bot_e_o_proprio_app_ficam_de_fora(self):
        self.assertIsNone(self.prs([{"number": 30, "body": "Closes #12", "user": {"login": "vvbuilder[bot]", "type": "Bot"}}]))
        self.assertIsNone(self.prs([{"number": 30, "body": "Closes #12", "user": {"login": "renovate", "type": "Bot"}}]))


class IssueFechada(unittest.TestCase):
    def closed(self, jobs: list, pr_state: str = "open"):
        with mock.patch.object(tickets.db, "q", return_value=jobs), \
             mock.patch.object(tickets, "cancel_job") as cancel, \
             mock.patch.object(tickets.db, "event"), mock.patch.object(tickets.db, "log"), \
             mock.patch.object(tickets.github, "pull_request", return_value={"state": pr_state}), \
             mock.patch.object(tickets.github, "comment") as comment, \
             mock.patch.object(tickets.github, "close_pull_request") as close_pr:
            touched = tickets.issue_closed(5, "acme/api", {"number": 12}, "ana")
        return touched, cancel, comment, close_pr

    def test_job_rodando_e_cancelado(self):
        touched, cancel, _, close_pr = self.closed([{"id": 7, "status": "running", "result": {}}])
        self.assertEqual(touched, [7])
        self.assertIn("issue #12 foi fechada", cancel.call_args.args[2])
        close_pr.assert_not_called()

    def test_entregue_com_pr_aberto_fecha_o_pr(self):
        touched, _, comment, close_pr = self.closed([{"id": 7, "status": "delivered", "result": {"delivery": {"pr_number": 40}}}])
        self.assertEqual(touched, [7])
        close_pr.assert_called_once_with(5, "acme/api", 40)
        self.assertIn("@ana", comment.call_args.args[3])

    def test_pr_juntado_ou_em_deploy_fica(self):
        for job, state in (({"id": 7, "status": "delivered", "result": {"delivery": {"pr_number": 40}}}, "closed"),
                           ({"id": 7, "status": "delivered", "result": {"delivery": {"pr_number": 40}, "release": {"staging": {}}}}, "open"),
                           ({"id": 7, "status": "rejected", "result": {}}, "open")):
            touched, cancel, _, close_pr = self.closed([job], state)
            self.assertEqual(touched, [])
            cancel.assert_not_called()
            close_pr.assert_not_called()

    def test_fechada_pelo_app_nao_mexe(self):
        with mock.patch.object(tickets, "issue_closed") as closed:
            out = hooks.on_issue(5, "acme/api", {"action": "closed", "issue": {"number": 12}, "sender": {"login": "vvbuilder-acme[bot]"}})
        closed.assert_not_called()
        self.assertEqual(out, {"ignored": "closed by bot"})
        with mock.patch.object(tickets, "issue_closed", return_value=[7]) as closed:
            out = hooks.on_issue(5, "acme/api", {"action": "closed", "issue": {"number": 12}, "sender": {"login": "ana"}})
        self.assertEqual(out, {"closed": [7]})



class PlannerPara(unittest.TestCase):
    """S3: o Planner termina com "Decisão:" (o job espera a resposta) ou "Nada a fazer:" (fecha sem PR)."""

    def test_so_a_ultima_linha_conta(self):
        self.assertEqual(graph.parada_do_plano("li o código\n\nDecisão: botão à esquerda ou à direita?\n"), ("decisao", "botão à esquerda ou à direita?"))
        self.assertEqual(graph.parada_do_plano("**Nada a fazer:** já está feito em src/a.ts"), ("nada", "já está feito em src/a.ts"))
        self.assertIsNone(graph.parada_do_plano("Decisão: usar o helper que existe\n- src/a.ts:1-5\nComplexidade: simples"))
        self.assertIsNone(graph.parada_do_plano(""))

    def run_plan(self, text: str, state: dict | None = None, ticket: dict | None = None):
        calls = []
        with mock.patch.object(graph, "job_of", return_value=JOB), \
             mock.patch.object(graph.db, "one", return_value={"ticket": ticket or {}}), \
             mock.patch.object(graph.db, "merge_result"), mock.patch.object(graph.db, "event"), \
             mock.patch.object(graph.esteira, "regras", return_value={}), \
             mock.patch.object(graph, "dispatch", side_effect=lambda *a, **k: calls.append(a) or {"plan": text}):
            out = graph.plan({"job_id": 7, **(state or {})})
        return out, calls

    def test_decisao_espera_resposta(self):
        out, _ = self.run_plan("Decisão: qual texto?")
        self.assertEqual(graph.after_plan(out), "question")
        out, _ = self.run_plan("Nada a fazer: não reproduz")
        self.assertEqual(graph.after_plan(out), "nothing")
        out, _ = self.run_plan("- a.ts:1-2\nComplexidade: simples")
        self.assertEqual(graph.after_plan(out), "code")

    def test_resposta_volta_ao_planner_e_teto_de_perguntas(self):
        answers = [{"question": "q1", "answer": "a1", "by": "victor"}]
        out, calls = self.run_plan("Decisão: outra?", {"answers": answers})
        self.assertEqual(calls[0][1], "plan-1")
        self.assertIn("Resposta (victor): a1", calls[0][3]["prompt"])
        self.assertEqual(graph.after_plan(out), "question")
        out, calls = self.run_plan("Decisão: mais uma?", {"answers": answers * 2})
        self.assertIn("Não pergunte de novo", calls[0][3]["prompt"])
        self.assertEqual(graph.after_plan(out), "code")

    def test_nada_a_fazer_em_issue_de_pessoa_pergunta_antes(self):
        issue = {"kind": "github_issues"}
        out, _ = self.run_plan("Nada a fazer: não reproduz", ticket=issue)
        self.assertEqual(graph.after_plan(out), "question")
        self.assertIn("não reproduz", out["question"])
        out, _ = self.run_plan("Nada a fazer: não reproduz", {"answers": [{"question": "q", "answer": "pode fechar", "by": "ana"}]}, ticket=issue)
        self.assertEqual(graph.after_plan(out), "nothing")
        with mock.patch.dict(JOB, {"issue": "x\n\nO job #5 desta issue terminou como nothing_to_do. Depois, @ana comentou:\nainda aparece"}):
            out, _ = self.run_plan("Nada a fazer: não reproduz", ticket=issue)
        self.assertEqual(graph.after_plan(out), "nothing")

    def test_benchmark_e_plano_de_projeto_nao_param(self):
        for ticket in ({"kind": "benchmark"}, {"kind": "projeto", "fase": "planejamento"}):
            out, _ = self.run_plan("Decisão: qual?", ticket=ticket)
            self.assertEqual(graph.after_plan(out), "code")

    def test_pergunta_vai_ao_ticket_e_resposta_volta(self):
        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph.db, "merge_result"), \
             mock.patch.object(graph.db, "set_job") as set_job, mock.patch.object(graph.db, "event"), \
             mock.patch.object(graph.tickets, "notify") as notify, \
             mock.patch.object(graph, "interrupt", return_value={"answer": "o da esquerda", "by": "victor"}):
            out = graph.question({"job_id": 7, "question": "esquerda ou direita?"})
        self.assertEqual(set_job.call_args.kwargs["status"], "awaiting_answer")
        self.assertIn("esquerda ou direita?", notify.call_args.args[1])
        self.assertEqual(out["answers"], [{"question": "esquerda ou direita?", "answer": "o da esquerda", "by": "victor"}])

    def test_nada_a_fazer_fecha_sem_pr(self):
        with mock.patch.object(graph.db, "set_job") as set_job, mock.patch.object(graph.db, "merge_result"), \
             mock.patch.object(graph.db, "event"), mock.patch.object(graph.tickets, "notify") as notify:
            graph.nothing({"job_id": 7, "nothing": "já está feito"})
        self.assertEqual(set_job.call_args.kwargs["status"], "nothing_to_do")
        self.assertIn("já está feito", notify.call_args.args[1])


class Continuacao(unittest.TestCase):
    """S1: a continuação no PR pula o Planner e parte da branch do job anterior."""

    def test_sem_plano_e_com_a_branch(self):
        ticket = {"kind": "github_issues", "continuacao": {"job": 5, "pr": 40, "branch": "vvbuilder/job-5", "autor": "victor"}}
        with mock.patch.object(graph.db, "one", return_value={"ticket": ticket}):
            self.assertEqual(graph.plan_step(JOB), "nunca")


if __name__ == "__main__":
    unittest.main()

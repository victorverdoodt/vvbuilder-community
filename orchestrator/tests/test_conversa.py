"""A conversa continua (conversa.py): comentário de pessoa na issue ou no PR de um job chega ao job, conforme a
situação dele. Sem banco (db e GitHub são dublês):

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from app import conversa, esteira, hooks

PESSOA = {"login": "victor", "type": "User"}


def comentario(body: str, pr: bool = False, user: dict | None = None, assoc: str = "OWNER", cid: int = 1, state: str = "open") -> dict:
    issue = {"number": 12, "state": state, **({"pull_request": {}} if pr else {})}
    return {"action": "created", "issue": issue,
            "comment": {"id": cid, "body": body, "user": user or PESSOA, "author_association": assoc, "html_url": "https://x/c"}}


def job(status: str, **extra) -> dict:
    return {"id": 7, "status": status, "title": "Arrumar o 404", "issue": "texto", "repo": "acme/api", "agent": "claude-code",
            "ticket": {"kind": "github_issues", "source_id": 1, "external_id": "#12"}, "result": {}, "repo_id": 3, **extra}


class Receber(unittest.TestCase):
    def receber(self, j: dict | None, payload: dict, event: str = "issue_comment", quem: list | None = None, visto: bool = False,
                aberto: bool = True):
        started, resumed, events = [], [], []
        with mock.patch.object(conversa, "job_da_thread", return_value=j), \
             mock.patch.object(conversa, "pr_aberto", return_value=aberto), \
             mock.patch.object(conversa, "quem_pode", return_value=quem), \
             mock.patch.object(conversa, "_ja_visto", return_value=visto), \
             mock.patch.object(conversa, "contexto") as ctx, \
             mock.patch.object(conversa, "continuar", return_value=9) as cont, \
             mock.patch.object(conversa, "retomar", return_value=10) as ret, \
             mock.patch.object(conversa.db, "event", side_effect=lambda *a: events.append(a)):
            out = conversa.receber(5, "acme/api", event, payload, started.append, lambda i, r: resumed.append((i, r)))
        return out, resumed, ctx, cont, ret, events

    def test_resposta_a_pergunta_do_planner(self):
        out, resumed, *_ = self.receber(job("awaiting_answer"), comentario("o botão da esquerda"))
        self.assertEqual(resumed, [(7, {"answer": "o botão da esquerda", "by": "victor"})])

    def test_pedido_de_mudanca_na_aprovacao(self):
        out, resumed, *_ = self.receber(job("awaiting_approval"), comentario("trate o 404 também"))
        self.assertEqual(resumed[0][1]["changes"], True)
        self.assertEqual(resumed[0][1]["note"], "trate o 404 também")

    def test_rodando_vira_contexto(self):
        out, _, ctx, *_ = self.receber(job("running"), comentario("use o helper de datas"))
        ctx.assert_called_once()
        self.assertEqual(out, {"context": 7})

    def test_comentario_em_pr_fechado_nao_cria_job(self):
        # DW3, 03/11: o comentário que fechava o PR #40 como duplicado virou o job 373, que juntou um PR vazio.
        j = job("delivered", result={"delivery": {"pr_number": 40, "branch": "vvbuilder/job-7"}})
        out, _, _, cont, _, events = self.receber(j, comentario("Fechando sem merge: o mesmo trabalho entrou pelo #41", pr=True, state="closed"))
        self.assertEqual(out["ignored"], "PR fechado")
        cont.assert_not_called()
        self.assertIn("PR fechado", events[-1][2])

    def test_close_with_comment_chega_antes_de_fechar(self):
        # O comentário chega com o PR ainda aberto no payload; o GitHub, relido, já diz fechado.
        j = job("delivered", result={"delivery": {"pr_number": 40, "branch": "vvbuilder/job-7"}})
        out, _, _, cont, *_ = self.receber(j, comentario("fechando: duplicado", pr=True), aberto=False)
        self.assertEqual(out["ignored"], "PR fechado")
        cont.assert_not_called()

    def test_pr_juntado_nao_continua(self):
        j = job("delivered", result={"delivery": {"pr_number": 40, "merged": True}})
        out, _, _, cont, *_ = self.receber(j, comentario("valeu, ficou ótimo mesmo com o ajuste", pr=True))
        cont.assert_not_called()

    def test_entregue_com_pr_aberto_continua(self):
        j = job("delivered", result={"delivery": {"pr_number": 40, "branch": "vvbuilder/job-7"}})
        out, _, _, cont, *_ = self.receber(j, comentario("falta o teste do 404", pr=True))
        self.assertEqual(out, {"continuation": 9})
        cont.assert_called_once()
        # Com deploy em andamento (release), o PR não muda: só fica registrado.
        j["result"]["release"] = {"staging": {}}
        out, _, _, cont, *_ = self.receber(j, comentario("falta o teste", pr=True))
        cont.assert_not_called()

    def test_sem_pr_retoma_pela_issue(self):
        out, _, _, _, ret, _ = self.receber(job("nothing_to_do"), comentario("reproduz sim: veja o log"))
        self.assertEqual(out, {"retake": 10})
        out, _, _, _, ret, _ = self.receber(job("cancelled"), comentario("faz de novo"))
        ret.assert_not_called()

    def test_quem_nao_pode_e_bot_e_conversa_nao_acordam(self):
        out, resumed, *_ , events = self.receber(job("awaiting_answer"), comentario("faz assim", assoc="NONE"))
        self.assertEqual(out["ignored"], "sem permissão")
        self.assertEqual(resumed, [])
        out, *_ = self.receber(job("awaiting_answer"), comentario("faz assim", user={"login": "renovate[bot]", "type": "Bot"}))
        self.assertEqual(out, {"ignored": "bot"})
        for t in ("valeu!", "LGTM", "👍", "obrigado"):
            out, *_ = self.receber(job("awaiting_answer"), comentario(t))
            self.assertEqual(out["ignored"], "conversa", t)

    def test_lista_do_esteira_vale_mais_que_a_permissao(self):
        out, resumed, *_ = self.receber(job("awaiting_answer"), comentario("sim", assoc="NONE"), quem=["Victor"])
        self.assertEqual(len(resumed), 1)
        out, resumed, *_ = self.receber(job("awaiting_answer"), comentario("sim", assoc="OWNER"), quem=["ana"])
        self.assertEqual(resumed, [])

    def test_entrega_repetida_conta_uma_vez(self):
        out, resumed, *_ = self.receber(job("awaiting_answer"), comentario("sim"), visto=True)
        self.assertEqual(out["ignored"], "repetido")

    def test_revisao_do_pr(self):
        rev = {"action": "submitted", "pull_request": {"number": 40},
               "review": {"id": 3, "state": "changes_requested", "body": "", "user": PESSOA, "author_association": "OWNER"}}
        c = conversa.ler("pull_request_review", rev)
        self.assertTrue(c["pr"] and c["changes_requested"])
        aprovada = {**rev, "review": {**rev["review"], "state": "approved"}}
        self.assertIsNone(conversa.ler("pull_request_review", aprovada))
        linha = {"action": "created", "pull_request": {"number": 40},
                 "comment": {"id": 4, "body": "nome ruim", "path": "src/a.ts", "line": 9, "user": PESSOA, "author_association": "OWNER"}}
        self.assertEqual(conversa.ler("pull_request_review_comment", linha)["body"], "(em src/a.ts:9) nome ruim")

    def test_hook_encaminha(self):
        with mock.patch("app.conversa.receber", return_value={"x": 1}) as rec:
            self.assertEqual(hooks.handle(5, "issue_comment", {"repository": {"full_name": "acme/api"}, **comentario("oi")}), {"x": 1})
        rec.assert_called_once()


class Continuar(unittest.TestCase):
    def test_continuacao_na_mesma_branch(self):
        j = job("delivered", result={"delivery": {"pr_number": 40, "branch": "vvbuilder/job-7"}})
        inserts, started = [], []

        def one(sql, *args):
            if sql.lstrip().startswith("SELECT id FROM jobs"):
                return None
            inserts.append(args)
            return {"id": 11}
        with mock.patch.object(conversa.db, "one", side_effect=one), mock.patch.object(conversa.db, "event"), \
             mock.patch.object(esteira, "regras", return_value={"max_fixes": 2, "require_approval": True}):
            novo = conversa.continuar(j, "victor", "falta o teste", "https://x/c", started.append)
        self.assertEqual(novo, 11)
        self.assertEqual(started, [11])
        title, issue, ticket = inserts[0][0], inserts[0][1], inserts[0][6]
        self.assertEqual(title, "Arrumar o 404 (pedido no PR #40)")
        self.assertIn("falta o teste", issue)
        ticket = ticket.obj
        self.assertEqual(ticket["continuacao"]["branch"], "vvbuilder/job-7")
        self.assertEqual(ticket["continuacao"]["pr"], 40)
        self.assertEqual(ticket["external_id"], "#12")

    def test_continuacao_aberta_recebe_o_comentario(self):
        j = job("delivered", result={"delivery": {"pr_number": 40}})
        with mock.patch.object(conversa.db, "one", return_value={"id": 11}), mock.patch.object(conversa.db, "event"), \
             mock.patch.object(conversa, "contexto") as ctx:
            self.assertEqual(conversa.continuar(j, "victor", "e o 500?", None, lambda _: None), 11)
        ctx.assert_called_once_with(11, "victor", "e o 500?", None)


class QuemPodeNoEsteira(unittest.TestCase):
    def test_ida_e_volta_do_arquivo(self):
        doc = esteira.validar({"versao": 1, "repositorios": [
            {"repo": "acme/api", "gatilho": {"issues": "vvbuilder", "quem_pode": ["victorverdoodt"]}, "etapas": ["desenvolver"]}]})
        self.assertEqual(doc["repositorios"][0]["gatilho"], {"issues": "vvbuilder", "quem_pode": ["victorverdoodt"]})
        with mock.patch.object(esteira, "explicar", return_value={"sequencia": "", "etapas": []}):
            texto = esteira.para_yaml(doc)
        de_novo = esteira.validar(esteira.ler(texto))
        self.assertEqual(de_novo["repositorios"][0]["gatilho"], doc["repositorios"][0]["gatilho"])
        self.assertEqual(esteira._config_fonte(doc["repositorios"][0]), {"label": "vvbuilder", "quem_pode": ["victorverdoodt"]})
        sem = esteira.validar({"versao": 1, "repositorios": [{"repo": "acme/api", "etapas": ["desenvolver"]}]})
        self.assertEqual(esteira._config_fonte(sem["repositorios"][0]), {"label": "vvbuilder"})

    def test_lista_validada(self):
        self.assertEqual(esteira._quem_pode(["@Victor", "ana", "ana"], "x"), ["ana", "Victor"])
        for ruim in ("victor", [""], [1], ["a"] * 101):
            with self.assertRaises(esteira.Invalido):
                esteira._quem_pode(ruim, "x")


class ContinuacaoNaEntrega(unittest.TestCase):
    """graph.continuacao_sem_pr: a continuação cujo PR fechou enquanto ela rodava não entrega (não abre outro PR)."""

    def rodar(self, pr: dict | Exception, ticket: dict):
        from app import graph
        repo = {"kind": "github", "connection_id": 1, "full_name": "acme/api"}
        with mock.patch.object(graph.db, "one", return_value={"ticket": ticket}), \
             mock.patch.object(graph.github, "pull_request", side_effect=[pr]):
            return graph.continuacao_sem_pr({"id": 373}, repo)

    def test_pr_fechado_nao_entrega(self):
        self.assertIn("fechado", self.rodar({"state": "closed", "merged": False}, {"continuacao": {"pr": 40}}))
        self.assertIn("juntado", self.rodar({"state": "closed", "merged": True}, {"continuacao": {"pr": 40}}))

    def test_pr_aberto_ou_sem_continuacao_entrega(self):
        self.assertIsNone(self.rodar({"state": "open"}, {"continuacao": {"pr": 40}}))
        self.assertIsNone(self.rodar({"state": "closed"}, {"kind": "github_issues"}))


if __name__ == "__main__":
    unittest.main()

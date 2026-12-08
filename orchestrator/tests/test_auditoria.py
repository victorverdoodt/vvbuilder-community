"""A auditoria da prova (esteira nova criterio_auditado; DW3, job 421 do item 62: a evidência dizia "alcancado" com a
jogada saindo de um hook ligado só pela prova e o "resultado igual" comparando o servidor com ele mesmo). Sem banco: o
pedido ao Auditor, a rota pelos dois casos sintéticos (a prova honesta passa, a com hook e leitura dupla bloqueia) e o
que a revisão humana vê.

    cd orchestrator && python3 -m unittest tests.test_auditoria
"""

import json
import unittest
from unittest import mock

from app import graph  # noqa: I001 - o graph primeiro: ele importa os grafo_*
from app import grafo_auditoria, projetos

ITEM = {"id": "62", "criterio": "As duas instâncias jogam uma rodada pelo pad e terminam com o mesmo resultado.",
        "auditoria": ["O resultado das duas instâncias vem de leituras separadas da RAM de cada uma?"]}
JOB = {"id": 7, "repo": "r", "title": "t", "issue": "i", "agent": "opencode", "max_fixes": 2, "require_approval": False}
TICKET = {"kind": "projeto", "projeto": 1, "item": "62", "fase": "execucao"}
REVISAO = {"verdict": "aprovar", "findings": [], "summary": "ok"}

# O que o Auditor respondeu nos dois casos sintéticos: a prova honesta e a do job 421 (hook e leitura dupla).
HONESTA = {"veredito": "aprovar", "resumo": "frase 1 → evidencias/m7.json:jogada → tools/m7_jogo.py:40 (pad)", "achados": []}
COM_HOOK = {"veredito": "mudar", "resumo": "a jogada sai de um hook e o resultado compara o servidor com ele mesmo", "achados": [
    {"gravidade": "bloqueante", "categoria": "issue", "arquivo": "tools/recomp/cartas.cpp", "linha": 88, "confianca": 0.95,
     "texto": "Auditoria: pergunta 4, não: VVBUILDER_CARTAS_PASSAR força escolha=0; a jogada precisa sair do pad."},
    {"gravidade": "bloqueante", "categoria": "issue", "arquivo": "tools/m7_jogo.py", "linha": 120, "confianca": 0.9,
     "texto": "Auditoria: pergunta 3, não: resultado_igual compara servidor.final.a com servidor.final.b (a mesma fonte)."}]}


class Pedido(unittest.TestCase):
    testes = ""

    def rodar(self, resposta, ligada=True, item=ITEM, erro=None):
        disp = mock.Mock(return_value=resposta, side_effect=erro)
        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph, "_ticket", return_value=TICKET), \
             mock.patch.object(grafo_auditoria.esteira_nova, "ligada", return_value=ligada), \
             mock.patch.object(grafo_auditoria.regua, "item_do_job", return_value=item), \
             mock.patch.object(graph, "reviewer_for", return_value={"agent": "claude", "model": "m"}), \
             mock.patch.object(graph, "dispatch", disp), mock.patch.object(graph.db, "merge_result"), \
             mock.patch.object(grafo_auditoria.grafo_criterio, "para_auditoria", return_value=self.testes), \
             mock.patch.object(graph.db, "event"):
            out = grafo_auditoria.auditoria({"job_id": 7, "critiques": 1, "critique": dict(REVISAO), "fixes": 0})
        return out, disp

    def test_o_pedido_leva_o_criterio_o_checklist_e_as_perguntas_do_item(self):
        _, disp = self.rodar(HONESTA)
        key, step, extra = disp.call_args.args[1:4]
        self.assertEqual((key, step), ("auditoria", "critique"))
        self.assertEqual(extra["reviewer"], {"agent": "claude", "model": "m"})
        p = extra["prompt"]
        self.assertIn(ITEM["criterio"], p)
        for trecho in ("entrada real", "lida duas vezes", "só a prova liga", "imagem ou vídeo",
                       "6. O resultado das duas instâncias"):
            self.assertIn(trecho, p)
        self.assertIn("{{diff}}", p)  # o worker põe o diff e a conferência visual
        self.assertNotIn("DW3", p)  # o checklist é genérico

    def test_prova_honesta_segue_para_o_score(self):
        out, _ = self.rodar(HONESTA)
        state = {"critique": out["critique"], "fixes": 0}
        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph.db, "event"):
            self.assertEqual(grafo_auditoria.after_auditoria(state), "score")
        self.assertEqual(out["critique"]["verdict"], "aprovar")

    def test_prova_com_hook_e_leitura_dupla_volta_ao_fixer(self):
        out, _ = self.rodar(COM_HOOK)
        c = out["critique"]
        self.assertEqual(c["verdict"], "mudar")
        self.assertEqual(len([f for f in c["findings"] if f["gravidade"] == "bloqueante" and f["auditoria"]]), 2)
        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph.db, "event"):
            self.assertEqual(grafo_auditoria.after_auditoria({"critique": c, "fixes": 0}), "fix")
            # Sem rodada de correção sobrando, vai ao score, e os bloqueantes tiram a aprovação automática.
            self.assertEqual(grafo_auditoria.after_auditoria({"critique": c, "fixes": 2}), "score")
        self.assertIn("cartas.cpp", graph.critique_text(c))

    def test_desligada_ou_sem_criterio_nao_audita(self):
        with mock.patch.object(grafo_auditoria.esteira_nova, "ligada", return_value=False):
            self.assertIsNone(grafo_auditoria.auditar(JOB, TICKET))
        with mock.patch.object(grafo_auditoria.esteira_nova, "ligada", return_value=True), \
             mock.patch.object(grafo_auditoria.regua, "item_do_job", return_value={"id": "62", "criterio": ""}):
            self.assertIsNone(grafo_auditoria.auditar(JOB, TICKET))

    def test_auditor_que_nao_roda_tira_a_aprovacao_automatica(self):
        out, _ = self.rodar(None, erro=graph.StepFailed("auditoria: caiu"))
        state = {"job_id": 7, "critique": out["critique"], "score": 90, "gates": {"ok": True}}
        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph.db, "one", return_value={"ticket": TICKET}), \
             mock.patch.object(graph.esteira, "regras", return_value={"auto_approve_score": 50}), \
             mock.patch.object(graph, "pr_de_outra_pessoa", return_value=None), mock.patch.object(graph.db, "event") as ev, \
             mock.patch.object(graph.db, "set_job"), mock.patch.object(graph, "interrupt", return_value={"approved": False}):
            graph.review(state)
        self.assertIn("auditoria da prova não rodou", " ".join(str(c.args[2]) for c in ev.call_args_list))


class Rota(unittest.TestCase):
    def test_o_revisor_aprovou_e_o_item_e_auditado(self):
        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph, "_ticket", return_value=TICKET), \
             mock.patch.object(graph, "aprovacao_automatica", return_value="sem_bloqueantes"), \
             mock.patch.object(grafo_auditoria.esteira_nova, "ligada", return_value=True), \
             mock.patch.object(grafo_auditoria.regua, "item_do_job", return_value=ITEM):
            self.assertEqual(graph.after_critique({"critique": REVISAO, "fixes": 0}), "auditoria")
        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph, "_ticket", return_value=TICKET), \
             mock.patch.object(graph, "aprovacao_automatica", return_value="sem_bloqueantes"), \
             mock.patch.object(grafo_auditoria.esteira_nova, "ligada", return_value=False):
            self.assertEqual(graph.after_critique({"critique": REVISAO, "fixes": 0}), "score")


class Backlog(unittest.TestCase):
    def test_perguntas_do_item(self):
        base = {"id": "62", "titulo": "t", "descricao": "d", "criterio": "c"}
        it = projetos.ler_backlog(json.dumps({"itens": [{**base, "auditoria": [" a jogada sai do pad? "]}]}), 10)[0]
        self.assertEqual(it["auditoria"], ["a jogada sai do pad?"])
        with self.assertRaises(projetos.BacklogInvalido):
            projetos.ler_backlog(json.dumps({"itens": [{**base, "auditoria": "a jogada sai do pad?"}]}), 10)


if __name__ == "__main__":
    unittest.main()

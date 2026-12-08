"""O fix que precisa de diff ligado ao bloqueio (esteira_nova fix_exige_diff, seção 4.5 do artigo do DW3: 7 mensagens do
dono sobre o "fix que só documenta"). Sem banco:

    cd orchestrator && python3 -m unittest tests.test_fix_exige_diff
"""

import unittest
from unittest import mock

from app import graph

BLOQ = {"gravidade": "bloqueante", "arquivo": "src/m7/jogo.c", "texto": "o status está fixo em nao_alcancado"}


class SemLigacao(unittest.TestCase):
    def test_worker_antigo_nao_acusa(self):
        self.assertIsNone(graph.fix_sem_ligacao(None, []))

    def test_nada_mudou(self):
        self.assertIn("nenhum arquivo", graph.fix_sem_ligacao([], []))

    def test_so_documentacao(self):
        self.assertIn("documentação", graph.fix_sem_ligacao(["docs/m7.md", "NOTAS-GERENTE.md", "README.md"], []))

    def test_codigo_sem_bloqueante_citado_vale(self):
        self.assertIsNone(graph.fix_sem_ligacao(["tools/m7_jogo.py", "docs/m7.md"], []))

    def test_fora_do_arquivo_e_da_pasta_do_bloqueante(self):
        self.assertIn("src/m7/jogo.c", graph.fix_sem_ligacao(["tools/outro.py"], ["src/m7/jogo.c"]))

    def test_mesma_pasta_vale(self):
        self.assertIsNone(graph.fix_sem_ligacao(["src/m7/estado.c"], ["src/m7/jogo.c"]))
        # DW3, job 430: o bloqueante citava o GIF da prova, e o Fixer corrigiu o gerador dele.
        self.assertIsNone(graph.fix_sem_ligacao(["tools/m6_duelo.py", "cenarios/m6_fim_a.toml"], ["evidencias/midia/m6-fim.gif"]))
        self.assertIn("src/m6/duelo.c", graph.fix_sem_ligacao(["tools/outro.py"], ["evidencias/midia/m6-fim.gif", "src/m6/duelo.c"]))


class Rota(unittest.TestCase):
    def test_replaneja_uma_vez(self):
        with mock.patch.object(graph, "job_of", return_value={"max_fixes": 3}):
            self.assertEqual(graph.after_fix({"fix_sem_ligacao": "só documentação", "fixes": 1}), "replan")
            self.assertEqual(graph.after_fix({"fix_sem_ligacao": "só documentação", "fixes": 1, "replanos": 1}), "gates")
            self.assertEqual(graph.after_fix({}), "gates")

    def test_regressao_job_471_o_replano_respeita_o_teto_de_correcoes(self):
        # DW3, job 471: o fix-5 (max_fixes 5) só mexeu no ADR, replanejou e abriu o fix-6. No teto, os gates seguem.
        with mock.patch.object(graph, "job_of", return_value={"max_fixes": 5}):
            self.assertEqual(graph.after_fix({"fix_sem_ligacao": "só documentação", "fixes": 5}), "gates")
            self.assertEqual(graph.after_fix({"fix_sem_ligacao": "só documentação", "fixes": 4}), "replan")


class NoFix(unittest.TestCase):
    STATE = {"job_id": 7, "fixes": 0, "gates": {"ok": True}, "critique": {"findings": [BLOQ], "verdict": "mudar"}, "plan": "p"}

    def fix(self, ligada, arquivos, state=None):
        job = {"id": 7, "repo": "r", "title": "t", "issue": "i", "agent": "opencode", "max_fixes": 3}
        with mock.patch.object(graph, "job_of", return_value=job), mock.patch.object(graph, "_ticket", return_value={"kind": "projeto", "projeto": 1}), \
             mock.patch.object(graph.esteira_nova, "ligada", return_value=ligada), \
             mock.patch.object(graph, "dispatch", return_value={"summary": "s", "roundFiles": arquivos}), \
             mock.patch.object(graph, "continuacoes"), mock.patch.object(graph, "guarded", return_value=[]), \
             mock.patch.object(graph, "prompt", return_value="x"), mock.patch.object(graph.db, "event") as ev:
            return graph.fix(dict(state or self.STATE)), ev

    def test_ligada_marca_o_fix_que_so_documenta(self):
        r, ev = self.fix(True, ["docs/m7.md"])
        self.assertIn("documentação", r["fix_sem_ligacao"])
        self.assertIn("nao_alcancado", r["falhas_do_fix"])
        self.assertTrue(ev.called)

    def test_ligada_e_o_codigo_do_bloqueante_segue(self):
        r, _ = self.fix(True, ["src/m7/jogo.c"])
        self.assertEqual(r["fix_sem_ligacao"], "")

    def test_regressao_job_441_fix_sem_diff_por_gates_roda_os_gates_de_novo_uma_vez(self):
        gates = {"job_id": 7, "fixes": 0, "gates": {"ok": False, "gates": {"testes": {"ok": False, "output": "780 pixels"}}}, "plan": "p"}
        r, ev = self.fix(True, [], gates)
        self.assertEqual(r["fix_sem_ligacao"], "")
        self.assertTrue(r["regate_sem_diff"])
        self.assertEqual(graph.after_fix(r), "gates")
        r, _ = self.fix(True, [], {**gates, "regate_sem_diff": True})
        self.assertIn("nenhum arquivo", r["fix_sem_ligacao"])
        with mock.patch.object(graph, "job_of", return_value={"max_fixes": 3}):
            self.assertEqual(graph.after_fix(r), "replan")
        # Só documentação não é "nada a mudar": replaneja como antes.
        r, _ = self.fix(True, ["docs/m7.md"], gates)
        self.assertIn("documentação", r["fix_sem_ligacao"])

    def test_desligada_nao_confere(self):
        r, ev = self.fix(False, ["docs/m7.md"])
        self.assertEqual(r["fix_sem_ligacao"], "")
        self.assertFalse(ev.called)


class Replan(unittest.TestCase):
    def test_plano_novo_em_sessao_nova(self):
        job = {"id": 7, "repo": "r", "title": "t", "issue": "i", "agent": "opencode", "max_fixes": 3}
        st = {"job_id": 7, "plan": "velho", "session": "s1", "fix_sem_ligacao": "só documentação", "falhas_do_fix": "bloqueio X"}
        with mock.patch.object(graph, "job_of", return_value=job), mock.patch.object(graph, "dispatch", return_value={"plan": "novo"}) as d, \
             mock.patch.object(graph.db, "event"), mock.patch.object(graph.db, "merge_result"):
            r = graph.replan(st)
        self.assertEqual((r["plan"], r["session"], r["replanos"], r["fix_sem_ligacao"]), ("novo", "", 1, ""))
        self.assertEqual(d.call_args.args[1:3], ("replan-1", "plan"))
        self.assertIn("bloqueio X", d.call_args.args[3]["prompt"])
        self.assertIn("velho", d.call_args.args[3]["prompt"])


if __name__ == "__main__":
    unittest.main()

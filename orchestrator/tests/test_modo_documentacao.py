"""O modo só documentação (modo_doc.py): o pedido de documentação não vira implementação. O escopo vai no prompt dos
passos de agente, o passo spec não roda e os gates conferem que o job mudou só documentos.

    cd orchestrator && python3 -m unittest tests.test_modo_documentacao
"""

import json
import unittest
from unittest import mock

from pydantic import ValidationError

from app import api_jobs, grafo_despacho, grafo_gates, grafo_plano, graph, modo_doc

DOCS = {"modo": "documentacao"}


class Escopo(unittest.TestCase):
    def test_o_escopo_vai_no_fim_do_prompt_dos_passos_de_agente(self):
        for step in ("plan", "code", "fix", "critique"):
            out = modo_doc.com_escopo(DOCS, step, {"prompt": "Planeje o pedido."})
            self.assertTrue(out["prompt"].startswith("Planeje o pedido."))
            self.assertIn("só documentação", out["prompt"])
            self.assertIn("Não crie nem mude código, testes", out["prompt"])
            # Uma vez só, mesmo se o despacho passar de novo.
            self.assertEqual(modo_doc.com_escopo(DOCS, step, out)["prompt"].count(modo_doc.ESCOPO.strip()), 1)

    def test_fora_do_modo_ou_sem_prompt_nada_muda(self):
        extra = {"prompt": "x"}
        self.assertIs(modo_doc.com_escopo({}, "plan", extra), extra)
        self.assertIs(modo_doc.com_escopo({"modo": "codigo"}, "plan", extra), extra)
        self.assertIs(modo_doc.com_escopo(DOCS, "gates", extra), extra)
        self.assertEqual(modo_doc.com_escopo(DOCS, "plan", {"iteration": 0}), {"iteration": 0})

    def test_o_despacho_poe_o_escopo_no_pedido_do_passo(self):
        job = {"id": 1, "repo": "dash", "agent": "claude", "issue": "Documente o protótipo"}
        with mock.patch.object(grafo_despacho.esteira, "aplicar_perfil", side_effect=lambda j, s, e: ({}, e)), \
                mock.patch.object(grafo_despacho.esteira, "sistema_padrao", side_effect=lambda j, s, a, e, m: e), \
                mock.patch.object(grafo_despacho.mecanismos, "do_job", return_value={}), \
                mock.patch.object(grafo_despacho.override, "aplicar", side_effect=lambda m, *a: m), \
                mock.patch("app.nucleo_mcp.lugares", return_value=None), mock.patch("app.nucleo_mcp.desligados", return_value=None), \
                mock.patch.object(grafo_despacho, "ferramentas_do_passo", return_value=None), \
                mock.patch.object(grafo_despacho, "resumo_do_passo", return_value=None), \
                mock.patch.object(grafo_despacho.notas_gerente, "do_job", return_value=None):
            _, extra = grafo_despacho.extra_do_passo(job, DOCS, "plan", "plan", {"prompt": "Plano"}, nova=False)
            self.assertIn(modo_doc.ESCOPO.strip(), extra["prompt"])
            _, normal = grafo_despacho.extra_do_passo(job, {}, "plan", "plan", {"prompt": "Plano"}, nova=False)
            self.assertNotIn("só documentação", normal["prompt"])


class Conferir(unittest.TestCase):
    def test_so_documentos_passa(self):
        g = modo_doc.conferir(["docs/sdd/00-visao-geral-e-spec.md", "docs/sdd/adr/ADR-0001-stack.md",
                               ".../03-arquitetura-c4.md", "docs/diagramas/er.mmd", "README.md", "docs/telas.png"])
        self.assertTrue(g["ok"], g)

    def test_codigo_teste_contrato_ou_configuracao_reprova_e_diz_quais(self):
        g = modo_doc.conferir(["docs/spec.md", "src/App.tsx", "test/app.test.ts", "vvpost/contrato.obk", "package.json"])
        self.assertFalse(g["ok"])
        for a in ("src/App.tsx", "test/app.test.ts", "vvpost/contrato.obk", "package.json"):
            self.assertIn(a, g["output"])
        self.assertNotIn("docs/spec.md", g["output"].split("documentos:")[1])

    def test_nenhum_documento_reprova(self):
        self.assertFalse(modo_doc.conferir([])["ok"])
        self.assertFalse(modo_doc.conferir(["", None])["ok"])


class Gates(unittest.TestCase):
    def rodar(self, arquivos, ticket=DOCS):
        job = {"id": 6, "title": "Docs", "issue": "x", "repo": "dash", "agent": "claude", "max_fixes": 2, "require_approval": True}
        with mock.patch.object(graph, "job_of", return_value=job), mock.patch.object(graph, "_ticket", return_value=ticket), \
                mock.patch.object(graph, "dispatch", return_value={"files": arquivos, "lines": 10}) as dispatch, \
                mock.patch.object(modo_doc.db, "merge_result") as merge, mock.patch.object(modo_doc.db, "event"):
            out = grafo_gates.gates({"job_id": 6, "fixes": 1, "gate_history": []})
        return out, dispatch, merge

    def test_os_gates_do_modo_nao_rodam_a_suite_e_conferem_o_que_mudou(self):
        out, dispatch, merge = self.rodar(["docs/a.md", "docs/b.mmd"])
        dispatch.assert_called_once()
        self.assertEqual(dispatch.call_args.args[1:3], ("gates-1", "evidence"))
        self.assertTrue(out["gates"]["ok"])
        self.assertEqual(list(out["gates"]["gates"]), ["documentacao"])
        self.assertEqual(out["gate_history"], [{"iteration": 1, "ok": True, "gates": {"documentacao": True}}])
        self.assertTrue(merge.call_args.args[1]["gates"]["ok"])

    def test_codigo_no_job_de_documentacao_vai_ao_fixer_com_o_motivo(self):
        out, _, _ = self.rodar(["docs/a.md", "src/main.ts"])
        self.assertFalse(out["gates"]["ok"])
        self.assertIn("src/main.ts", graph.failures_text(out["gates"]))
        job = {"id": 6, "max_fixes": 2}
        with mock.patch.object(graph, "job_of", return_value=job):
            self.assertEqual(grafo_gates.after_gates({**out, "job_id": 6, "fixes": 1}), "fix")


class Spec(unittest.TestCase):
    def test_o_passo_spec_nao_roda_no_modo(self):
        job = {"id": 6, "title": "Docs", "issue": "x"}
        with mock.patch.object(grafo_plano.db, "one", return_value={"ticket": {**DOCS, "esteira_nova": ["especificar"]}, "result": {}}), \
                mock.patch.object(grafo_plano.esteira_nova, "ligada", return_value=True), \
                mock.patch.object(graph, "dispatch") as dispatch:
            self.assertEqual(grafo_plano.especificar(job, "o plano"), "o plano")
        dispatch.assert_not_called()


class Criar(unittest.TestCase):
    def criar(self, regras=None, **corpo):
        inseridos = []

        def one(sql, *args):
            if sql.startswith("INSERT INTO jobs"):
                inseridos.append(args)
                return {"id": 9}
            return {"?column?": 1}
        with mock.patch.object(api_jobs.db, "one", side_effect=one), mock.patch.object(api_jobs.db, "event") as event, \
                mock.patch.object(api_jobs.esteira, "regras", return_value={"max_fixes": 2, "require_approval": True, **(regras or {})}), \
                mock.patch.object(api_jobs.esteira, "agente_padrao", return_value="claude"), \
                mock.patch.object(api_jobs.central, "exigir_abrir"), mock.patch.object(api_jobs.central, "origem_de", return_value=None), \
                mock.patch.object(api_jobs.central_brief, "exigir", return_value=None), mock.patch.object(api_jobs.conducao, "start"):
            api_jobs.create_job(api_jobs.JobInput(title="Docs do protótipo", issue="Crie a documentação SDD", repo="dash", **corpo))
        ticket = inseridos[0][6]
        dados = getattr(ticket, "obj", ticket)
        return (json.loads(dados) if isinstance(dados, str) else dados), event.call_args.args[2]

    def test_o_modo_fica_no_ticket_e_no_evento(self):
        ticket, evento = self.criar(modo="documentacao")
        self.assertEqual(ticket, {"modo": "documentacao"})
        self.assertIn("só documentação", evento)
        ticket, evento = self.criar()
        self.assertIsNone(ticket)
        self.assertNotIn("documentação", evento)

    def test_sem_o_modo_vale_o_do_repositorio_e_o_pedido_ainda_escolhe(self):
        # desenvolver.modo do esteira.yaml: o repositório só de documentos não vira código num pedido que não diz o modo.
        ticket, evento = self.criar(regras={"modo": "documentacao"})
        self.assertEqual(ticket, {"modo": "documentacao"})
        self.assertIn("só documentação", evento)
        ticket, _ = self.criar(regras={"modo": "documentacao"}, modo="codigo")
        self.assertIsNone(ticket)
        ticket, _ = self.criar(regras={"modo": "outro"})
        self.assertIsNone(ticket)

    def test_modo_desconhecido_e_recusado(self):
        with self.assertRaises(ValidationError):
            api_jobs.JobInput(title="Docs", issue="pedido", repo="dash", modo="outro")


if __name__ == "__main__":
    unittest.main()

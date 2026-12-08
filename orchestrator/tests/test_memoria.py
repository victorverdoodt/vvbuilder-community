"""A memória entre jobs: jobs parecidos (memory.similar_block), a área do job e a validade das entradas. Sem banco (o db é
trocado por dublês); as consultas foram conferidas num Postgres 16:

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from app import graph, memory

ENTREGUE = {"id": 9, "title": "Prazo de entrega ignora sábado", "status": "delivered", "recusa": None, "terms": 4,
            "result": {"evidence": {"files": ["src/frete/prazo.ts", "src/frete/prazo.test.ts"]},
                       "code": {"summary": "Pulei sábado e domingo na contagem"},
                       "gate_history": [{"iteration": 0, "ok": False, "gates": {"tests": False, "lint": True}}],
                       "delivery": {"pr_url": "https://github.com/x/loja/pull/9"}}}
RECUSADO = {"id": 3, "title": "Feriados no prazo", "status": "rejected", "terms": 3, "result": {"code": {"summary": "tabela fixa"}},
            "recusa": 'Job #3 "Feriados no prazo" recusado por victor: feriados vêm da API do calendário'}
TRAVADO = {"id": 4, "title": "Exportar CSV", "status": "gates_failed", "recusa": None, "terms": 3,
           "result": {"gates": {"gates": {"e2e": {"ok": False}, "tests": {"ok": True}}}}}


class LinhaDoJob(unittest.TestCase):
    def test_entregue_diz_pr_arquivos_resumo_e_o_gate_que_falhou_de_primeira(self):
        line = memory.similar_line(ENTREGUE)
        self.assertIn('Job #9 "Prazo de entrega ignora sábado": entregue (https://github.com/x/loja/pull/9).', line)
        self.assertIn("Arquivos: src/frete/prazo.ts, src/frete/prazo.test.ts.", line)
        self.assertIn("O que o Coder fez: Pulei sábado e domingo na contagem.", line)
        self.assertIn("Falharam de primeira: tests (passaram depois da correção).", line)

    def test_recusado_traz_quem_recusou_e_a_nota(self):
        line = memory.similar_line(RECUSADO)
        self.assertIn("recusado na revisão humana", line)
        self.assertIn("Recusa de victor: feriados vêm da API do calendário.", line)

    def test_parado_nos_gates_diz_quais_nao_passaram(self):
        self.assertIn("Os gates e2e não passaram nem depois das correções.", memory.similar_line(TRAVADO))

    def test_titulo_passa_pela_limpeza(self):
        line = memory.similar_line({**TRAVADO, "title": "Erro para fulano@exemplo.com"})
        self.assertNotIn("fulano@exemplo.com", line)
        self.assertIn("[e-mail]", line)

    def test_muitos_arquivos_viram_contagem(self):
        files = [f"a{i}.ts" for i in range(11)]
        line = memory.similar_line({**TRAVADO, "result": {"evidence": {"files": files}}})
        self.assertIn("a7.ts e mais 3.", line)


class Bloco(unittest.TestCase):
    def test_sem_parecido_nao_tem_bloco(self):
        with mock.patch.object(memory, "similar", return_value=[]):
            self.assertEqual(memory.similar_block({"id": 1, "repo": "loja"}), ("", []))

    def test_bloco_lista_os_jobs_na_ordem_e_tem_teto(self):
        with mock.patch.object(memory, "similar", return_value=[ENTREGUE, RECUSADO]):
            text, ids = memory.similar_block({"id": 1, "repo": "loja"})
        self.assertEqual(ids, [9, 3])
        self.assertTrue(text.startswith("## Jobs parecidos já feitos neste repositório"))
        self.assertLess(text.index("Job #9"), text.index("Job #3"))
        long = {**ENTREGUE, "result": {"code": {"summary": "x " * 2000}}}
        with mock.patch.object(memory, "similar", return_value=[long] * 10):
            text, _ = memory.similar_block({"id": 1, "repo": "loja"})
        self.assertLessEqual(len(text), memory.SIMILAR_BLOCK_MAX)

    def test_repositorio_do_benchmark_nao_consulta(self):
        with mock.patch.object(memory, "_bench", return_value=True), mock.patch.object(memory.db, "q") as q:
            self.assertEqual(memory.similar({"id": 1, "repo": "bench", "title": "t", "issue": "i"}), [])
        q.assert_not_called()


class NoPrompt(unittest.TestCase):
    JOB = {"id": 7, "title": "t", "issue": "i", "repo": "loja", "agent": "claude-code"}

    def sent(self, step: str, plano: str = "sempre", similar=None):
        rows, events = [], []

        def one(sql, *a):
            if "FROM tasks" in sql:
                return {"status": "done", "result": {}, "error": None} if "status" in sql else None
            return {"status": "running", "ticket": {}}

        with mock.patch.object(graph.db, "one", side_effect=one), \
             mock.patch.object(graph.db, "q", side_effect=lambda sql, *a: rows.append((sql, a))), \
             mock.patch.object(graph.db, "set_job"), mock.patch.object(graph.db, "job_rodando", return_value=True), mock.patch.object(graph.db, "log"), \
             mock.patch.object(graph.db, "event", side_effect=lambda *a: events.append(a)), \
             mock.patch.object(graph.esteira, "aplicar_perfil", side_effect=lambda job, step, extra: ({}, extra)), \
             mock.patch.object(graph.budget, "check", return_value={}), \
             mock.patch.object(graph.mecanismos, "do_job", return_value={}), \
             mock.patch.object(graph.memory, "block", return_value=""), \
             mock.patch.object(graph, "plan_step", return_value=plano), \
             mock.patch.object(graph.memory, "similar_block", side_effect=similar or (lambda job: ("## Jobs parecidos\n- Job #9", [9]))), \
             mock.patch.object(graph.replicas, "task_waiter") as w, mock.patch.object(graph.replicas, "lost", return_value=False):
            w.return_value.__enter__.return_value = mock.Mock()
            graph._dispatch(self.JOB, step, step, {"prompt": "o pedido"}, 5)
        payload = next(a[3].obj for sql, a in rows if "INSERT INTO tasks" in sql)
        return payload["prompt"], events

    def test_planner_recebe_os_jobs_parecidos_e_o_evento_diz_quais(self):
        text, events = self.sent("plan")
        self.assertIn("## Jobs parecidos\n- Job #9", text)
        self.assertIn("Jobs parecidos no prompt: #9", [e[2] for e in events])

    def test_coder_so_recebe_quando_nao_ha_plano(self):
        self.assertNotIn("Jobs parecidos", self.sent("code")[0])
        self.assertIn("Jobs parecidos", self.sent("code", plano="nunca")[0])

    def test_fixer_e_revisor_nao_recebem(self):
        for step in ("fix", "critique"):
            self.assertNotIn("Jobs parecidos", self.sent(step)[0], step)

    def test_falha_na_consulta_nao_derruba_o_passo(self):
        def falha(job):
            raise RuntimeError("sem banco")
        text, _ = self.sent("plan", similar=falha)
        self.assertEqual(text, "o pedido")


class Area(unittest.TestCase):
    def test_caminhos_no_texto_sem_url(self):
        text = "FAIL src/frete/prazo.test.ts e veja https://github.com/x/y/pull/1; mexer em api/rotas/ e ./tests/a.py"
        self.assertEqual(memory.paths_in(text), ["src/frete/prazo.test.ts", "api/rotas", "tests/a.py"])

    def test_mesma_area_pelas_duas_primeiras_pastas(self):
        self.assertTrue(memory.same_area(["src/frete/prazo.ts"], ["src/frete/feriados/br.ts"]))
        self.assertTrue(memory.same_area(["src/frete/prazo.ts"], ["src/main.ts"]))  # src contém src/frete
        self.assertFalse(memory.same_area(["src/frete/prazo.ts"], ["src/relatorios/csv.ts"]))
        self.assertFalse(memory.same_area(["e2e/relatorio.spec.ts"], ["src/frete/prazo.ts"]))

    def test_caminhos_do_job_vem_do_diff_do_plano_e_da_issue(self):
        result = {"evidence": {"files": ["a/b/c.ts"]}, "code": {"diffstat": " x/y/z.py | 3 ++-\n 1 file changed"},
                  "plan": "Mudar plan/p.md"}
        with mock.patch.object(memory.db, "one", return_value={"result": result}):
            self.assertEqual(memory.job_paths({"id": 1, "issue": "ver issue/i.cs"}), ["a/b/c.ts", "x/y/z.py", "plan/p.md", "issue/i.cs"])


def rows(*items):
    return [{"kind": k, "key": key, "text": t, "count": 2, "paths": p} for k, key, t, p in items]


class BlocoPorArea(unittest.TestCase):
    MEM = rows(("convencao", "c", "Datas em UTC", []),
               ("gate", "tests", "Última falha: src/frete/prazo.test.ts", ["src/frete/prazo.test.ts"]),
               ("gate", "e2e", "Última falha: e2e/relatorio.spec.ts", ["e2e/relatorio.spec.ts"]),
               ("revisor", "r", "[importante] sem área", []))

    def block(self, paths, mem=None):
        with mock.patch.object(memory, "_bench", return_value=False), mock.patch.object(memory.db, "q", return_value=mem or self.MEM):
            return memory.block("loja", paths)

    def test_sem_caminhos_vai_tudo(self):
        text = self.block(None)
        self.assertIn("tests falhou", text)
        self.assertIn("e2e falhou", text)

    def test_com_caminhos_sai_o_que_e_de_outra_area_e_fica_o_sem_arquivo(self):
        text = self.block(["src/frete/prazo.ts"])
        self.assertIn("Datas em UTC", text)
        self.assertIn("tests falhou", text)
        self.assertNotIn("e2e falhou", text)
        self.assertIn("sem área", text)

    def test_corta_por_entrada_inteira(self):
        many = rows(*[("convencao", f"c{i}", f"Convenção {i} " + "x" * 300, []) for i in range(30)])
        text = self.block(None, many)
        self.assertLessEqual(len(text), memory.BLOCK_MAX)
        self.assertRegex(text, r"Mais \d+ entrada\(s\) ficaram fora pelo limite de tamanho\.\)$")
        self.assertTrue(all(line.endswith("x") or not line.startswith("- ") for line in text.splitlines()))


class Validade(unittest.TestCase):
    def test_encerrar_nao_apaga(self):
        sqls = []
        with mock.patch.object(memory.db, "one", side_effect=lambda sql, *a: sqls.append(sql) or {"repo": "loja", "kind": "gate"}), \
             mock.patch.object(memory.db, "log"):
            memory.forget(5, by="victor")
        self.assertTrue(sqls[0].lstrip().startswith("UPDATE repo_memory SET valid_to = now()"))

    def test_so_convencao_se_substitui(self):
        with mock.patch.object(memory.db, "one", return_value={"repo": "loja", "kind": "gate"}):
            with self.assertRaises(memory.HTTPException) as e:
                memory.supersede(5, memory.Note(text="outra coisa", by="victor"))
        self.assertEqual(e.exception.status_code, 409)

    def test_mesmo_achado_em_outra_linha_e_a_mesma_entrada(self):
        keys = []
        with mock.patch.object(memory, "remember", side_effect=lambda repo, kind, key, *a, **k: keys.append((key, k["paths"]))):
            memory.critique("loja", 1, [{"gravidade": "importante", "arquivo": "src/a.ts:12", "texto": "sem escape"}])
            memory.critique("loja", 2, [{"gravidade": "importante", "arquivo": "src/a.ts:40", "texto": "sem escape"}])
        self.assertEqual(keys[0], keys[1])
        self.assertEqual(keys[0][1], ["src/a.ts"])


class Sentido(unittest.TestCase):
    JOB = {"id": 7, "repo": "loja", "title": "Entrega no sábado", "issue": "mostra o dia errado"}

    def similar(self, by_text, by_sense):
        rows = [{"id": i, "title": f"job {i}", "status": "delivered", "result": {}, "recusa": None} for i in (1, 2, 3, 4)]
        with mock.patch.object(memory, "_bench", return_value=False), \
             mock.patch.object(memory, "_by_text", return_value=by_text), \
             mock.patch.object(memory, "_by_sense", side_effect=by_sense if callable(by_sense) else lambda job: by_sense), \
             mock.patch.object(memory.db, "log"), \
             mock.patch.object(memory.db, "q", side_effect=lambda sql, ids: [r for r in rows if r["id"] in ids]):
            return memory.similar(self.JOB)

    def test_fusao_sobe_quem_aparece_nas_duas(self):
        self.assertEqual(memory.fuse([{"id": 1}, {"id": 2}], [{"id": 2}, {"id": 3}]), [2, 1, 3])

    def test_job_achado_so_pelo_sentido_entra(self):
        out = self.similar([{"id": 1, "terms": 3}], [{"id": 3, "sense": 0.72}, {"id": 1, "sense": 0.6}])
        self.assertEqual([(r["id"], r["terms"], r["sense"]) for r in out], [(1, 3, 0.6), (3, None, 0.72)])

    def test_busca_por_sentido_que_falha_fica_a_de_texto(self):
        def falha(job):
            raise RuntimeError("pgvector caiu")
        out = self.similar([{"id": 2, "terms": 4}], falha)
        self.assertEqual([r["id"] for r in out], [2])

    def test_sem_pgvector_nao_chama_o_modelo(self):
        with mock.patch.object(memory, "_vector_ok", False), mock.patch.object(memory.embedding, "embed") as embed:
            self.assertEqual(memory._by_sense(self.JOB), [])
        embed.assert_not_called()

    def test_sem_modelo_nao_grava_nem_busca(self):
        with mock.patch.object(memory, "_vector_ok", True), mock.patch.object(memory.embedding, "embed", return_value=None), \
             mock.patch.object(memory.db, "q", return_value=[]) as q:
            self.assertEqual(memory._by_sense(self.JOB), [])
        self.assertFalse(any("INSERT INTO job_embeddings" in c.args[0] for c in q.call_args_list))

    def test_embedding_desligado(self):
        with mock.patch.dict("os.environ", {"VVBUILDER_EMBEDDING": "off"}):
            self.assertIsNone(memory.embedding.embed(["texto"]))

    def test_vetor_no_formato_do_pgvector(self):
        self.assertEqual(memory.embedding.literal([0.5, -1.0]), "[0.500000,-1.000000]")


if __name__ == "__main__":
    unittest.main()


class Ambiente(unittest.TestCase):
    """Fatos do ambiente (worker/fatos.py): contam por job, entram no prompt com 3 e saem quando um job os contradiz."""

    def test_confirma_conta_e_contradicao_encerra(self):
        lembrados, sqls = [], []
        obs = {"confirma": [{"chave": "forma:testes:python -m pytest", "texto": "`python -m pytest` falha aqui"},
                            {"chave": "outra:coisa", "texto": "ignorada"}],
               "funcionou": ["forma:build:npm run build"], "hosts_ok": ["api.github.com"]}
        with mock.patch.object(memory.db, "one", return_value={"repo": "loja"}), mock.patch.object(memory, "_bench", return_value=False), \
             mock.patch.object(memory, "remember", side_effect=lambda *a, **k: lembrados.append(a[:3])), \
             mock.patch.object(memory.db, "q", side_effect=lambda sql, *a: sqls.append((sql, a))):
            memory.ambiente(7, obs)
        self.assertEqual(lembrados, [("loja", "ambiente", "forma:testes:python -m pytest")])
        sql, args = sqls[0]
        self.assertIn("kind = 'ambiente'", sql)
        self.assertEqual(args, ("contradito pelo job #7", "loja", ["forma:build:npm run build", "rede:api.github.com"]))

    def test_repositorio_do_benchmark_nao_aprende(self):
        with mock.patch.object(memory.db, "one", return_value={"repo": "bench"}), mock.patch.object(memory, "_bench", return_value=True), \
             mock.patch.object(memory, "remember") as rem:
            memory.ambiente(7, {"confirma": [{"chave": "rede:x.com", "texto": "t"}]})
        rem.assert_not_called()

    def test_bloco_traz_os_fatos_e_o_mecanismo_desligado_os_tira_da_consulta(self):
        mem = rows(("ambiente", "forma:testes:python -m pytest", "`python -m pytest` falha aqui; use `python3 -m pytest`.", []))
        calls = []
        with mock.patch.object(memory, "_bench", return_value=False), \
             mock.patch.object(memory.db, "q", side_effect=lambda sql, *a: calls.append(a) or mem):
            text = memory.block("loja", None)
            memory.block("loja", None, fatos=False)
        self.assertIn("Fatos do ambiente", text)
        self.assertIn("use `python3 -m pytest`", text)
        self.assertEqual([a[-1] for a in calls], [True, False])


class GateLimpo(unittest.TestCase):
    """A falha de gate registrada sai do prompt sozinha depois de 3 jobs seguidos em que o gate passou de primeira."""

    def run_gates(self, entries, paths=None):
        sqls = []

        def q(sql, *a):
            sqls.append((sql, a))
            return entries if sql.lstrip().startswith("SELECT") else []
        with mock.patch.object(memory, "_bench", return_value=False), mock.patch.object(memory.db, "q", side_effect=q):
            memory.gates_passed_first("loja", 12, {"gates": {"tests": {"ok": True}, "lint": {"ok": False}}}, paths)
        return sqls

    def test_conta_e_encerra_no_terceiro(self):
        sqls = self.run_gates([{"id": 1, "paths": [], "limpos": 0}, {"id": 2, "paths": [], "limpos": 2}])
        self.assertEqual(sqls[0][1][1], ["tests"])
        self.assertEqual(sqls[1], ("UPDATE repo_memory SET limpos = limpos + 1 WHERE id = %s", (1,)))
        self.assertIn("valid_to = now()", sqls[2][0])
        self.assertEqual(sqls[2][1], ("passou de primeira em 3 jobs seguidos (até o job #12)", 2))

    def test_outra_area_nao_conta(self):
        sqls = self.run_gates([{"id": 1, "paths": ["e2e/relatorio.spec.ts"], "limpos": 0}], ["src/frete/prazo.ts"])
        self.assertEqual(len(sqls), 1)

    def test_nova_falha_zera_a_contagem(self):
        sqls = []
        with mock.patch.object(memory, "_bench", return_value=False), mock.patch.object(memory.db, "q", side_effect=lambda sql, *a: sqls.append(sql)):
            memory.remember("loja", "gate", "tests", "Última falha: x", 3)
        self.assertIn("limpos = 0", sqls[0])

    def test_gates_de_primeira_chama_a_contagem(self):
        job = {"id": 5, "repo": "loja", "max_fixes": 2}
        r = {"ok": True, "gates": {"tests": {"ok": True}}}
        with mock.patch.object(graph, "job_of", return_value=job), mock.patch.object(graph, "dispatch", return_value=r), \
             mock.patch.object(graph.db, "merge_result"), mock.patch.object(graph.memory, "job_paths", return_value=["src/a.ts"]), \
             mock.patch.object(graph.memory, "gates_passed_first") as limpo:
            graph.gates({"fixes": 0})
            graph.gates({"fixes": 1})
        limpo.assert_called_once_with("loja", 5, r, ["src/a.ts"])

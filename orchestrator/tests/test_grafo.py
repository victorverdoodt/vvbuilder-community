"""O grafo que o painel desenha (grafo.py): sai do StateGraph compilado e é resolvido para o job. Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest

from app import ao_vivo, graph, grafo

BASE = {"ticket": {}, "flags": set(), "vvcloud": True, "revisor_paralelo": False}


def ids(g):
    return [n["id"] for n in g["nos"]]


def pares(g):
    return {(e["de"], e["para"]): e.get("rotulo") for e in g["arestas"]}


class Compilado(unittest.TestCase):
    def test_o_exportado_e_o_compilado(self):
        # Tudo ligado e com VVCloud: nenhuma aresta sai, e o que sobra é o compilado (sem o início).
        nos, arestas = grafo.compilado()
        g = graph.build(None).get_graph()
        self.assertEqual(set(nos), set(g.nodes))
        self.assertEqual({(e.source, e.target) for e in g.edges}, {(a, b) for a, b, _ in arestas})
        r = grafo.resolver({**BASE, "flags": {"fix_exige_diff", "criterio_auditado", "dividir"}, "triagem": True,
                            "ticket": {"kind": "projeto", "projeto": 1, "item": "62"}})
        # O braço puro do SWE-bench só aparece num job do benchmark (test_braco_puro).
        self.assertEqual(set(pares(r)), {(a, b) for a, b, _ in arestas if a != grafo.INICIO and "puro" not in (a, b)})
        sem = grafo.resolver({**BASE, "flags": set(), "ticket": {}})
        self.assertNotIn(("gates", "replan"), pares(sem))
        self.assertEqual(set(ids(r)), set(nos) - {grafo.INICIO, grafo.FIM, "puro"})

    def test_braco_puro(self):
        g = grafo.resolver({**BASE, "ticket": {"kind": "benchmark", "puro": True}})
        self.assertEqual(pares(g)[("code", "puro")], "braço puro do SWE-bench")
        self.assertNotIn(("code", "puro"), pares(grafo.resolver({**BASE, "ticket": {"kind": "benchmark"}})))

    def test_toda_condicional_tem_rotulo(self):
        _, arestas = grafo.compilado()
        sem = [(a, b) for a, b, c in arestas if c and (a, b) not in grafo.ROTULOS]
        self.assertEqual(sem, [], "aresta condicional nova no graph.build: dê o rótulo em grafo.ROTULOS")
        sobra = set(grafo.ROTULOS) - {(a, b) for a, b, _ in arestas}
        self.assertEqual(sobra, set(), "rótulo de uma aresta que o graph.build não tem mais")
        self.assertTrue(set(grafo.CONDICOES) <= {(a, b) for a, b, _ in arestas})
        self.assertTrue(all(s["passo"] in grafo.compilado()[0] for s in grafo.SUBPASSOS))

    def test_todo_no_tem_nome(self):
        nos, _ = grafo.compilado()
        self.assertEqual([n for n in nos if n not in grafo.NOMES and n not in (grafo.INICIO, grafo.FIM)], [])


class Resolvido(unittest.TestCase):
    def test_sem_esteira_nova_como_hoje(self):
        g = grafo.resolver(BASE)
        self.assertEqual(g["linha"], ["plan", "code", "gates", "evidence", "critique", "score", "review", "deliver", "release", "production"])
        self.assertNotIn("replan", ids(g))  # sem fix_exige_diff o Fixer não volta ao Planner
        self.assertEqual((pares(g)[("gates", "fix")], pares(g)[("critique", "fix")]), ("gate falhou", "bloqueante"))
        self.assertEqual((g["dentro"], g["esteira_nova"]), ({}, []))

    def test_esteira_do_repositorio_sem_vvcloud(self):
        # A esteira declarada só com desenvolver (esteira.yaml): o job acaba na entrega, sem staging nem produção.
        g = grafo.resolver({**BASE, "vvcloud": False})
        self.assertNotIn("release", ids(g))
        self.assertNotIn("production", ids(g))
        self.assertEqual(g["linha"][-1], "deliver")

    def test_esteira_nova_ligada(self):
        ctx = {**BASE, "flags": {"smoke_antes", "descobrir", "documentar", "fix_exige_diff", "gate_uma_passada", "visual_fechada"},
               "ticket": {"kind": "projeto", "descobrir": True, "gates_completos": True}, "revisor_paralelo": True}
        g = grafo.resolver(ctx)
        self.assertEqual(g["linha"][:6], ["plan", "discover", "code", "smoke", "gates", "evidence"])
        p = pares(g)
        self.assertEqual(p[("smoke", "fix")], "nao_alcancado")
        self.assertEqual(p[("fix", "replan")], "fix sem diff")
        self.assertIn(("replan", "fix"), p)
        self.assertIn(("fix", "smoke"), p)  # a volta do Fixer passa de novo pelo smoke
        self.assertNotIn(("fix", "gates"), p)
        self.assertIn(("deliver", "documentar"), p)
        self.assertIn(("discover", "question"), p)  # o discover roda dentro do plano, antes da decisão
        self.assertEqual([s["id"] for s in g["dentro"]["gates"]], ["uma_passada", "revisor"])
        self.assertEqual([s["id"] for s in g["dentro"]["critique"]], ["visual"])
        self.assertEqual(g["esteira_nova"], sorted(ctx["flags"]))

    def test_descobrir_so_no_item_marcado(self):
        g = grafo.resolver({**BASE, "flags": {"descobrir"}, "ticket": {"kind": "projeto"}})
        self.assertNotIn("discover", ids(g))


def task(key, status="done", result=None):
    return {"key": key, "status": status, "result": result, "worker": "w1", "created_at": None, "claimed_at": None, "finished_at": None}


def job(status="running", step=None, result=None):
    return {"id": 1, "status": status, "current_step": step, "score": None, "max_fixes": 2, "result": result or {}}


class AoVivo(unittest.TestCase):
    def setUp(self):
        self.g = grafo.resolver({**BASE, "flags": {"smoke_antes", "fix_exige_diff", "documentar", "visual_fechada"},
                                 "ticket": {"kind": "projeto"}})

    def st(self, e):
        return {n["id"]: n["status"] for n in e["nos"]}

    def test_smoke_reprovou_vai_ao_fixer(self):
        gates0 = task("gates-0", result={"ok": False, "gates": {"smoke": {"ok": False, "nao_alcancado": ["x: status = nao_alcancado"]}}})
        e = ao_vivo.esteira(job(step="fix-1"), [task("plan"), task("code"), gates0, task("fix-1", "running")], self.g)
        self.assertEqual(e["trilha"], ["plan", "code", "smoke", "fix"])
        s = self.st(e)
        self.assertEqual((s["smoke"], s["gates"], s["fix"]), ("falhou", "pulado", "rodando"))
        self.assertEqual(next(n for n in e["nos"] if n["id"] == "smoke")["detalhe"], "nao_alcancado")

    def test_smoke_rodando_pelo_que_o_worker_declara(self):
        tasks = [task("plan"), task("code"), task("gates-0", "running")]
        e = ao_vivo.esteira(job(step="gates-0"), tasks, self.g, {"gates-0": {"smoke": "rodando"}})
        self.assertEqual((e["ativo"], self.st(e)["smoke"]), ("smoke", "rodando"))
        e = ao_vivo.esteira(job(step="gates-0"), tasks, self.g, {"gates-0": {"smoke": "ok", "testes": "rodando"}})
        self.assertEqual((e["ativo"], self.st(e)["smoke"], self.st(e)["gates"]), ("gates", "ok", "rodando"))
        self.assertEqual(e["trilha"], ["plan", "code", "smoke", "gates"])

    def test_replanejar_e_ficha(self):
        tasks = [task("plan"), task("code"), task("gates-0", result={"ok": False, "gates": {"smoke": {"ok": True}}}), task("fix-1"),
                 task("replan-1"), task("fix-2"), task("gates-2", result={"ok": True, "gates": {}}), task("evidence-2"), task("critique-2"),
                 task("deliver")]
        e = ao_vivo.esteira(job("delivered"), tasks, self.g, ficha=True)
        self.assertEqual(e["trilha"][3:8], ["gates", "fix", "replan", "fix", "smoke"])
        self.assertEqual((self.st(e)["replan"], self.st(e)["documentar"]), ("ok", "ok"))
        self.assertEqual(e["trilha"][-1], "documentar")

    def test_visual_inconclusiva_e_fim(self):
        crit = {"findings": [], "verdict": "aprovar", "visual_exigido": True}
        e = ao_vivo.esteira(job("awaiting_approval", result={"critique": crit}), [task("plan"), task("code"), task("critique")], self.g)
        c = next(n for n in e["nos"] if n["id"] == "critique")
        self.assertEqual((c["status"], c["dentro"][0]["status"]), ("inconclusivo", "inconclusivo"))
        e = ao_vivo.esteira(job("gates_failed"), [task("plan"), task("code"), task("gates-0", result={"ok": False})], self.g)
        self.assertEqual((self.st(e)["gates_failed"], e["trilha"][-1]), ("falhou", "gates_failed"))

    def test_declarados(self):
        linhas = [{"step": "gates-0", "text": "[subpasso] smoke rodando"}, {"step": "gates-0", "text": "[subpasso] smoke ok"},
                  {"step": "gates-0", "text": "[subpasso] revisor rodando"}, {"step": None, "text": "[subpasso] x y"}]
        self.assertEqual(ao_vivo.subpassos_declarados(linhas), {"gates-0": {"smoke": "ok", "revisor": "rodando"}})



class Auditoria(unittest.TestCase):
    def test_o_auditor_so_no_item_com_a_flag(self):
        item = {"kind": "projeto", "projeto": 1, "item": "62"}
        com = grafo.resolver({**BASE, "flags": {"criterio_auditado"}, "ticket": item})
        self.assertEqual(pares(com)[("critique", "auditoria")], "aprovou")
        self.assertEqual(pares(com)[("auditoria", "fix")], "prova não mede")
        for ctx in ({**BASE, "ticket": item}, {**BASE, "flags": {"criterio_auditado"}},
                    {**BASE, "flags": {"criterio_auditado"}, "ticket": {**item, "resolver_conflito": {"pr": 1}}}):
            self.assertNotIn("auditoria", ids(grafo.resolver(ctx)))


if __name__ == "__main__":
    unittest.main()


import os  # noqa: E402

DB = os.environ.get("VVBUILDER_TEST_DB")


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class ProjetoDeTeste(unittest.TestCase):
    """Uma esteira customizada num projeto de teste: o grafo da rota é o que o job roda."""

    def setUp(self):
        from tests.test_drenagem import Drenagem
        Drenagem.setUp(self)
        self.addCleanup(Drenagem.tearDown, self)
        from app import db, projetos
        db.script(projetos.SCHEMA)
        self.db = db

    def test_rota_le_a_esteira_do_projeto_e_do_repositorio(self):
        db = self.db
        p = db.one("INSERT INTO projetos (repo, objetivo, agent, teto_usd, esteira_nova) VALUES ('d/r', 'o', 'simulado', 5, %s) "
                   "RETURNING id", db.j(["smoke_antes", "fix_exige_diff"]))["id"]
        j = db.one("INSERT INTO jobs (title, issue, repo, agent, ticket) VALUES ('t', 'i', 'd/r', 'simulado', %s) RETURNING id",
                   db.j({"kind": "projeto", "projeto": p}))["id"]
        g = grafo.grafo_do_job(j)
        self.assertEqual(g["esteira_nova"], ["fix_exige_diff", "smoke_antes"])
        self.assertIn("smoke", g["linha"])
        self.assertIn("replan", ids(g))
        self.assertNotIn("release", ids(g))  # d/r sem VVCloud: a esteira dele acaba na entrega
        db.q("UPDATE repos SET vvcloud_app = 'app' WHERE name = 'd/r'")
        self.assertEqual(grafo.grafo_do_job(j)["linha"][-2:], ["release", "production"])
        db.q("UPDATE projetos SET esteira_nova = '[]' WHERE id = %s", p)
        self.assertEqual(grafo.grafo_do_job(j), grafo.resolver({**BASE, "vvcloud": True, "ticket": {"kind": "projeto", "projeto": p}}))

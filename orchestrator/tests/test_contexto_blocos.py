"""O prompt bloco a bloco (contexto/blocos.py), a agregação das rotas (contexto/api.py) e o replay de contexto
(contexto/replay.py): fase 0 do orquestrador token-eficiente. Sem banco, salvo a classe do fim (VVBUILDER_TEST_DB).

    cd orchestrator && python3 -m unittest tests.test_contexto_blocos
"""

from __future__ import annotations

import os
import unittest

from app import graph
from app.contexto import api, blocos, replay

DB = os.environ.get("VVBUILDER_TEST_DB")

MAPA = ("Mapa do repositório (arquivos de código, sem testes nem gerados, com os símbolos e as rotas que declaram; use para ir "
        "direto ao arquivo, sem listar pastas):\n```\nsrc/loja/pedidos.ts: buscar, criar\nsrc/loja/estoque.ts: reservar\n```")


def prompt_fix(history: str = "- rodada 1: mexeu em src/loja/pedidos.ts") -> str:
    return graph.prompt("fix", title="Pedido inexistente devolve 500", issue="GET /pedidos/9 quebra", plan="1. tratar o 404 em src/loja/pedidos.ts",
                        history=history, failures="tests: falhou em test/pedidos.test.ts:12\nesperado 404, veio 500",
                        gates="- tests: npm test", trechos_falha="", ciclo_curto="npm test")


def prompt_code() -> str:
    p = graph.prompt("code", title="Reservar estoque", issue="Reservar ao criar", plan="Mexer em src/loja/estoque.ts", gates="npm test",
                     mapa=MAPA, trechos="")
    return graph.before_job(p, "## O que a esteira aprendeu neste repositório\n\n- os testes ficam em test/")


def ler(caminho: str) -> dict:
    return {"kind": "tool_use", "name": "Read", "input": {"file_path": caminho}}


class Segmentar(unittest.TestCase):
    def test_blocos_do_fix_na_ordem_e_com_as_estabilidades(self):
        nomes = [(b["nome"], b["estabilidade"]) for b in blocos.segmentar(prompt_fix())]
        self.assertEqual(nomes[0], ("regras_papel", "papel"))
        self.assertIn(("gates", "repo"), nomes)
        ordem = [n for n, _ in nomes]
        for antes, depois in (("gates", "job"), ("job", "issue"), ("issue", "plano"), ("plano", "historico"), ("historico", "falhas")):
            self.assertLess(ordem.index(antes), ordem.index(depois))
        self.assertIn(("falhas", "rodada"), nomes)

    def test_os_blocos_cobrem_o_prompt_inteiro(self):
        p = prompt_code()
        bs = blocos.segmentar(p)
        self.assertEqual(bs[0]["inicio"], 0)
        self.assertEqual(bs[-1]["fim"], len(p))
        self.assertEqual(sum(b["chars"] for b in bs), len(p))
        for a, b in zip(bs, bs[1:]):
            self.assertEqual(a["fim"], b["inicio"])

    def test_prefixo_ate_o_primeiro_bloco_do_job(self):
        m = blocos.medir(prompt_code(), [], "claude")
        classes = {b["nome"]: b["classe"] for b in m["itens"]}
        self.assertEqual(classes["regras_papel"], "prefixo")
        self.assertEqual(classes["mapa"], "prefixo")
        # A memória entra antes do "## Este job", mas muda por job: dela em diante, nada mais cacheia entre jobs.
        self.assertEqual(classes["memoria"], "variavel")
        self.assertEqual(classes["plano"], "variavel")

    def test_prompt_vazio_e_sem_marca(self):
        self.assertEqual([b["nome"] for b in blocos.segmentar("")], ["regras_papel"])
        m = blocos.medir("só um texto livre", None, "codex")
        self.assertEqual([b["nome"] for b in m["itens"]], ["regras_papel"])
        self.assertEqual(m["familia"], "padrao")


class Uso(unittest.TestCase):
    def test_caminhos(self):
        cit = blocos.caminhos("abra `src/a.py:12`, depois ./lib/b.ts e Program.cs; não http://x.com/y nem v1.2; cat /w/src/c.py")
        self.assertEqual(cit, {"src/a.py", "lib/b.ts", "Program.cs", "/w/src/c.py"})

    def test_usado_pelo_read_absoluto_e_pelo_comando(self):
        eventos = [ler("/work/repo/src/loja/pedidos.ts"), {"kind": "tool_use", "name": "Bash", "input": {"command": "grep -n x test/pedidos.test.ts"}},
                   {"kind": "tool_use", "name": "Read", "input": {"file_path": "/work/repo/src/outro/coisa.ts"}}]
        m = blocos.medir(prompt_fix(), eventos, "claude")
        por = {b["nome"]: b for b in m["itens"]}
        self.assertEqual((por["plano"]["citados"], por["plano"]["usados"]), (1, 1))
        self.assertEqual((por["falhas"]["citados"], por["falhas"]["usados"]), (1, 1))
        self.assertEqual(por["falhas"]["aresta"], "gates→fixer")
        # O arquivo que nenhum bloco citou é o que o agente teve de ir buscar.
        self.assertEqual(m["fora"], 1)
        self.assertEqual(m["lidos"], 3)

    def test_bloco_citado_e_nao_aberto(self):
        m = blocos.medir(prompt_code(), [ler("src/loja/estoque.ts")], "claude")
        mapa = next(b for b in m["itens"] if b["nome"] == "mapa")
        self.assertEqual((mapa["citados"], mapa["usados"]), (2, 1))

    def test_tokens_por_familia(self):
        self.assertEqual(blocos.tokens(350, "claude"), 100)
        self.assertEqual(blocos.tokens(400, "padrao"), 100)
        self.assertEqual(blocos.familia("opencode", "anthropic/claude-sonnet-5-5"), "claude")
        self.assertEqual(blocos.familia("opencode", "deepseek/deepseek-v4-pro"), "padrao")

    def test_prompt_cortado_anota_os_omitidos(self):
        p = "a" * 100 + "\n… (5000 caracteres omitidos) …\n" + "b" * 100
        self.assertEqual(blocos.medir(p)["omitidos"], 5000)

    def test_sobra_da_cli_so_de_um_turno(self):
        p = "x" * 4000
        rs = [{"agent": "codex", "turns": 1, "data": {"prompt": p, "contexto": 21000}},
              {"agent": "codex", "turns": 1, "data": {"prompt": p, "contexto": 23000}},
              {"agent": "codex", "turns": 5, "data": {"prompt": p, "contexto": 90000}}]
        s = blocos.sobra_da_cli(rs)
        self.assertEqual(s["codex"]["n"], 2)
        self.assertEqual(s["codex"]["p50"], 22000)


def execucao(i: int, step: str, prompt: str, eventos: list, agent: str = "claude", **tok) -> dict:
    return {"id": i, "job_id": 1, "step": step, "agent": agent, "model": None, "turns": tok.get("turns", 10), "input_tokens": tok.get("entrada", 1000),
            "cache_read_tokens": tok.get("lido", 50000), "output_tokens": 800, "cost_usd": 0.2, "prompt": prompt, "events": eventos,
            "blocos": None, "contexto": None}


class Agregar(unittest.TestCase):
    def test_por_bloco_aresta_e_passo(self):
        rs = [execucao(1, "fix", prompt_fix(), [ler("src/loja/pedidos.ts")]), execucao(2, "fix-2", prompt_fix(), []),
              execucao(3, "code", prompt_code(), [ler("src/loja/estoque.ts")])]
        a = api.agregar(rs)
        self.assertEqual(a["execucoes"], 3)
        plano_fix = next(b for b in a["blocos"] if b["passo"] == "fix" and b["bloco"] == "plano")
        self.assertEqual((plano_fix["execucoes"], plano_fix["citados"], plano_fix["usados"], plano_fix["uso"]), (2, 2, 1, 0.5))
        arestas = {x["aresta"]: x for x in a["arestas"]}
        self.assertEqual(arestas["gates→fixer"]["execucoes"], 2)
        passos = {p["passo"]: p for p in a["passos"]}
        self.assertEqual(passos["fix"]["execucoes"], 2)
        self.assertGreater(passos["code"]["prefixo_fracao"], 0.5)

    def test_usa_a_medida_gravada(self):
        gravada = {"versao": 1, "tokens": 10, "itens": [{"nome": "mapa", "estabilidade": "repo", "classe": "prefixo", "tokens": 10, "citados": 1, "usados": 1}]}
        r = {**execucao(1, "plan", None, None), "blocos": gravada}
        self.assertIs(api.medida(r), gravada)

    def test_passo(self):
        self.assertEqual([api.passo(s) for s in ("fix-3", "code-r2", "critique", "fix-r1-2", None)], ["fix", "code", "critique", "fix", "?"])


class Replay(unittest.TestCase):
    def casos(self):
        return replay.casos([execucao(1, "code", prompt_code(), [ler("src/loja/estoque.ts")]),
                             execucao(2, "fix", prompt_fix(), [ler("src/loja/pedidos.ts")])])["casos"]

    def test_caso_so_tem_numeros_e_nomes(self):
        c = self.casos()[0]
        texto = repr(c)
        self.assertNotIn("Reservar", texto)
        self.assertNotIn("estoque.ts", texto)
        self.assertEqual(c["passo"], "code")

    def test_hoje_oraculo_e_sem_bloco(self):
        cs = self.casos()
        hoje = replay.pontuar(cs, replay.hoje)
        orac = replay.pontuar(cs, replay.oraculo)
        self.assertEqual(hoje["total"]["faltas"], 0)
        self.assertGreater(hoje["total"]["desperdicio"], 0)  # o histórico e as falhas do fix citam e não foram abertos
        self.assertEqual(orac["total"]["desperdicio"], 0)
        self.assertLess(orac["total"]["saldo"], hoje["total"]["saldo"])
        sem_mapa = replay.pontuar(cs, replay.politica("sem_mapa"))
        self.assertEqual(sem_mapa["por_passo"]["code"]["faltas"], 1)
        comp = replay.comparar(cs, ["oraculo", "sem_mapa"])
        self.assertLess(comp["oraculo"]["delta_saldo"]["fix"], 0)

    def test_orcamento_d13_no_replay(self):
        cs = self.casos()
        # Cabe tudo nos dois casos pequenos: a escolha do orçamento é a de hoje.
        self.assertEqual(replay.pontuar(cs, replay.politica("orcamento"))["total"], replay.pontuar(cs, replay.hoje)["total"])
        grande = [{**c, "blocos": [{**b, "tokens": b["tokens"] * 10000} if b["nome"] == "mapa" else b for b in c["blocos"]]} for c in cs]
        r = replay.comparar(grande, ["orcamento"])
        self.assertLess(r["orcamento"]["delta_saldo"]["code"], 0)  # tirar o mapa gigante paga a falta de um arquivo

    def test_politica_desconhecida(self):
        with self.assertRaises(ValueError):
            replay.politica("tudo")


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Gravado(unittest.TestCase):
    def setUp(self):
        from app import db, metrics, observability
        if db.DATABASE_URL != DB or db.pool.closed:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            db.DATABASE_URL = DB
            db.pool = ConnectionPool(DB, min_size=1, max_size=5, open=False,
                                     kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
        if db.pool.closed:
            db.pool.open(wait=True)
        with db.pool.connection() as c:
            c.execute("DROP SCHEMA public CASCADE")
            c.execute("CREATE SCHEMA public")
        db.init()
        db.script(observability.SCHEMA)
        db.script(metrics.SCHEMA)
        self.db, self.observability = db, observability

    def test_record_run_grava_os_blocos_e_as_rotas_leem(self):
        db = self.db
        job = db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', 'i', 'r', 'claude') RETURNING id")["id"]
        task = db.one("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, 'fix-2', 'fix', '{}') RETURNING id", job)["id"]
        self.observability.record_run(task, {"agent": "claude", "prompt": prompt_fix(), "events": [ler("src/loja/pedidos.ts")],
                                             "usage": {"input": 100, "cache_read": 900, "cache_creation": 0, "output": 10}, "turns": 3})
        # Uma execução antiga, de antes da fase 0: sem data.blocos, medida pelo prompt guardado.
        db.q("INSERT INTO agent_runs (job_id, step, agent, started_at, input_tokens, data) VALUES (%s, 'code', 'claude', now(), 5, %s)",
             job, db.j({"prompt": prompt_code()}))
        gravado = db.one("SELECT data->'blocos' AS b FROM agent_runs WHERE step = 'fix-2'")["b"]
        self.assertEqual(gravado["versao"], blocos.VERSAO)
        self.assertIn("falhas", [b["nome"] for b in gravado["itens"]])
        por_job = api.api_job_contexto(job)
        self.assertEqual([e["step"] for e in por_job["execucoes"]], ["fix-2", "code"])
        self.assertTrue(all(e["itens"] for e in por_job["execucoes"]))
        db.q("UPDATE agent_runs SET started_at = now()")
        geral = api.api_contexto(dias=7)
        self.assertEqual(geral["execucoes"], 2)
        self.assertIn("code", {p["passo"] for p in geral["passos"]})
        tok = api.api_tokens(dias=7)
        self.assertEqual({(x["passo"], x["modelo"]) for x in tok["linhas"]}, {("fix", "barato")})  # a antiga não tem turnos: fica de fora


if __name__ == "__main__":
    unittest.main()

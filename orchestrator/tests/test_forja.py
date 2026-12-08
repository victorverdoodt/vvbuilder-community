"""A forja em sombra (forja.py): a assinatura de cada chamada, o recurso da janela e as formas propostas.
Sem banco, salvo a classe do fim (VVBUILDER_TEST_DB).

    cd orchestrator && python3 -m unittest tests.test_forja
"""

from __future__ import annotations

import os
import unittest

from app import forja

DB = os.environ.get("VVBUILDER_TEST_DB")


def ev(i: int, nome: str, entrada, t0: float, t1: float, saida: str = "ok", erro: bool = False) -> list[dict]:
    return [{"kind": "tool_use", "id": i, "name": nome, "input": entrada, "t": t0},
            {"kind": "tool_result", "id": i, "output": saida, "error": erro, "t": t1}]


class Assinatura(unittest.TestCase):
    def test_programa_e_subcomando_sem_caminho(self):
        a = forja.assinatura
        self.assertEqual(a("Bash", {"command": "cd /w/job-3/r && CI=1 npm run build -- --prod"}), "Bash: npm run build")
        self.assertEqual(a("Bash", {"command": "timeout 600 python3 -m pytest tests/x.py -q"}), "Bash: python3 -m pytest")
        self.assertEqual(a("Bash", {"command": "dotnet test src/A.csproj"}), "Bash: dotnet test")
        self.assertEqual(a("Bash", {"command": "ls -la src/"}), "Bash: ls")
        self.assertEqual(a("run_shell_command", {"command": "git status"}), "run_shell_command: git status")
        self.assertEqual(a("Read", {"file_path": "/a/b.py"}), "Read")

    def test_entrada_guardada_como_texto_json_mesmo_cortado(self):
        # Em produção, 29 mil chamadas caíam numa assinatura só ("bash: {\"command\":"): a entrada vinha como texto.
        a = forja.assinatura
        self.assertEqual(a("bash", '{"command":"npm run build","description":"x"}'), "bash: npm run build")
        self.assertEqual(a("bash", '{"command":"cd /w && git status --short'), "bash: git status")
        self.assertEqual(a("bash", '{"command":"grep -rn foo /opt/vvpost\\nls'), "bash: grep")
        self.assertEqual(a("bash", '{"command":'), "bash: ?")


class Chamadas(unittest.TestCase):
    def test_tempo_saida_e_recurso_da_janela(self):
        serie = [[0, 0.1, 500, 10, None, None], [20, 3.0, 2500, 10, None, None], [40, 3.0, 2600, 900, None, None],
                 [60, 0.2, 600, 900, None, None]]
        cs = forja.chamadas(ev(1, "Bash", {"command": "make build"}, 10, 50, "x" * 100), serie)
        c = cs[0]
        self.assertEqual((c["sig"], c["s"], c["chars"]), ("Bash: make build", 40.0, 100))
        self.assertEqual(c["amostras"], 2)
        self.assertAlmostEqual(c["cpu_s"], 120.0)
        self.assertEqual(c["mem_mb"], 2100)
        self.assertEqual(c["disco_mb"], 890)

    def test_sem_serie_so_tempo(self):
        c = forja.chamadas(ev(1, "Read", {"file_path": "a"}, 0, 1))[0]
        self.assertNotIn("cpu_s", c)


def execucao(job: int, eventos: list, passo: str = "code", serie: list | None = None) -> dict:
    return {"job": job, "passo": passo, "chamadas": forja.chamadas(eventos, serie), "serie": bool(serie)}


class Formas(unittest.TestCase):
    def test_comando_pesado_em_muitos_jobs_vira_servico_ou_script(self):
        exs = [execucao(j, ev(1, "Bash", {"command": "ghidra-headless analyze"}, 1000 * j, 1000 * j + 300)) for j in range(6)]
        r = forja.propor(exs, 30)
        p = r["propostas"][0]
        self.assertEqual(p["assinatura"], "Bash: ghidra-headless")
        self.assertEqual({f["forma"] for f in p["formas"]}, {"script", "servico"})
        self.assertGreater(p["formas"][0]["v_mes"], 0)

    def test_repetido_no_mesmo_job_vira_cache(self):
        evs = ev(1, "Bash", {"command": "npm test"}, 0, 120) + ev(2, "Bash", {"command": "npm test"}, 200, 320, erro=True)
        a = forja.agregar([execucao(1, evs)])["Bash: npm test"]
        self.assertEqual(a["repetidas"], 1)
        self.assertIn("cache", [f["forma"] for f in forja.formas({**a, "sig": "Bash: npm test"}, 1)])

    def test_chamadas_ao_mesmo_tempo_de_jobs_diferentes_viram_lote(self):
        exs = [execucao(j, ev(1, "Bash", {"command": "cargo build"}, 0 + j, 100 + j)) for j in range(3)]
        a = forja.agregar(exs)["Bash: cargo build"]
        self.assertEqual(a["sobrepostas"], 2)

    def test_sequencia_comum_vira_macro(self):
        exs = []
        for j in range(30):
            evs = []
            for k in range(10):
                evs += ev(3 * k, "Grep", {"pattern": "x"}, 10 * k, 10 * k + 1) + ev(3 * k + 1, "Read", {"file_path": "a"}, 10 * k + 2, 10 * k + 3)
            exs.append(execucao(j, evs))
        r = forja.propor(exs, 30)
        macros = [p for p in r["propostas"] if p["escolhida"] == "macro"]
        self.assertTrue(any(p["assinatura"] == "Grep → Read" for p in macros))

    def test_pouco_ganho_nao_vira_proposta(self):
        exs = [execucao(1, ev(1, "Read", {"file_path": "a"}, 0, 1))]
        self.assertEqual(forja.propor(exs, 30)["propostas"], [])


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class Api(unittest.TestCase):
    def setUp(self):
        from app import db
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
        from app import observability
        db.script(observability.SCHEMA)
        self.db = db

    def test_le_o_registro(self):
        r = forja.api_forja("dono/r")
        self.assertEqual((r["execucoes"], r["propostas"]), (0, []))


if __name__ == "__main__":
    unittest.main()

"""A taxonomia dos turnos (turnos.py): o tipo de cada chamada, a cauda sem edição e o agregado por passo."""

from __future__ import annotations

import json
import os
import unittest

from app import turnos


def uso(nome, entrada):
    return {"kind": "tool_use", "name": nome, "input": entrada}


def bash(cmd):
    return uso("Bash", {"command": cmd})


class Tipos(unittest.TestCase):
    def tipos(self, eventos, prompt=""):
        return dict(turnos.classificar(eventos, prompt)["tipos"])

    def test_cada_tipo(self):
        prompt = "Corrija `src/app/conta.py` e o teste."
        ev = [uso("Read", {"file_path": "/repo/src/app/conta.py"}),   # citada no prompt
              uso("Read", {"file_path": "src/outro.py"}),
              uso("Grep", {"pattern": "def x"}),
              bash("rg conta src"),
              uso("Edit", {"file_path": "src/app/conta.py", "old_string": "a", "new_string": "b"}),
              bash("sed -i 's/a/b/' src/app/conta.py"),
              bash("python3 -m pytest tests -q"),
              bash("cd web && npm run build"),
              bash("sleep 30"),
              bash("tail -f build.log"),
              uso("Read", {"file_path": "src/outro.py"}),               # a mesma de antes, mas com edição no meio
              uso("WebFetch", {"url": "https://x"}),
              {"kind": "tool_result", "id": "1"}]
        self.assertEqual(self.tipos(ev, prompt), {"leitura_citada": 1, "leitura": 2, "busca": 2, "edicao": 2,
                                                  "verificacao": 2, "espera": 2, "outro": 1})

    def test_entrada_como_texto_json_e_shell_do_opencode(self):
        ev = [uso("bash", json.dumps({"command": "cat src/a.py"})), uso("bash", json.dumps({"command": "cat src/a.py"}))]
        self.assertEqual(self.tipos(ev, "veja src/a.py"), {"leitura_citada": 1, "repeticao": 1})

    def test_edicao_repetida_continua_edicao(self):
        e = uso("Write", {"file_path": "a.py", "content": "x"})
        self.assertEqual(self.tipos([e, e]), {"edicao": 2})

    def test_sondagem_e_espera_e_repeticao_zera_na_edicao(self):
        ev = [bash("sleep 30"), bash("sleep 30"), bash("pytest"), bash("pytest"),
              uso("Edit", {"file_path": "a.py"}), bash("pytest"), bash("pytest")]
        self.assertEqual(self.tipos(ev), {"espera": 2, "verificacao": 2, "repeticao": 2, "edicao": 1})

    def test_cauda_depois_da_ultima_edicao_sem_verificacao(self):
        ev = [bash("ls"), uso("Edit", {"file_path": "a.py"}), bash("pytest"), bash("npm run build"), bash("sleep 5"),
              bash("grep x .")]
        c = turnos.classificar(ev)
        self.assertEqual((c["chamadas"], c["cauda"], c["editou"]), (6, 2, True))
        self.assertEqual(dict(c["cauda_tipos"]), {"espera": 1, "busca": 1})
        self.assertEqual(turnos.classificar([bash("ls"), bash("ls -la")])["cauda"], 2)
        self.assertEqual(turnos.classificar(None)["chamadas"], 0)


class Agregado(unittest.TestCase):
    def test_por_passo_esperar_e_progresso(self):
        longa = [uso("Edit", {"file_path": "a.py"})] + [bash(f"grep x{i} .") for i in range(8)]
        curta = [bash("ls")] + [uso("Edit", {"file_path": f"a{i}.py"}) for i in range(3)] + [bash("pytest")]
        espera = [bash("sleep 10"), uso("Edit", {"file_path": "b.py"})]
        out = turnos.agregar([{"passo": "fix", "events": longa, "teto": True},
                              {"passo": "fix", "events": curta, "teto": True},
                              {"passo": "code", "events": espera, "teto": False},
                              {"passo": "plan", "events": [bash("ls")] * 9, "teto": True}])
        fix, code = out["fix"], out["code"]
        self.assertEqual(fix["execucoes"], 2)
        self.assertEqual(fix["chamadas"], 14)
        self.assertEqual(fix["tipos"]["busca"]["n"], 9)
        self.assertFalse(fix["esperar"])
        self.assertTrue(code["esperar"])  # 1 de 2 chamadas é espera, acima de 5%
        self.assertEqual(fix["progresso"], {"teto": 2, "sem_progresso": 1, "cauda_p50": 8, "cauda_tipos": {"busca": 8},
                                            "chamadas_poupadas": 3})
        self.assertIsNone(out["plan"]["progresso"])  # o plan não edita: sem sinal de progresso
        self.assertEqual(code["progresso"]["teto"], 0)
        self.assertIsNone(code["progresso"]["cauda_p50"])


@unittest.skipUnless(os.environ.get("VVBUILDER_TEST_DB"), "sem VVBUILDER_TEST_DB")
class Banco(unittest.TestCase):
    def test_rota_le_os_eventos_e_o_teto_da_tarefa(self):
        from app import db, observability
        url = os.environ["VVBUILDER_TEST_DB"]
        if db.DATABASE_URL != url or db.pool.closed:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            db.DATABASE_URL = url
            db.pool = ConnectionPool(url, min_size=1, max_size=5, open=False,
                                     kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
        if db.pool.closed:
            db.pool.open(wait=True)
        db.init()
        observability.init()
        db.q("DELETE FROM agent_runs WHERE job_id IN (SELECT id FROM jobs WHERE repo = 'dono/taxo')")  # o banco de teste fica
        job = db.one("INSERT INTO jobs (title, issue, repo, agent) VALUES ('t', 'i', 'dono/taxo', 'opencode') RETURNING id")["id"]
        task = db.one("""INSERT INTO tasks (job_id, key, step, payload, status, error) VALUES
                         (%s, 'fix-1', 'fix', '{}', 'failed', 'limite: 40 turnos, acima do teto') RETURNING id""", job)["id"]
        ev = [uso("Edit", {"file_path": "a.py"})] + [bash(f"grep y{i} .") for i in range(6)]
        db.q("INSERT INTO agent_runs (job_id, task_id, step, agent, data) VALUES (%s, %s, 'fix-1', 'opencode', %s)",
             job, task, db.j({"events": ev, "prompt": "p"}))
        out = turnos.api_turnos("dono/taxo", 1)["passos"]["fix"]
        self.assertEqual(out["tipos"]["busca"]["n"], 6)
        self.assertEqual(out["progresso"]["sem_progresso"], 1)

    def test_projecao_no_registro(self):
        from app import db, registro
        self.test_rota_le_os_eventos_e_o_teto_da_tarefa()  # abre o banco
        registro.init()
        db.q("DELETE FROM nucleo_estatisticas WHERE alvo IN ('turno_tipo', 'cauda') AND chave = 'fix'")
        ev = [uso("Edit", {"file_path": "a.py"})] + [bash(f"grep z{i} .") for i in range(6)]
        for _ in range(9):
            turnos.observar_execucao("fix-2", ev, "p")
        self.assertAlmostEqual(registro.quantil("turno_tipo", ["fix"], 0.5, "busca")[0], 6, places=6)
        self.assertAlmostEqual(registro.quantil("cauda", ["fix"], 0.5)[0], 6, places=6)


if __name__ == "__main__":
    unittest.main()

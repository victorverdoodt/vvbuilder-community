"""D14 em sombra (sessao.py): retomar a sessão do Fixer ou começar nova, pela recompensa imediata da rodada."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from app import sessao

DIA = 86400.0


def ob(job, acao, passou, leitura, em, classe="gates", rodada=2, repo="r"):
    return {"job": job, "key": f"fix-{rodada}", "repo": repo, "classe": classe, "rodada": rodada, "acao": acao,
            "leitura": leitura, "passou": passou, "r": sessao.recompensa(passou, leitura), "decidido_em": em - 3600,
            "em": em}


class Puro(unittest.TestCase):
    def test_recompensa(self):
        self.assertAlmostEqual(sessao.recompensa(True, 0), 1.0)
        self.assertAlmostEqual(sessao.recompensa(False, sessao.TOKENS_REF * 2), 0.0)
        self.assertAlmostEqual(sessao.recompensa(True, sessao.TOKENS_REF / 2), 1 - sessao.PESO_TOKENS / 2)
        self.assertGreater(sessao.recompensa(False, 0), sessao.recompensa(False, 600_000))

    def test_faixa_e_classe(self):
        self.assertEqual([sessao.faixa(n) for n in (2, 3, 4, 9)], ["2", "3", "4+", "4+"])
        self.assertEqual(sessao.classe_da_falha({"classe_falha": "revisor"}), "revisor")
        self.assertEqual(sessao.classe_da_falha({"pacote_falhas": {"x": 1}}), "gates")
        self.assertEqual(sessao.classe_da_falha({}), "outra")

    def test_sem_dado_fica_com_o_de_hoje(self):
        post = sessao.posterior([], "r", "gates", 2, 10 * DIA)
        self.assertEqual(sessao.escolheria(post, "retomar"), "retomar")
        self.assertEqual(sessao.escolheria(post, "nova"), "nova")

    def test_a_frota_ensina_o_repositorio_sem_dado(self):
        # Nos outros repositórios, a sessão nova passa nos gates lendo pouco; a retomada falha lendo muito.
        obs = [ob(i, "nova", True, 200_000, i * DIA, repo="outro") for i in range(10)] + \
              [ob(100 + i, "retomar", False, 900_000, i * DIA, repo="outro") for i in range(10)]
        post = sessao.posterior(obs, "novo", "gates", 2, 11 * DIA)
        self.assertEqual(sessao.escolheria(post, "retomar"), "nova")
        # Na mesma classe e faixa, o repositório com dado próprio contrário diverge da frota.
        proprio = [ob(200 + i, "retomar", True, 100_000, i * DIA, repo="novo") for i in range(30)] + \
                  [ob(300 + i, "nova", False, 900_000, i * DIA, repo="novo") for i in range(30)]
        self.assertEqual(sessao.escolheria(sessao.posterior(obs + proprio, "novo", "gates", 2, 31 * DIA), "nova"), "retomar")

    def test_replay_so_ve_o_que_ja_tinha_terminado(self):
        # A rodada do job 2 foi criada antes de os gates do job 1 terminarem: não vê o job 1.
        a = ob(1, "nova", True, 100_000, 10 * DIA)
        b = {**ob(2, "retomar", False, 900_000, 11 * DIA), "decidido_em": 10 * DIA - 1}
        vistos = []
        real = sessao.posterior
        with mock.patch.object(sessao, "posterior", side_effect=lambda antes, *x: (vistos.append([o["job"] for o in antes]),
                                                                                  real(antes, *x))[1]):
            r = sessao.replay([a, b])
        self.assertEqual(vistos, [[], []])
        self.assertEqual((r["decisoes"], r["concordancia"]), (2, 1.0))
        self.assertEqual(r["por_acao"]["nova"]["rodadas"], 1)


class Sombra(unittest.TestCase):
    def test_grava_so_do_fix_2_em_diante_com_sessao_anterior(self):
        gravados = []
        with mock.patch.object(sessao, "_obs_cache", return_value=[]), \
                mock.patch.object(sessao.db, "q", side_effect=lambda sql, *a: gravados.append(a)):
            sessao.sombra({"id": 5, "repo": "r"}, "fix-1", {"resume": "s"})
            sessao.sombra({"id": 5, "repo": "r"}, "fix-2", {})
            sessao.sombra({"id": 5, "repo": "r"}, "gates-2", {"resume": "s"})
            sessao.sombra({"id": 5, "repo": "r"}, "fix-2", {"resume": "s", "classe_falha": "revisor"})
            sessao.sombra({"id": 5, "repo": "r"}, "fix-3", {"resume": None, "compactado": "limite"})
        self.assertEqual([(a[1], a[3], a[5]) for a in gravados], [("fix-2", "revisor", "retomar"), ("fix-3", "outra", "nova")])

    def test_nunca_segura_o_passo(self):
        with mock.patch.object(sessao, "_obs_cache", side_effect=RuntimeError("sem banco")), \
                mock.patch.object(sessao.db, "log") as log:
            sessao.sombra({"id": 5, "repo": "r"}, "fix-2", {"resume": "s"})
        log.assert_called_once()


@unittest.skipUnless(os.environ.get("VVBUILDER_TEST_DB"), "sem VVBUILDER_TEST_DB")
class Banco(unittest.TestCase):
    def test_observacoes_pela_rodada_e_os_gates_seguintes(self):
        from app import db, metrics, nucleo, observability
        db.init()
        db.script(metrics.SCHEMA)
        db.script(nucleo.SCHEMA)
        observability.init()
        sessao.init()
        j = db.one("INSERT INTO jobs (title, issue, repo, agent, status) VALUES ('t', 'i', 'dono/sessao', 'o', 'delivered') "
                   "RETURNING id")["id"]

        def task(key, step, payload, result=None):
            return db.one("""INSERT INTO tasks (job_id, key, step, payload, status, result, finished_at)
                             VALUES (%s, %s, %s, %s, 'done', %s, now()) RETURNING id""",
                          j, key, step, db.j(payload), db.j(result or {}))["id"]
        task("fix-1", "fix", {"resume": "s0"})
        t2 = task("fix-2", "fix", {"resume": "s1", "classe_falha": "gates"})
        task("gates-2", "gates", {}, {"ok": False})
        task("fix-3", "fix", {"resume": None, "compactado": "limite"})
        task("gates-3-amb", "gates", {}, {"ok": True})
        task("fix-4", "fix", {"resume": None})  # sem sessão anterior: não é decisão
        task("gates-4", "gates", {}, {"ok": True})
        for step, tokens, lidos in (("fix-2", 300_000, 1_000_000), ("fix-2-c2", 100_000, 0), ("fix-3", 100_000, 0)):
            db.q("""INSERT INTO agent_runs (job_id, task_id, step, agent, input_tokens, cache_read_tokens)
                    VALUES (%s, %s, %s, 'o', %s, %s)""", j, t2, step, tokens, lidos)
        obs = {o["key"]: o for o in sessao.observacoes(1) if o["job"] == j}
        self.assertEqual(set(obs), {"fix-2", "fix-3"})
        self.assertEqual((obs["fix-2"]["acao"], obs["fix-2"]["passou"], obs["fix-2"]["leitura"]), ("retomar", False, 500_000))  # o cache lido a um décimo
        self.assertEqual((obs["fix-3"]["acao"], obs["fix-3"]["passou"], obs["fix-3"]["classe"]), ("nova", True, "outra"))
        self.assertIn("sombra", sessao.estado(1))


if __name__ == "__main__":
    unittest.main()

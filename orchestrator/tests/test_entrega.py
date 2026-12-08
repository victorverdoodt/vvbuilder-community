"""A entrega na moeda única (entrega.py): a entrega vale tudo, e custo e tempo só desempatam."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from app import entrega as en


class Lexicografica(unittest.TestCase):
    def test_a_chave_poe_a_entrega_antes_do_custo(self):
        barata_sem = en.chave(False, False, 0.1)
        cara_com = en.chave(True, False, 9.0)
        errada = en.chave(True, True, 0.0)
        self.assertGreater(cara_com, barata_sem)
        self.assertGreater(barata_sem, errada)
        self.assertGreater(en.chave(True, False, 1.0), en.chave(True, False, 2.0))  # entre iguais, o custo desempata

    def test_o_escalar_segue_a_chave_ate_o_custo_de_um_job_plausivel(self):
        # 20 h e US$ 10: entregar ainda vale mais que desistir sem gastar nada
        self.assertGreater(en.valor(1.0, 10.0, 20.0), en.valor(0.0, 0, 0))
        self.assertGreater(en.valor(0.0, 10.0, 20.0), en.valor(1.0, 0, 0, errada=True))
        self.assertEqual(en.peso("a/dw3", "complexa"), en.peso(None, None))

    def test_normalizado_em_entregas(self):
        self.assertAlmostEqual(en.normalizado(1.0, 0, 0), 1.0)
        self.assertAlmostEqual(en.normalizado(0.0, 0, 0, True), -en.ERRADA_FATOR)
        self.assertAlmostEqual(en.normalizado(1.0, 2.5, 4.0), 1.0 - 2.0 / en.PESO)

    def test_api(self):
        r = en.api_entrega()
        self.assertEqual(r["peso"], en.PESO)
        self.assertGreater(r["lexicografico_ate"]["horas"], 24)


class PesoVivo(unittest.TestCase):
    def setUp(self):
        en._vivo.clear()
        self.patches = [mock.patch("app.db.one", return_value=None), mock.patch("app.db.q"), mock.patch("app.db.j", side_effect=lambda v: v)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        en._vivo.clear()

    def c(self, job, custo):
        return {"job": job, "repo": "d/r", "usd": custo, "horas": 0.0, "custo": custo}

    def test_o_peso_acompanha_o_p99_e_conta_os_fora_do_regime(self):
        cs = [self.c(i, 1.0) for i in range(98)] + [self.c(98, 6.0), self.c(99, 12.0)]
        r = en.regime(cs, peso_atual=en.PESO)
        self.assertEqual(r["p99"], 12.0)
        self.assertEqual(r["peso"], 36.0)
        self.assertEqual(r["fora_do_regime"], 1)
        self.assertEqual(r["exemplos"][0]["job"], 99)
        self.assertEqual(en.regime(cs[:10], peso_atual=en.PESO)["peso"], en.PESO)  # poucos jobs: o piso
        self.assertEqual(en.regime([self.c(i, 0.5) for i in range(30)], peso_atual=en.PESO)["peso"], en.PESO)  # barato: o piso

    def test_a_catraca_so_sobe(self):
        barato = [self.c(i, 0.5) for i in range(30)]
        self.assertEqual(en.regime(barato, peso_atual=36.0)["peso"], 36.0)

    def test_a_volta_acusa_uma_vez_grava_e_o_escalar_usa_o_peso_vivo(self):
        cs = [self.c(i, 1.0) for i in range(98)] + [self.c(98, 6.0), self.c(99, 12.0)]
        with mock.patch("app.db.log") as log:
            en.atualizar(cs)
            en.atualizar(cs)
        self.assertEqual(log.call_count, 1)
        self.assertIn("job #99", log.call_args.args[1])
        from app import db
        self.assertEqual(db.q.call_args.args[1], en.CHAVE)
        self.assertEqual(db.q.call_args.args[2]["peso"], 36.0)
        self.assertEqual(en.peso(), 36.0)
        self.assertAlmostEqual(en.valor(1.0, 0, 0), 36.0)
        self.assertGreater(en.valor(1.0, 25.0, 40.0), en.valor(0.0, 0, 0))  # entregar caro ainda vence desistir
        self.assertEqual(en.api_entrega()["vivo"]["peso"], 36.0)

    def test_a_replica_le_o_peso_do_banco(self):
        from app import db
        db.one.return_value = {"value": {"peso": 30.0, "fora": [7]}}
        self.assertEqual(en.peso(), 30.0)

    def test_erro_na_consulta_nao_derruba(self):
        with mock.patch.object(en, "custos", side_effect=RuntimeError("sem banco")), mock.patch("app.db.log"):
            self.assertEqual(en.atualizar(), {})
        self.assertEqual(en.peso(), en.PESO)


@unittest.skipUnless(os.environ.get("VVBUILDER_TEST_DB"), "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from tests.test_ficha import NoBanco as Base
        Base.setUp(self)

    def test_custos_le_o_gasto_e_as_horas_do_job(self):
        from app import db
        j = db.one("""INSERT INTO jobs (title, issue, repo, agent, status) VALUES ('t', 'i', 'd/r', 'opencode', 'gates_failed')
                      RETURNING id""")["id"]
        db.q("INSERT INTO agent_runs (job_id, step, agent, cost_usd) VALUES (%s, 'code', 'opencode', 2.5)", j)
        db.q("""INSERT INTO tasks (job_id, key, step, status, payload, claimed_at, finished_at)
                VALUES (%s, 'code', 'code', 'done', '{}', now() - interval '2 hours', now())""", j)
        c = next(x for x in en.custos() if x["job"] == j)
        self.assertEqual((c["job"], c["usd"]), (j, 2.5))
        self.assertAlmostEqual(c["horas"], 2.0, places=2)
        self.assertAlmostEqual(c["custo"], en.custo(2.5, c["horas"]))

    def test_o_peso_gravado_volta_depois_do_restart(self):
        cs = [{"job": i, "repo": "d/r", "usd": 0, "horas": 0, "custo": 1.0 if i < 99 else 20.0} for i in range(100)]
        en._vivo.clear()
        try:
            en.atualizar(cs)
            en._vivo.clear()  # outra réplica, ou o processo reiniciado
            self.assertEqual(en.peso(), 60.0)
        finally:
            en._vivo.clear()
            from app import db
            db.q("DELETE FROM settings WHERE key = %s", en.CHAVE)


if __name__ == "__main__":
    unittest.main()

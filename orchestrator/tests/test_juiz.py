"""O juiz único em sombra (juiz.py): o teste sequencial, o ε por hash do job e a gravação ao lado da guarda de hoje."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from app import juiz, nucleo


class Puro(unittest.TestCase):
    def test_efeito_grande_fecha_cedo_e_pequeno_espera(self):
        self.assertEqual(juiz.julgar([0.5] * 12, [1.0] * 12)[0], "voltar")
        self.assertEqual(juiz.julgar([1.0] * 10, [0.6] * 10)[0], "aplicar")
        self.assertIsNone(juiz.julgar([0.8] * 20, [0.8] * 20)[0])
        self.assertIsNone(juiz.julgar([1.0] * 15, [1.0] * 15)[0])
        self.assertEqual(juiz.julgar([1.0] * 60, [1.0] * 60)[0], "aplicar")

    def test_a_entrega_decide_antes_do_resultado(self):
        # O alvo entrega sempre, com consertos (0,5), contra o sem que entrega metade de primeira (1) e perde a outra
        # metade (0): a média do resultado empata, a entrega não. Mais entregas sobem, por mais consertos que custem.
        acao, motivo, ev = juiz.julgar([0.5] * 16, [1.0, 0.0] * 8)
        self.assertEqual(acao, "aplicar")
        self.assertIn("mais entregas", motivo)
        self.assertGreaterEqual(ev["p_entrega_melhor"], juiz.P_SOBE)
        # Ao contrário: o alvo mais barato quando entrega, mas que perde entregas, volta.
        acao, motivo, _ = juiz.julgar([1.0, 0.0] * 8, [0.5] * 16)
        self.assertEqual(acao, "voltar")
        self.assertIn("menos entregas", motivo)
        # A entrega empatada passa a vez ao resultado, que carrega o custo dos consertos.
        acao, motivo, _ = juiz.julgar([0.5] * 12, [1.0] * 12)
        self.assertEqual(acao, "voltar")
        self.assertIn("acerto", motivo)
        # No desempate, o resultado melhor não sobe um alvo cuja entrega é mais provavelmente pior.
        com, sem = [1.0] * 30 + [0.0] * 2, [0.6] * 32
        self.assertGreaterEqual(juiz.p_nao_pior(juiz._beta(com), juiz._beta(sem)), juiz.P_SOBE)
        acao, motivo, ev = juiz.julgar(com, sem)
        self.assertIsNone(acao)
        self.assertGreaterEqual(ev["p_entrega_pior"], juiz.ENTREGA_DUVIDA)
        self.assertIn("não sobe sozinho", motivo)
        # O ε contemporâneo vale também para a entrega: a época em que todos perdem entregas não acusa o alvo.
        self.assertNotEqual(juiz.julgar([1.0, 0.0] * 10, [1.0] * 20, agora=[1.0, 0.0] * 10)[0], "voltar")

    def test_sem_jobs_bastantes_nao_julga(self):
        acao, motivo, ev = juiz.julgar([0.0] * 5, [1.0] * 5)
        self.assertIsNone(acao)
        self.assertIsNone(ev["p_ok"])
        self.assertIn("menos de 8", motivo)

    def test_deterministico(self):
        self.assertEqual(juiz.julgar([0.7] * 14, [0.8] * 14), juiz.julgar([0.7] * 14, [0.8] * 14))

    def test_contemporaneo_troca_o_antes_pelo_prior(self):
        # Antes era tudo 1,0 (outra época); os da mesma época sem o alvo também caíram: o alvo não piorou nada.
        acao, _, ev = juiz.julgar([0.5] * 20, [1.0] * 20, agora=[0.5] * 20)
        self.assertTrue(ev["contemporaneo"])
        self.assertNotEqual(acao, "voltar")
        self.assertEqual(juiz.julgar([0.5] * 20, [1.0] * 20)[0], "voltar")  # contra o antes, voltaria
        self.assertFalse(juiz.julgar([0.5] * 20, [1.0] * 20, agora=[0.5] * 3)[2]["contemporaneo"])

    def test_normal_no_v_sem_teto(self):
        self.assertEqual(juiz.p_nao_pior_normal([1.0], [0.0, 1.0]), 0.5)  # menos de 2 de um lado
        self.assertGreater(juiz.p_nao_pior_normal([3.0, 3.2, 2.8, 3.1], [0.1, -0.2, 0.0, 0.1]), 0.999)
        self.assertLess(juiz.p_nao_pior_normal([-3.0, -3.2, -2.8, -3.1], [0.1, -0.2, 0.0, 0.1]), 0.001)
        self.assertGreater(juiz.p_nao_pior_normal([0.0, 1.0] * 5, [0.0, 1.0] * 5), 0.5)  # empate: o DELTA favorece
        self.assertEqual(juiz.p_nao_pior_normal([1.0, 1.0], [1.0, 1.0]), 1.0)

    def test_epsilon_por_hash_do_job(self):
        fora = [j for j in range(4000) if juiz.sem_alvo(j, "mecanismo:x", "guarda")]
        self.assertAlmostEqual(len(fora) / 4000, 0.10, delta=0.02)
        aplicado = sum(juiz.sem_alvo(j, "mecanismo:x", "aplicado") for j in range(4000))
        self.assertAlmostEqual(aplicado / 4000, 0.03, delta=0.01)
        self.assertFalse(any(juiz.sem_alvo(j, "mecanismo:x", "sombra") for j in range(200)))
        self.assertFalse(juiz.sem_alvo(None, "mecanismo:x", "guarda"))
        self.assertEqual(fora, [j for j in range(4000) if juiz.sem_alvo(j, "mecanismo:x", "guarda")])
        self.assertNotEqual(fora, [j for j in range(4000) if juiz.sem_alvo(j, "mecanismo:y", "guarda")])

    def test_sombreado_decide_como_hoje_e_grava(self):
        gravados = []
        with mock.patch.object(juiz, "registrar", side_effect=lambda *a: gravados.append(a)):
            g = juiz.sombreado(lambda com, sem: ("aplicar", "hoje"))
            self.assertEqual(g([1.0] * 9, [1.0] * 9, alvo="esteira:x@1"), ("aplicar", "hoje"))
            self.assertEqual(g([1.0], [1.0]), ("aplicar", "hoje"))
        self.assertEqual([a[0] for a in gravados], ["esteira:x@1"])

    def test_mecanismo_em_guarda_fica_fora_do_job_no_epsilon(self):
        from app import mecanismos
        fora = next(j for j in range(1000) if juiz.sem_alvo(j, "mecanismo:filtro_saida", "guarda"))
        dentro = next(j for j in range(1000) if not juiz.sem_alvo(j, "mecanismo:filtro_saida", "guarda"))
        with mock.patch.object(nucleo, "ligados_degraus", return_value={"filtro_saida": "guarda"}), \
                mock.patch.object(mecanismos.esteira, "regras", return_value={}):
            self.assertFalse(mecanismos.do_job({"id": fora, "repo": "r"})["filtro_saida"])
            self.assertTrue(mecanismos.do_job({"id": dentro, "repo": "r"})["filtro_saida"])
            self.assertTrue(mecanismos.do_job({"repo": "r"})["filtro_saida"])


@unittest.skipUnless(os.environ.get("VVBUILDER_TEST_DB"), "sem VVBUILDER_TEST_DB")
class Banco(unittest.TestCase):
    def test_registra_e_mostra_a_concordancia(self):
        from app import db
        url = os.environ["VVBUILDER_TEST_DB"]
        if db.DATABASE_URL != url or db.pool.closed:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            db.DATABASE_URL = url
            db.pool = ConnectionPool(url, min_size=1, max_size=5, open=False,
                                     kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
        if db.pool.closed:
            db.pool.open(wait=True)
        juiz.init()
        db.q("DELETE FROM juiz_sombra")
        juiz.registrar("mecanismo:a", "voltar", [0.5] * 12, [1.0] * 12)
        juiz.registrar("mecanismo:b", "aplicar", [1.0] * 30, [1.0] * 30)
        juiz.registrar("mecanismo:b", "aplicar", [1.0] * 30, [1.0] * 30)  # a mesma linha, atualizada
        juiz.registrar("mecanismo:c", "aplicar", [0.5] * 12, [1.0] * 12)  # a guarda aplicou, o juiz volta
        e = juiz.estado()
        por = {r["alvo"]: r for r in e["alvos"]}
        self.assertEqual({a: r["situacao"] for a, r in por.items()},
                         {"mecanismo:a": "igual", "mecanismo:b": "atraso", "mecanismo:c": "contradicao"})
        self.assertEqual((e["contradicoes"], e["atrasos"], e["pronto"]), (1, 1, False))
        # O atraso (o juiz ainda sem veredito) não conta como volta limpa; a volta em que os dois julgam igual conta.
        self.assertEqual((por["mecanismo:b"]["tiques"], por["mecanismo:b"]["tiques_sem_contradicao"]), (2, 0))
        self.assertEqual(por["mecanismo:a"]["tiques_sem_contradicao"], 1)
        self.assertEqual(por["mecanismo:c"]["tiques_sem_contradicao"], 0)

    def test_acertos_do_juiz_so_com_o_epsilon_e_o_code(self):
        from app import db, metrics
        db.init()
        db.script(metrics.SCHEMA)
        db.script(nucleo.SCHEMA)
        alvo = "mecanismo:teste_eps"
        fora = [j for j in range(1, 100000) if juiz.sem_alvo(j, alvo, "guarda")]
        desde = db.one("SELECT now() - interval '1 hour' AS t")["t"]
        criados = {"eps": 0, "regra": 0, "com": 0, "sem_code": 0}

        def job(entregue: bool, chave):
            r = db.one("""INSERT INTO jobs (title, issue, repo, agent, status, result) VALUES ('t', 'i', 'dono/eps', 'o', %s, %s)
                          RETURNING id""", "delivered" if entregue else "rejected",
                       db.j({"delivery": {}} if entregue else {}))
            if chave is not None:
                db.q("INSERT INTO tasks (job_id, key, step, payload) VALUES (%s, 'code', 'code', %s)", r["id"],
                     db.j({"mecanismos": {"teste_eps": chave}}))
            return r["id"]
        # Cria jobs até ter de cada tipo: no ε e desligado (agora), fora do ε e desligado (regra: não entra), ligado
        # fora do ε (com) e sem o passo code (não entra em nenhum lado do juiz).
        while min(criados.values()) < 3:
            prox = db.one("SELECT last_value + 1 AS n FROM jobs_id_seq")["n"]
            no_eps = prox in fora
            if no_eps and criados["eps"] < 3:
                job(True, False); criados["eps"] += 1
            elif not no_eps and criados["regra"] < 3:
                job(False, False); criados["regra"] += 1
            elif not no_eps and criados["com"] < 3:
                job(True, True); criados["com"] += 1
            else:
                job(False, None); criados["sem_code"] += 1
        lados = nucleo._acertos("teste_eps", desde, "guarda")
        self.assertEqual(lados["agora"], [1.0] * 3)      # só os do ε, todos entregues
        self.assertEqual(lados["com_juiz"], [1.0] * 3)   # os ligados fora do ε
        self.assertEqual(lados["com"], [1.0] * 3)        # a guarda de hoje: os ligados depois do degrau, como antes


if __name__ == "__main__":
    unittest.main()

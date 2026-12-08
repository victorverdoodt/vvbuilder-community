"""O registro do núcleo (registro.py): estatísticas suficientes com decaimento e o quantil dos estimadores.

    cd orchestrator && python3 -m unittest tests.test_registro
"""

import os
import random
import time
import unittest

from app import registro

DIA = 86400.0


class Puro(unittest.TestCase):
    def test_incremental_bate_com_a_conta_do_zero(self):
        rng = random.Random(1)
        t0 = 1_000_000.0
        eventos = [("k", rng.lognormvariate(3, 0.6), t0 + i * 3600 * rng.random() * 10) for i in range(300)]
        agora = max(e[2] for e in eventos) + 5 * DIA
        do_zero = registro.reconstruir(sorted(eventos, key=lambda x: x[2]), agora)["k"]
        rng.shuffle(eventos)  # fora de ordem: o decaimento para a frente não depende da ordem de chegada
        e = registro.vazia(eventos[0][2])
        for _, v, t in eventos:
            e = registro.somar(e, v, t)
        e = registro.decair(e, agora)
        for campo in ("peso", "soma", "soma2"):
            self.assertAlmostEqual(e[campo] / do_zero[campo], 1.0, places=9)
        # A conta direta: cada evento pesa 0,5^(idade / meia-vida).
        direto = sum(0.5 ** ((agora - t) / DIA / registro.MEIA_VIDA_DIAS) for _, _, t in eventos)
        self.assertAlmostEqual(e["peso"] / direto, 1.0, places=9)

    def test_decaimento_pela_meia_vida(self):
        e = registro.somar(registro.vazia(0), 10, 0)
        self.assertAlmostEqual(registro.decair(e, registro.MEIA_VIDA_DIAS * DIA)["peso"], 0.5)

    def test_quantil_do_histograma_perto_do_verdadeiro(self):
        rng = random.Random(2)
        vs = sorted(rng.lognormvariate(3, 0.5) for _ in range(2000))
        e = registro.vazia(0)
        for v in vs:
            e = registro.somar(e, v, 0)
        for q in (0.5, 0.9, 0.95):
            verdadeiro = vs[int(q * len(vs))]
            self.assertLess(abs(registro.quantil_de(e, q) - verdadeiro) / verdadeiro, 0.2, q)

    def test_valores_iguais_dao_o_quantil_exato(self):
        e = registro.vazia(0)
        for _ in range(9):
            e = registro.somar(e, 15000, 0)
        for q in (0.5, 0.75, 0.99):
            self.assertAlmostEqual(registro.quantil_de(e, q), 15000, places=6)

    def test_histograma_antigo_sem_a_soma_interpola(self):
        e = registro.vazia(0)
        e = registro.somar(e, 100, 0)
        e["hist"] = e["hist"][:registro.BINS]
        self.assertTrue(80 < registro.quantil_de(e, 0.5) < 140)

    def test_o_recente_pesa_mais(self):
        e = registro.vazia(0)
        for _ in range(50):
            e = registro.somar(e, 10, 0)
        for _ in range(50):
            e = registro.somar(e, 100, 120 * DIA)
        self.assertGreater(registro.quantil_de(e, 0.5), 50)

    def test_chaves_da_especifica_a_geral(self):
        self.assertEqual(registro.chaves("claude", "opus", "code"), ["claude|opus|code", "claude|code", "code"])


@unittest.skipUnless(os.environ.get("VVBUILDER_TEST_DB"), "sem VVBUILDER_TEST_DB")
class Banco(unittest.TestCase):
    def setUp(self):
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
        registro.init()
        db.q("DELETE FROM nucleo_estatisticas WHERE alvo = 'teste'")

    def test_quantil_cai_para_a_celula_de_cima_ate_ter_peso(self):
        agora = time.time()
        for i in range(20):
            registro.observar("teste", ["a|m|code", "code"], 30 + i, quando=agora)
        for _ in range(3):
            registro.observar("teste", ["b|m|code", "code"], 300, quando=agora)
        v, chave, peso = registro.quantil("teste", ["b|m|code", "code"], 0.5)
        self.assertEqual(chave, "code")
        self.assertGreaterEqual(peso, 23)
        v, chave, _ = registro.quantil("teste", ["a|m|code", "code"], 0.5)
        self.assertEqual(chave, "a|m|code")
        self.assertTrue(30 <= v <= 50, v)
        self.assertIsNone(registro.quantil("teste", ["nada"], 0.5))

    def test_pouco_peso_limita_o_quantil(self):
        agora = time.time()
        for k in range(9):  # 1, 2, 4... 256, cada um na sua faixa: peso 9, então p99 vira p88,9
            registro.observar("teste", ["q"], 2 ** k, quando=agora)
        v, _, peso = registro.quantil("teste", ["q"], 0.99)
        self.assertAlmostEqual(v, 128, places=6, msg=peso)  # o 8º valor, não o máximo da amostra (256)

    def test_init_troca_o_histograma_antigo(self):
        from app import db, observability
        db.init()
        observability.init()  # o init do registro refaz os turnos de agent_runs
        db.q("""INSERT INTO nucleo_estatisticas (alvo, chave, opcao, peso, soma, soma2, hist, atualizado)
                VALUES ('teste', 'velho', '', 1, 1, 1, %s, 0)""", db.j([0.0] * registro.BINS))
        registro.init()
        self.assertIsNone(db.one("SELECT 1 AS x FROM nucleo_estatisticas WHERE alvo = 'teste' AND chave = 'velho'"))
        registro.observar("teste", ["novo"], 50)
        self.assertEqual(db.one("SELECT jsonb_array_length(hist) AS n FROM nucleo_estatisticas WHERE alvo = 'teste' AND chave = 'novo'")["n"],
                         2 * registro.BINS)

    def test_somas_concorrentes_nao_se_perdem(self):
        import threading
        agora = time.time()
        ts = [threading.Thread(target=lambda: [registro.observar("teste", ["c"], 10, quando=agora) for _ in range(25)])
              for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        cel = next(c for c in registro.estado("teste") if c["chave"] == "c")
        self.assertAlmostEqual(cel["peso"], 100, delta=0.1)


if __name__ == "__main__":
    unittest.main()

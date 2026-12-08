"""O condutor (condutor.py): o perfil, a métrica e o efeito de cada regulador, a condutância com decaimento, a escolha
com exploração, e o ciclo (decide, espera, avalia) com o db e os gargalos trocados por dublês:

    cd orchestrator && python3 -m unittest discover tests
"""

import os
import unittest
from unittest import mock

from app import condutor as c

DIA = 86400


def medida(passo="gates", fila=7200.0, servico=600.0, retrabalho=0.4, qualidade=0.8, n=10, regs=("vagas", "autoajuste")):
    return {"gargalo": {"tipo": "fila", "passo": passo, "horas": 5, "porque": "x"}, "carga_maquinas": 0.4,
            "recomendacoes": [{"alvo": passo, "regulador": r, "texto": f"faça {r}"} for r in regs],
            "passos": [{"passo": passo, "passos": n, "fila_p90_s": fila, "servico_p50_s": servico, "ocupacao": 0.5, "retrabalho": retrabalho}],
            "repos": [{"repo": "dw3", "qualidade": qualidade, "custo_por_entrega": 2.0, "lead_p50_s": 3600}]}


class Puro(unittest.TestCase):
    def test_perfil_resume_a_medida(self):
        p = c.perfil(medida())
        self.assertEqual(p["passos"]["gates"]["fila_p90_s"], 7200.0)
        self.assertEqual(p["qualidade"], 0.8)
        self.assertEqual(p["gargalo"]["passo"], "gates")

    def test_metrica_de_cada_regulador(self):
        self.assertEqual(c.metrica("autoajuste", "fila"), "retrabalho")
        self.assertEqual(c.metrica("cpus", "fila"), "servico_p50_s")
        self.assertEqual(c.metrica("vagas", "fila"), "fila_p90_s")
        self.assertEqual(c.metrica("vagas", "servico"), "servico_p50_s")

    def test_efeito_e_a_melhora_menos_a_queda_da_qualidade(self):
        antes = c.perfil(medida(fila=7200.0))
        self.assertEqual(c.efeito(antes, c.perfil(medida(fila=3600.0)), "gates", "fila_p90_s"), 0.5)
        self.assertEqual(c.efeito(antes, c.perfil(medida(fila=3600.0, qualidade=0.7)), "gates", "fila_p90_s"), 0.3)
        self.assertEqual(c.efeito(antes, c.perfil(medida(fila=14400.0)), "gates", "fila_p90_s"), -1.0)
        self.assertIsNone(c.efeito(antes, c.perfil(medida(passo="code")), "gates", "fila_p90_s"))

    def test_condutancia_engrossa_quem_alivia_e_decai(self):
        agora = 100 * DIA
        ds = [{"repo": "dw3", "passo": "gates", "regulador": "vagas", "efeito": 0.5, "em": agora},
              {"repo": "dw3", "passo": "gates", "regulador": "autoajuste", "efeito": -0.5, "em": agora},
              {"repo": "dw3", "passo": "gates", "regulador": "cpus", "efeito": 0.5, "em": agora - 300 * DIA}]
        k = c.condutancia(ds, agora)
        self.assertGreater(k[("dw3", "gates", "vagas")]["media"], 0.5)
        self.assertLess(k[("dw3", "gates", "autoajuste")]["media"], 0.5)
        # 300 dias com meia-vida de 30: quase nada.
        self.assertAlmostEqual(k[("dw3", "gates", "cpus")]["media"], 0.5, places=2)

    def test_escolhe_o_mais_condutor_e_explora_no_piso(self):
        k = {("dw3", "gates", "autoajuste"): {"media": 0.7, "n": 3}, ("dw3", "gates", "vagas"): {"media": 0.4, "n": 5}}
        self.assertEqual(c.escolher("dw3", "gates", ["vagas", "autoajuste"], k, lambda: 0.9)[0], "autoajuste")
        self.assertEqual(c.escolher("dw3", "gates", ["vagas", "autoajuste"], k, lambda: 0.01)[0], "autoajuste")
        k[("dw3", "gates", "autoajuste")]["n"] = 9
        self.assertEqual(c.escolher("dw3", "gates", ["vagas", "autoajuste"], k, lambda: 0.01)[0], "vagas")
        # Sem dado, o primeiro recomendado.
        self.assertEqual(c.escolher("x", "gates", ["vagas", "autoajuste"], {}, lambda: 0.9), ("vagas", "primeira vez neste gargalo"))


class Ciclo(unittest.TestCase):
    def rodar(self, aberta=None, medidas=None, modo_="observar", env=None):
        db = mock.Mock()
        db.j.side_effect = lambda v: v
        db.q.return_value = []
        db.one.side_effect = lambda sql, *a: aberta if "FROM condutor_decisoes" in sql else None
        seq = iter(medidas or [medida()])
        with mock.patch.object(c, "db", db), mock.patch.object(c.gargalos, "medir", side_effect=lambda *a: next(seq)), \
                mock.patch.dict(os.environ, {"VVBUILDER_CONDUTOR": modo_, **(env or {})}):
            c.conduzir("dw3", sorte=lambda: 0.9)
        return [(sql, args) for sql, *args in (call.args for call in db.q.call_args_list)]

    def test_sem_decisao_aberta_decide_e_so_recomenda_no_observar(self):
        q = self.rodar()
        ins = next(args for sql, args in q if "INSERT INTO condutor_decisoes" in sql)
        self.assertEqual(tuple(ins[:5]), ("dw3", "gates", "fila", "vagas", "observar"))
        self.assertEqual(ins[-1], "recomendada")
        self.assertTrue(any("INSERT INTO condutor_perfis" in sql for sql, _ in q))

    def test_decisao_nova_espera_o_prazo(self):
        aberta = {"id": 4, "repo": "dw3", "passo": "gates", "tipo": "fila", "regulador": "vagas", "antes": c.perfil(medida()), "idade_s": 3600}
        q = self.rodar(aberta)
        self.assertFalse(any("UPDATE condutor_decisoes" in sql or "INSERT INTO condutor_decisoes" in sql for sql, _ in q))

    def test_passado_o_prazo_avalia_o_efeito(self):
        aberta = {"id": 4, "repo": "dw3", "passo": "gates", "tipo": "fila", "regulador": "vagas", "antes": c.perfil(medida()),
                  "idade_s": 30 * 3600}
        q = self.rodar(aberta, [medida(), medida(fila=3600.0)])
        upd = next(args for sql, args in q if "UPDATE condutor_decisoes" in sql)
        self.assertEqual((upd[0], upd[2], upd[3]), ("avaliada", 0.5, 4))

    def test_sem_passos_depois_espera_e_no_fim_fica_sem_dado(self):
        base = {"id": 4, "repo": "dw3", "passo": "gates", "tipo": "fila", "regulador": "vagas", "antes": c.perfil(medida())}
        q = self.rodar({**base, "idade_s": 30 * 3600}, [medida(), medida(n=1)])
        self.assertFalse(any("UPDATE condutor_decisoes" in sql for sql, _ in q))
        q = self.rodar({**base, "idade_s": 80 * 3600}, [medida(), medida(n=1)])
        upd = next(args for sql, args in q if "UPDATE condutor_decisoes" in sql)
        self.assertEqual((upd[0], upd[2]), ("sem_dado", None))

    def test_aplicar_chama_o_proponente_so_com_agente_e_teto(self):
        regs = ("autoajuste", "vagas")
        q = self.rodar(medidas=[medida(regs=regs)], modo_="aplicar")
        acao = next(args for sql, args in q if "INSERT INTO condutor_decisoes" in sql)[6]
        self.assertIn("nao_agiu", acao)
        with mock.patch("app.autoajuste_proponente.propor", return_value={"job": 77}) as propor, \
                mock.patch("app.autoajuste.modo", return_value="observar"):
            q = self.rodar(medidas=[medida(regs=regs)], modo_="aplicar",
                           env={"VVBUILDER_CONDUTOR_AGENTE": "codex:gpt-x", "VVBUILDER_CONDUTOR_TETO_USD": "5"})
        ins = next(args for sql, args in q if "INSERT INTO condutor_decisoes" in sql)
        self.assertEqual((ins[3], ins[6]["job"], ins[7]), ("autoajuste", 77, "agiu"))
        body = propor.call_args.args[0]
        self.assertEqual((body.agente.agent, body.agente.model, body.validar, body.teto_usd), ("codex", "gpt-x", True, 5.0))

    def test_desligado_nao_faz_nada(self):
        with mock.patch.dict(os.environ, {"VVBUILDER_CONDUTOR": ""}), mock.patch.object(c, "db") as db:
            c.tick()
            db.q.assert_not_called()


if __name__ == "__main__":
    unittest.main()

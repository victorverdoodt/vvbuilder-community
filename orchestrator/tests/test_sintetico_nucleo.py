"""O núcleo no sintético (sintetico_nucleo.py): a política que aprende com o aprendiz de produção, determinística pela
semente, partindo do que a esteira decide hoje."""

from __future__ import annotations

import unittest

from app import sintetico as sn
from app import sintetico_nucleo as nu


class Rotulos(unittest.TestCase):
    def test_recursos_vira_rotulo_e_volta(self):
        x = {"nucleos_hoje": 2, "nucleos_curva": 4}
        for esc, rot in (("j2", "hoje"), ("j4_ccache", "curva_ccache"), ("j2_ccache", "hoje_ccache")):
            self.assertEqual(nu.para_rotulo("recursos", esc, x), rot)
            self.assertEqual(nu.do_rotulo("recursos", rot, x), esc)
        self.assertEqual(nu.para_rotulo("modelo", "forte", {}), "forte")


class Escala(unittest.TestCase):
    def test_v_em_zero_um(self):
        self.assertEqual((nu.escala(nu.V_MIN), nu.escala(1.0), nu.escala(-50), nu.escala(3)), (0.0, 1.0, 0.0, 1.0))

    def test_recompensa_do_job_e_imediata_pesam_o_custo(self):
        res = {"valor": -2.0, "acertou": True, "errada": False}
        d = {"custo": {"usd": 2.5, "minutos": 0}, "nota": "certa"}
        self.assertAlmostEqual(nu.Nucleo("job")._recompensa(d, res, True), nu.escala(-2.0))
        im = nu.Nucleo("imediata")
        self.assertAlmostEqual(im._recompensa({**d, "gates_seguintes": True}, res, False), 0.7 + 0.3 * 0.5)
        self.assertAlmostEqual(im._recompensa({**d, "gates_seguintes": False}, res, False), 0.3 * 0.5)
        self.assertAlmostEqual(im._recompensa({**d, "gates_seguintes": True}, {**res, "errada": True}, True), 0.3 * 0.5)

    def test_toda_decisao_ganha_os_gates_seguintes(self):
        for t in sn.tarefas("dw3", 30, 0):
            r = sn.simular_tarefa(t, sn.HOJE, sn.sombra, 0)
            self.assertTrue(all(isinstance(d.get("gates_seguintes"), bool) for d in r["decisoes"]))


class Politica(unittest.TestCase):
    def test_o_teto_de_rodadas_para_sem_o_aprendiz(self):
        pol = nu.Nucleo()
        x = {"rodada": 5, "max_fixes": 5, "classe": "codigo", "repetida": False, "nota_nova": False, "mediu": False}
        self.assertEqual(pol("triagem", x, {}), "parar")
        self.assertEqual(pol.vistas, [None])

    def test_aprende_so_o_que_decidiu(self):
        pol = nu.Nucleo()
        lote = sn.tarefas("dw3", 5, 0)
        for t in lote:
            r = sn.simular_tarefa(t, sn.HOJE, pol, 0)
            pol.aprender(r)
            self.assertEqual(pol.vistas, [])
        total = sum(s + f for cel in pol.cont.values() for o in cel["*"].values() for s, f in [o])
        self.assertGreater(total, 0)


    def test_pontos_caros_ficam_na_regra(self):
        pol = nu.Nucleo("job", caros=nu.CAROS)
        x = {"rodada": 2, "max_fixes": 5, "rodadas_dividir": 2, "nota_proibe": False, "mecanismos": 2, "classe": "codigo",
             "repetida": False, "nota_nova": False, "mediu": False}
        self.assertEqual(pol("dividir", x, {}), sn.sombra("dividir", x, {}))
        self.assertEqual(pol.vistas, [None])

    def test_decisoes_desalinhadas_nao_aprendem_em_silencio(self):
        pol = nu.Nucleo()
        pol.vistas = [None]
        with self.assertRaises(ValueError):
            pol.aprender({"id": 1, "resultado": "acertou", "decisoes": []})

    def test_a_raiz_e_o_prior_da_regra(self):
        post = nu.Nucleo().posterior("revisao", {"quadros_vazios": False, "visual": False}, "aprovar")
        self.assertEqual(post["aprovar"], nu.PRIOR_PRIMEIRO)
        self.assertEqual(post["conferir"], nu.PRIOR_OUTROS)


    def test_mista_adianta_a_imediata_e_converge_para_o_v(self):
        pol = nu.Nucleo("mista", atraso=1)
        pol.vistas = [("modelo", "c", "forte")]
        d = {"ponto": "modelo", "nota": "certa", "gates_seguintes": True, "custo": {"usd": 0, "minutos": 0}}
        res = {"id": 1, "resultado": "acertou", "valor": -4.0, "acertou": True, "errada": False, "decisoes": [d]}
        pol.aprender(res)
        self.assertAlmostEqual(pol.cont["modelo"]["c"]["forte"][0], 1.0)  # o adiantamento: passou e não custou
        pol.vistas = []
        pol.aprender({**res, "decisoes": []})  # uma tarefa depois, o V do job substitui
        s, f = pol.cont["modelo"]["c"]["forte"]
        self.assertAlmostEqual(s, nu.escala(-4.0))
        self.assertAlmostEqual(s + f, 1.0)


class Rodada(unittest.TestCase):
    def test_deterministico_e_aprende_no_dw3(self):
        a = nu.rodar("dw3", 60, 1)
        b = nu.rodar("dw3", 60, 1)
        self.assertEqual(a["politicas"]["nucleo"]["valor"], b["politicas"]["nucleo"]["valor"])
        p = a["politicas"]
        self.assertGreater(p["nucleo"]["valor"], p["regra"]["valor"])
        self.assertEqual(p["oraculo"]["ate_o_teto"], [0.0, 0.0, 0.0])
        self.assertEqual(len(p["nucleo_job"]["curva"]), nu.TERCOS)


if __name__ == "__main__":
    unittest.main()

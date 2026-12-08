"""A escada no sintético do núcleo (sintetico_escada.py): começa na guarda, o juiz sobe ao aplicado ou desce de volta."""

from __future__ import annotations

import unittest
from unittest import mock

from app import aprendiz
from app import sintetico as sn
from app import sintetico_escada as es
from app import sintetico_nucleo as nu


def _escada():
    return es.Escada(nu.Nucleo("atrasada", caros=nu.CAROS, atraso=nu.ATRASO_JOB))


class Escada(unittest.TestCase):
    def test_na_guarda_a_regra_decide_quase_todas(self):
        e = _escada()
        lote = sn.tarefas("dw3", 200, 0)
        modos = []
        with mock.patch.object(es.juiz, "julgar", return_value=(None, "", {})):  # sem veredito: fica na guarda
            for t in lote:
                modos.append(e.modo)
                e.aprender(sn.simular_tarefa(t, sn.HOJE, e, 0))
        frac = modos.count("aprendiz") / len(modos)
        self.assertLess(abs(frac - aprendiz.EXPLORA), 0.06)
        self.assertEqual(e.degrau, "guarda")

    def test_o_juiz_sobe_e_desce(self):
        e = _escada()
        lote = sn.tarefas("dw3", es.TIQUE * 2, 0)
        vereditos = iter([("aplicar", "sobe", {}), ("voltar", "desce", {})])
        with mock.patch.object(es.juiz, "julgar", side_effect=lambda *a: next(vereditos)):
            for i, t in enumerate(lote):
                e.aprender(sn.simular_tarefa(t, sn.HOJE, e, 0))
                if i == es.TIQUE - 1:
                    self.assertEqual(e.degrau, "aplicado")
        self.assertEqual(e.degrau, "guarda")
        self.assertEqual([(p["de"], p["para"]) for p in e.relatorio()["passos"]], [("guarda", "aplicado"), ("aplicado", "guarda")])

    def test_mesma_semente_mesmo_caminho(self):
        def caminho():
            e = _escada()
            for t in sn.tarefas("dw3", 60, 1):
                e.aprender(sn.simular_tarefa(t, sn.HOJE, e, 1))
            return e.relatorio()
        self.assertEqual(caminho(), caminho())


class EscadaEps(unittest.TestCase):
    def _rodar(self, julgador, n, vereditos=None):
        e = es.Escada(nu.Nucleo("atrasada", caros=nu.CAROS, atraso=nu.ATRASO_JOB), degraus=es.DEGRAUS_EPS,
                      julgador=julgador if vereditos is None else (lambda _e: next(vereditos)))
        modos = []
        for t in sn.tarefas("dw3", n, 0):
            modos.append(e.modo)
            e.aprender(sn.simular_tarefa(t, sn.HOJE, e, 0))
        return e, modos

    def test_sobe_um_degrau_por_vez_e_nao_passa_do_topo(self):
        e, _ = self._rodar(None, es.TIQUE * 5, iter([(1, "")] * 5))
        self.assertEqual([p["para"] for p in e.passos], ["25%", "50%", "aplicado"])
        self.assertEqual(e.degrau, "aplicado")

    def test_desce_e_nao_passa_do_chao(self):
        e, _ = self._rodar(None, es.TIQUE * 4, iter([(1, ""), (-1, ""), (-1, ""), (-1, "")]))
        self.assertEqual([(p["de"], p["para"]) for p in e.passos], [("guarda", "25%"), ("25%", "guarda")])

    def test_a_fracao_do_degrau(self):
        _, modos = self._rodar(None, 400, iter([(1, "")] + [(0, "")] * 20))
        depois = modos[es.TIQUE:]
        self.assertLess(abs(depois.count("aprendiz") / len(depois) - 0.25), 0.06)

    def test_v_melhor_com_observavel_pior_nao_sobe(self):
        e = mock.Mock(com=[0.0] * 10, sem=[1.0] * 10, v_com=[2.0] * 5 + [2.2] * 5, v_sem=[0.0] * 5 + [0.2] * 5)
        self.assertEqual(es.julgar_eps_v(e)[0], -1)
        e.com, e.sem = [1.0] * 5 + [0.5] * 5, [1.0] * 5 + [0.5] * 5
        self.assertEqual(es.julgar_eps_v(e)[0], 1)
        e.v_com, e.v_sem = e.v_sem, e.v_com
        self.assertEqual(es.julgar_eps_v(e)[0], -1)

    def test_poucas_tarefas_ficam(self):
        e = mock.Mock(com=[1.0] * 3, sem=[0.0] * 20, v_com=[1.0] * 3, v_sem=[0.0] * 20)
        self.assertEqual(es.julgar_eps_obs(e)[0], 0)
        self.assertEqual(es.julgar_eps_v(e)[0], 0)


if __name__ == "__main__":
    unittest.main()

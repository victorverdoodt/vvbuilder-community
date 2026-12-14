"""As chaves dos mecanismos (mecanismos.do_job) e o uso por ferramenta de um repositório (mecanismos.uso_ferramentas).
Sem banco (o db é trocado por dublês):

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from app import mecanismos


class Chaves(unittest.TestCase):
    def do_job(self, regras, ticket=None):
        with mock.patch.object(mecanismos.esteira, "regras", return_value=regras):
            return mecanismos.do_job({"id": 1, "repo": "r"}, ticket)

    def test_tudo_ligado_sem_regra_menos_a_investigacao_e_o_codigo(self):
        self.assertEqual(self.do_job({}), {**dict.fromkeys(mecanismos.NOMES, True), "investigacao": False, "codigo": False, "verificar": False, "contexto": False, "navegador": False, "cobertura": False, "filtro_saida": False, "ferramentas_evidencia": False, "indice": False, "mcp_enxuto": False, "web": False, "midia": False, "audio": False, "passagem_literal": False, "canal": False, "gate_stop": False, "guarda_gancho": False})

    def test_codigo_liga_pela_regra_ou_pela_rodada(self):
        self.assertTrue(self.do_job({"mecanismos": {"codigo": True}})["codigo"])
        self.assertTrue(self.do_job({}, {"kind": "benchmark", "mecanismos": {"codigo": True, "mapa": False}})["codigo"])

    def test_investigacao_so_de_proposito(self):
        self.assertTrue(self.do_job({}, {"investigacao": True})["investigacao"])
        self.assertTrue(self.do_job({"mecanismos": {"investigacao": True}})["investigacao"])
        self.assertTrue(self.do_job({}, {"kind": "benchmark", "mecanismos": {"investigacao": True}})["investigacao"])
        # Só a rodada do benchmark escolhe os mecanismos pelo ticket; um ticket de fora não liga nada.
        self.assertFalse(self.do_job({}, {"kind": "github", "mecanismos": {"investigacao": True}})["investigacao"])

    def test_regra_desliga_e_o_benchmark_vence_a_regra(self):
        self.assertFalse(self.do_job({"mecanismos": {"mapa": False}})["mapa"])
        braco = self.do_job({"mecanismos": {"mapa": False}}, {"kind": "benchmark", "mecanismos": {"mapa": True, "ferramentas": False}})
        self.assertEqual((braco["mapa"], braco["ferramentas"]), (True, False))
        # Fora do benchmark, o ticket não muda nada.
        self.assertTrue(self.do_job({}, {"kind": "github", "mecanismos": {"mapa": False}})["mapa"])


    def test_etapas_conversam_liga_o_canal_e_a_regra_vence(self):
        # O modo local sobe com VVBUILDER_ESTEIRA_NOVA=especificar,etapas_conversam: o chat do balão é o canal do job.
        with mock.patch.dict("os.environ", {"VVBUILDER_ESTEIRA_NOVA": "especificar,etapas_conversam"}):
            self.assertTrue(self.do_job({})["canal"])
            self.assertFalse(self.do_job({"mecanismos": {"canal": False}})["canal"])
        with mock.patch.dict("os.environ", {"VVBUILDER_ESTEIRA_NOVA": "especificar"}):
            self.assertFalse(self.do_job({})["canal"])

class Uso(unittest.TestCase):
    def test_soma_por_passo_e_lista_as_carregadas_sem_uso(self):
        rows = [
            {"step": "code", "tools": {"loaded": ["Bash", "Read", "Edit", "WebFetch"], "used": {"Bash": 3, "Edit": 2}}},
            {"step": "fix-1", "tools": {"loaded": ["Bash", "Read", "Edit"], "used": {"Read": 1}}},
            {"step": "fix-2", "tools": {"loaded": ["Bash", "Read", "Edit"], "used": {"Bash": 4}}},
        ]
        with mock.patch.object(mecanismos.db, "q", return_value=rows):
            uso = mecanismos.uso_ferramentas("r")
        self.assertEqual(uso["code"], {"execucoes": 1, "chamadas": {"Bash": 3, "Edit": 2}, "sem_uso": ["Read", "WebFetch"]})
        # As rodadas do Fixer contam juntas.
        self.assertEqual(uso["fix"], {"execucoes": 2, "chamadas": {"Bash": 4, "Read": 1}, "sem_uso": ["Edit"]})


if __name__ == "__main__":
    unittest.main()


class Envelope(unittest.TestCase):
    def test_maior_valor_dos_jobs_entregues_e_minimo_de_execucoes(self):
        g = [{"g": {"repeticoes": i, "erros": 1, "edicoes_arquivo": 2 * i}} for i in range(1, 6)]
        calls = []
        with mock.patch.object(mecanismos.db, "q", side_effect=lambda sql, *a: calls.append(a) or g):
            self.assertEqual(mecanismos.envelope("loja", "fix"), {"repeticoes": 5, "erros": 1, "edicoes_arquivo": 10, "execucoes": 5})
        self.assertEqual(calls[0][:2], ("loja", "fix%"))
        with mock.patch.object(mecanismos.db, "q", return_value=g[:4]):
            self.assertEqual(mecanismos.envelope("loja", "code"), {})

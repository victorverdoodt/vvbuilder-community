"""A regra de worker do repositório (desenvolver.workers): só os workers da lista pegam passo do repositório. O caso é o
DW3: a ROM, a BIOS e os saves ficam só no PC do Victor (25/11). Validada, gravada em regras.workers, exportada de volta,
e o claim (api_worker.claim, recursos.sql_worker_do_repo) a respeita. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_esteira_workers
"""

import unittest
from unittest import mock

import yaml

from app import db, esteira, recursos
from app import esteira_arquivo as ea
from app import esteira_validacao as ev

REPO = {"repo": "d/dw3", "vvpost": {"projeto": "v", "workspace": "vvpost", "ambiente": "vvbuilder"},
        "etapas": [{"desenvolver": {"mecanismos": {"canal": True}, "workers": ["pc-casa-2"]}}]}
PAINEL = {"max_fixes": 3, "require_approval": True, "auto_approve_score": 101, "default_agent": "claude"}


class RegraDeWorker(unittest.TestCase):
    def test_vai_para_as_regras_do_repositorio(self):
        spec = ev.validar_repo(REPO, 0)
        self.assertEqual(ea.campos(spec)["esteira"]["regras"], {"mecanismos": {"canal": True}, "workers": ["pc-casa-2"]})

    def test_exportar_e_aplicar_de_novo_nao_perde_nada(self):
        with mock.patch.object(db, "settings", return_value=PAINEL):
            doc = ev.validar({"versao": 1, "repositorios": [REPO]})
            texto = ea.para_yaml(doc)
            de_novo = ev.validar(yaml.safe_load(texto))
        self.assertIn("workers:", texto)
        self.assertEqual(de_novo["repositorios"][0]["etapas"], doc["repositorios"][0]["etapas"])

    def test_lista_invalida(self):
        for w in ([], "pc-casa-2", [""], ["a b"], [1], ["x"] * 21):
            with self.subTest(w=w), self.assertRaises(esteira.Invalido):
                ev.validar_repo({**REPO, "etapas": [{"desenvolver": {"workers": w}}]}, 0)

    def test_sql_sem_regra_qualquer_um_com_regra_so_a_lista(self):
        sql = recursos.sql_worker_do_repo("r")
        self.assertIn("jsonb_typeof(r.esteira->'regras'->'workers') IS DISTINCT FROM 'array'", sql)
        self.assertIn("r.esteira->'regras'->'workers' ? %s", sql)


if __name__ == "__main__":
    unittest.main()

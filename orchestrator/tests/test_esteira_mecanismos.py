"""O mecanismo do repositório no arquivo da esteira (desenvolver.mecanismos): validado, gravado em regras.mecanismos e
exportado de volta, com o cache_gates e o sem_produto, que a exportação perdia. Sem banco.

    cd orchestrator && python3 -m unittest tests.test_esteira_mecanismos
"""

import unittest
from unittest import mock

import yaml

from app import db, esteira
from app import esteira_arquivo as ea
from app import esteira_validacao as ev

REPO = {"repo": "d/video", "vvpost": {"projeto": "v", "workspace": "vvpost", "ambiente": "vvbuilder"},
        "etapas": [{"desenvolver": {"sem_produto": "prototipar", "cache_gates": True, "mecanismos": {"midia": True}}}]}
PAINEL = {"max_fixes": 3, "require_approval": True, "auto_approve_score": 101, "default_agent": "claude"}


class Mecanismos(unittest.TestCase):
    def test_vai_para_as_regras_do_repositorio(self):
        spec = ev.validar_repo(REPO, 0)
        self.assertEqual(ea.campos(spec)["esteira"]["regras"],
                         {"gate_cache": True, "sem_produto": "prototipar", "mecanismos": {"midia": True}})

    def test_exportar_e_aplicar_de_novo_nao_perde_nada(self):
        with mock.patch.object(db, "settings", return_value=PAINEL):
            doc = ev.validar({"versao": 1, "repositorios": [REPO]})
            de_novo = ev.validar(yaml.safe_load(ea.para_yaml(doc)))
        self.assertEqual(de_novo["repositorios"][0]["etapas"], doc["repositorios"][0]["etapas"])

    def test_nome_desconhecido_ou_valor_que_nao_e_bool(self):
        for m in ({"xx": True}, {"midia": "sim"}, {}, ["midia"]):
            with self.subTest(m=m), self.assertRaises(esteira.Invalido):
                ev.validar_repo({**REPO, "etapas": [{"desenvolver": {"mecanismos": m}}]}, 0)


if __name__ == "__main__":
    unittest.main()

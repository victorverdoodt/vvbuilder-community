"""A etapa tag da esteira com o envio à Play: as chaves play_* do mobile_release vêm do arquivo e voltam para ele, para
o up.sh do operador (OPERADOR_ESTEIRA=aplicar) não apagá-las a cada atualização."""

import unittest
from unittest import mock

import yaml

from app import db, esteira
from app import esteira_arquivo as ea
from app import esteira_validacao as ev
from extensao import so_vvcloud

COFRE = "https://cofre.exemplo.com"
APP = {"repo": "acme/acme-app", "branch": "develop",
       "vvpost": {"projeto": "acme-app", "workspace": "vvpost", "ambiente": "vvbuilder"},
       "etapas": ["desenvolver", {"promover": "main"}, {"aprovar": {"vvcloud": "acme"}},
                  {"tag": {"play": {"cliente": "parceira", "cofre": COFRE}}}]}
PAINEL = {"max_fixes": 3, "require_approval": True, "auto_approve_score": 101, "default_agent": "claude"}


class TagComPlay(unittest.TestCase):
    @so_vvcloud
    def test_o_arquivo_liga_o_envio_a_play_no_mobile_release(self):
        mr = ea.campos(ev.validar_repo(APP, 0))["mobile_release"]
        self.assertEqual(mr, {"branch": "main", "vvcloud_app": "acme", "play_cliente": "parceira", "play_cofre": COFRE})

    def test_tag_sem_opcoes_segue_sem_play(self):
        sem = {**APP, "etapas": APP["etapas"][:3] + ["tag"]}
        self.assertEqual(ea.campos(ev.validar_repo(sem, 0))["mobile_release"], {"branch": "main", "vvcloud_app": "acme"})

    def test_cofre_sem_https_e_chave_desconhecida_sao_recusados(self):
        for play in ({"cliente": "parceira", "cofre": "http://cofre"}, {"cliente": "parceira"},
                     {"cliente": "parceira", "cofre": COFRE, "trilha": "production"}):
            with self.assertRaises(esteira.Invalido):
                ev.validar_repo({**APP, "etapas": APP["etapas"][:3] + [{"tag": {"play": play}}]}, 0)

    @so_vvcloud
    def test_explica_e_exportar_e_aplicar_de_novo_nao_perde_o_play(self):
        with mock.patch.object(db, "settings", return_value=PAINEL):
            texto = esteira.explicar(ev.validar_repo(APP, 0))["etapas"][-1]["texto"]
            doc = ev.validar({"versao": 1, "repositorios": [APP]})
            de_novo = ev.validar(yaml.safe_load(ea.para_yaml(doc)))
        self.assertIn("teste interno da Play", texto)
        self.assertEqual(de_novo["repositorios"][0]["etapas"], doc["repositorios"][0]["etapas"])

    def test_do_banco_volta_com_o_play(self):
        row = {"id": 1, "name": "acme/acme-app", "full_name": "acme/acme-app", "default_branch": "develop", "esteira": {}, "vvcloud_app": None, "vvcloud_service": None,
               "deploy_branches": None, "vvpost_project": "acme-app", "vvpost_workspace": "vvpost", "vvpost_environment": "vvbuilder",
               "mobile_release": {"branch": "main", "vvcloud_app": "acme", "play_cliente": "parceira", "play_cofre": COFRE}}
        with mock.patch.object(esteira, "_fonte", return_value=None), mock.patch.object(esteira, "regras", return_value={}), \
                mock.patch.object(db, "settings", return_value=PAINEL):
            spec, _ = ea.de_banco(row)
        self.assertIn(("tag", {"play": {"cliente": "parceira", "cofre": COFRE}}), spec["etapas"])

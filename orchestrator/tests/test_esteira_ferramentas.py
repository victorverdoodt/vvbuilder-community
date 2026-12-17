"""As regras de ferramentas por etapa no esteira.yaml (desenvolver.ferramentas): validadas, gravadas em
regras.ferramentas do repositório, exportadas de volta com o comentário, e a regra efetiva de cada passo vai ao worker
no extra do passo (grafo_despacho.ferramentas_do_passo). Sem banco:

    cd orchestrator && python3 -m unittest tests.test_esteira_ferramentas
"""

import unittest
from unittest import mock

import yaml

from app import db, esteira, graph  # noqa: F401 - o graph antes do grafo_despacho (os dois se importam)
from app import grafo_despacho
from app import esteira_arquivo as ea
from app import esteira_validacao as ev

FERRAMENTAS = {
    "todos": {"bloquear": ["install_plugins", "app_settings"]},
    "plan": {"permitir": ["leitura", "vvbuilder_estado_*"]},
    "spec": {"permitir": ["contrato", "docs"]},
    "code": {"permitir": ["*"], "bloquear": ["plugin:vvpost-prototipos/*"]},
    "critique": {"permitir": ["leitura", "execute_flow", "execute_dry_run"]},
}
REPO = {"repo": "acme/api", "vvpost": {"projeto": "api", "workspace": "vvpost", "ambiente": "vvbuilder"},
        "etapas": [{"desenvolver": {"agente": "acp-relay", "ferramentas": FERRAMENTAS}}]}
PAINEL = {"max_fixes": 2, "require_approval": True, "auto_approve_score": 101, "default_agent": "simulado"}


class NoArquivo(unittest.TestCase):
    def test_vai_para_as_regras_do_repositorio(self):
        spec = ev.validar_repo(REPO, 0)
        self.assertEqual(ea.campos(spec)["esteira"]["regras"], {"default_agent": "acp-relay", "ferramentas": FERRAMENTAS})

    def test_exportar_e_aplicar_de_novo_nao_perde_nada(self):
        with mock.patch.object(db, "settings", return_value=PAINEL):
            doc = ev.validar({"versao": 1, "repositorios": [REPO]})
            texto = ea.para_yaml(doc)
            de_novo = ev.validar(yaml.safe_load(texto))
        self.assertIn("ferramentas:  # por etapa", texto)
        self.assertIn('plan: {permitir: [leitura, "vvbuilder_estado_*"]}', texto)
        self.assertEqual(de_novo["repositorios"][0]["etapas"], doc["repositorios"][0]["etapas"])

    def test_do_banco_volta_ao_arquivo(self):
        row = {"id": 1, "name": "api", "full_name": "acme/api", "default_branch": "main", "vvpost_project": "api",
               "vvpost_workspace": "vvpost", "vvpost_environment": "vvbuilder", "vvcloud_app": None,
               "esteira": {"regras": {"ferramentas": FERRAMENTAS}}}
        with mock.patch.object(esteira, "_fonte", return_value=None), \
             mock.patch.object(esteira, "regras", return_value={**db.DEFAULT_SETTINGS, "ferramentas": FERRAMENTAS}):
            spec, _ = ea.de_banco(row)
        self.assertEqual(dict(spec["etapas"])["desenvolver"]["ferramentas"], FERRAMENTAS)

    def test_chave_desconhecida_e_padrao_invalido(self):
        for f, trecho in (({"deploy": {"permitir": ["*"]}}, "todos, plan, spec, code, fix, critique, analyze, conversa"),
                          ({"plan": {"permitir": ["Get Source"]}}, "não é um padrão"),
                          ({"plan": {"negar": ["x"]}}, "permitir"),
                          ([], "chave")):
            with self.subTest(f=f), self.assertRaises(esteira.Invalido) as e:
                ev.validar_repo({**REPO, "etapas": [{"desenvolver": {"ferramentas": f}}]}, 0)
            self.assertIn(trecho, str(e.exception))
            self.assertIn("desenvolver.ferramentas", str(e.exception))


class NoPasso(unittest.TestCase):
    def regra(self, key, step, ferramentas=FERRAMENTAS):
        with mock.patch.object(esteira, "regras", return_value={"ferramentas": ferramentas}):
            return grafo_despacho.ferramentas_do_passo({"id": 7, "repo": "api"}, key, step)

    def test_a_regra_efetiva_de_cada_passo(self):
        self.assertEqual(self.regra("plan", "plan"), {"permitir": ["leitura", "vvbuilder_estado_*"], "bloquear": ["install_plugins", "app_settings"]})
        self.assertEqual(self.regra("spec", "code")["permitir"], ["contrato", "docs"])
        self.assertEqual(self.regra("code", "code")["permitir"], ["*"])
        self.assertEqual(self.regra("fix-2", "fix"), {"permitir": None, "bloquear": ["install_plugins", "app_settings"]})
        self.assertEqual(self.regra("critique-1", "critique")["permitir"], ["leitura", "execute_flow", "execute_dry_run"])

    def test_sem_regra_nao_vai(self):
        self.assertIsNone(self.regra("code", "code", None))
        with mock.patch.object(esteira, "regras", side_effect=RuntimeError("sem banco")), mock.patch.object(db, "log"):
            self.assertIsNone(grafo_despacho.ferramentas_do_passo({"id": 7, "repo": "api"}, "code", "code"))


if __name__ == "__main__":
    unittest.main()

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
    "plan": {"permitir": ["leitura", "vvbuilder_pipeline_*"]},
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
        self.assertIn('plan: {permitir: [leitura, "vvbuilder_pipeline_*"]}', texto)
        self.assertEqual(de_novo["repositorios"][0]["etapas"], doc["repositorios"][0]["etapas"])

    def test_do_banco_volta_ao_arquivo(self):
        row = {"id": 1, "name": "api", "full_name": "acme/api", "default_branch": "main", "vvpost_project": "api",
               "vvpost_workspace": "vvpost", "vvpost_environment": "vvbuilder", "vvcloud_app": None,
               "esteira": {"regras": {"ferramentas": FERRAMENTAS}}}
        with mock.patch.object(esteira, "_fonte", return_value=None), \
             mock.patch.object(esteira, "regras", return_value={**db.DEFAULT_SETTINGS, "ferramentas": FERRAMENTAS}):
            spec, _ = ea.de_banco(row)
        self.assertEqual(dict(spec["etapas"])["desenvolver"]["ferramentas"], FERRAMENTAS)

    def test_o_modo_padrao_do_repositorio_vai_e_volta(self):
        repo = {**REPO, "etapas": [{"desenvolver": {"modo": "documentacao"}}]}
        spec = ev.validar_repo(repo, 0)
        self.assertEqual(ea.campos(spec)["esteira"]["regras"]["modo"], "documentacao")
        with mock.patch.object(db, "settings", return_value=PAINEL):
            doc = ev.validar({"versao": 1, "repositorios": [repo]})
            texto = ea.para_yaml(doc)
            de_novo = ev.validar(yaml.safe_load(texto))
        self.assertIn("modo: documentacao  # o padrão dos pedidos", texto)
        self.assertEqual(de_novo["repositorios"][0]["etapas"], doc["repositorios"][0]["etapas"])
        row = {"id": 1, "name": "api", "full_name": "acme/api", "default_branch": "main", "vvpost_project": "api",
               "vvpost_workspace": "vvpost", "vvpost_environment": "vvbuilder", "vvcloud_app": None,
               "esteira": {"regras": {"modo": "documentacao"}}}
        with mock.patch.object(esteira, "_fonte", return_value=None), \
             mock.patch.object(esteira, "regras", return_value={**db.DEFAULT_SETTINGS, "modo": "documentacao"}):
            spec, _ = ea.de_banco(row)
        self.assertEqual(dict(spec["etapas"])["desenvolver"]["modo"], "documentacao")
        with self.assertRaises(esteira.Invalido) as e:
            ev.validar_repo({**REPO, "etapas": [{"desenvolver": {"modo": "docs"}}]}, 0)
        self.assertIn("codigo", str(e.exception))

    def test_chave_desconhecida_e_padrao_invalido(self):
        for f, trecho in (({"deploy": {"permitir": ["*"]}}, "todos, plan, spec, code, fix, critique, analyze, conversa"),
                          ({"plan": {"permitir": ["Get Source"]}}, "não é um padrão"),
                          ({"plan": {"negar": ["x"]}}, "permitir"),
                          ([], "chave")):
            with self.subTest(f=f), self.assertRaises(esteira.Invalido) as e:
                ev.validar_repo({**REPO, "etapas": [{"desenvolver": {"ferramentas": f}}]}, 0)
            self.assertIn(trecho, str(e.exception))
            self.assertIn("desenvolver.ferramentas", str(e.exception))


PASTA = {"repo": "dashzappts", "etapas": [{"desenvolver": {"ferramentas": {
    "code": {"permitir": ["relay:*", "plugin:vvpost-ferramenta-blender/*"], "bloquear": ["relay:rodar"]}}}}]}


class DaPastaDoVvpost(unittest.TestCase):
    """O repositório da pasta do VVPost (sem GitHub) entra no arquivo só pelo nome e só com a etapa desenvolver, e o
    trecho colado sozinho diz onde entra (Victor, 18/12: "- desenvolver:" sozinho dava "precisa ser um objeto")."""

    def test_so_pelo_nome_e_so_com_desenvolver(self):
        spec = ev.validar_repo(PASTA, 0)
        self.assertTrue(spec["pasta_vvpost"])
        self.assertEqual(ea.campos(spec)["esteira"]["regras"]["ferramentas"], PASTA["etapas"][0]["desenvolver"]["ferramentas"])
        for errado, trecho in (({**PASTA, "branch": "main"}, "branch vale para os repositórios do GitHub"),
                               ({**PASTA, "gatilho": {"issues": "vvbuilder"}}, "gatilho"),
                               ({**PASTA, "etapas": ["desenvolver", {"promover": "main"}]}, "só a etapa desenvolver"),
                               ({**PASTA, "etapas": [{"promover": "main"}]}, "só a etapa desenvolver"),
                               ({**PASTA, "repo": "dash zappts"}, "pasta do VVPost")):
            with self.subTest(errado=errado), self.assertRaises(esteira.Invalido) as e:
                ev.validar_repo(errado, 0)
            self.assertIn(trecho, str(e.exception))

    def test_exportar_e_aplicar_de_novo_nao_perde_nada(self):
        row = {"id": 9, "name": "dashzappts", "kind": "vvpost", "full_name": None, "default_branch": "main", "vvpost_project": "dashzappts",
               "vvpost_workspace": None, "vvpost_environment": None, "vvcloud_app": None,
               "esteira": {"regras": {"ferramentas": PASTA["etapas"][0]["desenvolver"]["ferramentas"]}}}
        with mock.patch.object(esteira, "_fonte", return_value=None), mock.patch.object(db, "settings", return_value=PAINEL), \
             mock.patch.object(esteira, "regras", return_value={**PAINEL, "ferramentas": row["esteira"]["regras"]["ferramentas"]}):
            spec, _ = ea.de_banco(row)
            texto = ea.para_yaml({"cliente": None, "nome": None, "agentes": {}, "telemetria": None, "repositorios": [spec]})
            de_novo = ev.validar(yaml.safe_load(texto))
        self.assertIn("- repo: dashzappts", texto)
        self.assertNotIn("issues:", texto)
        self.assertNotIn("só o PR", texto.split("- repo: dashzappts", 1)[1])
        self.assertIn("que o VVPost traz para a pasta", texto)
        self.assertEqual(de_novo["repositorios"][0], spec)

    def test_o_trecho_sozinho_diz_onde_entra(self):
        trecho = "- desenvolver:\n    ferramentas:\n      code: {permitir: [\"relay:*\"], bloquear: [\"relay:rodar\"]}\n"
        with self.assertRaises(esteira.Invalido) as e:
            ev.ler(trecho)
        msg = str(e.exception)
        self.assertIn("Descartar", msg)
        self.assertIn("repositorios", msg)
        # O exemplo da mensagem é um arquivo que vale.
        exemplo = msg.split("Por exemplo:\n\n", 1)[1].replace("dono/nome", "acme/api")
        self.assertEqual(ev.validar(yaml.safe_load(exemplo))["repositorios"][0]["repo"], "acme/api")


class NoPasso(unittest.TestCase):
    def regra(self, key, step, ferramentas=FERRAMENTAS):
        with mock.patch.object(esteira, "regras", return_value={"ferramentas": ferramentas}):
            return grafo_despacho.ferramentas_do_passo({"id": 7, "repo": "api"}, key, step)

    def test_a_regra_efetiva_de_cada_passo(self):
        self.assertEqual(self.regra("plan", "plan"), {"permitir": ["leitura", "vvbuilder_pipeline_*"], "bloquear": ["install_plugins", "app_settings"]})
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

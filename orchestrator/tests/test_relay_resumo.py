"""O resumo da execução do relay em markdown (relay_resumo.py) e o modelo dele no esteira.yaml (desenvolver.relay_resumo):
o modelo padrão, o modelo próprio, o escape das células, os limites, e o modelo validado, gravado, exportado e no extra do
passo. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_relay_resumo
"""

import unittest
from unittest import mock

import yaml

from app import db, esteira, graph  # noqa: F401 - o graph antes do grafo_despacho (os dois se importam)
from app import esteira_arquivo as ea
from app import esteira_validacao as ev
from app import grafo_despacho
from app import relay_resumo as rr

TAREFA = {"passo": "code", "etapa": "code", "job_id": 42, "repo": "acme/api", "na_etapa_s": 725}


def acao(tipo, ok=True, estado="entregue", segundos=3, **args):
    return {"tipo": tipo, "args": args, "estado": estado, "ok": ok, "segundos": segundos}


class Resumo(unittest.TestCase):
    def test_modelo_padrao(self):
        acoes = [acao("ler", caminho="calc.py"), acao("buscar", padrao="def soma"),
                 acao("escrever", caminho="calc.py", conteudo="def soma(a, b): return a + b"),
                 acao("trocar", caminho="calc.py", de="a", para="b"), acao("trocar", ok=False, caminho="x.py"),
                 acao("rodar", ok=False, comando="pytest -q", segundos=65), acao("rodar", comando="pytest -q"),
                 acao("mcp_chamar", servidor="vvpost", ferramenta="get_source", argumentos={"id": 1}),
                 acao("listar", ok=None, estado="rodando", segundos=1)]
        md = rr.resumo_md(TAREFA, acoes)
        self.assertTrue(md.startswith("**Operador:** relay · Coder · **Etapa:** code · **Job:** #42 (acme/api)\n\n"))
        self.assertIn("| # | Ação | Alvo | Resultado | Tempo |\n| --- | --- | --- | --- | --- |\n| 1 | ler | calc.py | ✅ | 3 s |", md)
        self.assertIn("| 2 | buscar | def soma | ✅ | 3 s |", md)
        self.assertIn("| 6 | rodar | pytest -q | ❌ | 1 min |", md)
        self.assertIn("| 8 | mcp_chamar | vvpost/get_source | ✅ | 3 s |", md)
        self.assertIn("| 9 | listar | . | ⏳ | 1 s |", md)
        self.assertIn("**Arquivos tocados:** `calc.py`\n", md)  # único, e a troca que falhou não tocou nada
        self.assertIn("**Comandos e testes:** `pytest -q` ❌, `pytest -q` ✅\n", md)
        self.assertTrue(md.endswith("**Tempo na etapa:** 12 min"))
        # Só metadados: nada do conteúdo escrito nem dos argumentos.
        self.assertNotIn("return a + b", md)
        self.assertNotIn("argumentos", md)

    def test_sem_acoes(self):
        md = rr.resumo_md({"passo": "plan", "etapa": "plan", "job_id": 1, "repo": "api", "na_etapa_s": None}, [])
        self.assertIn("relay · Planner · **Etapa:** plan", md)
        self.assertIn("**Arquivos tocados:** nenhum", md)
        self.assertIn("**Comandos e testes:** nenhum", md)
        self.assertIn("**Tempo na etapa:** —", md)

    def test_modelo_proprio_e_placeholder_desconhecido(self):
        md = rr.resumo_md(TAREFA, [acao("rodar", comando="make")], "## {papel} ({etapa}) {desconhecido} {comandos} {job}")
        self.assertEqual(md, "## Coder (code) {desconhecido} `make` ✅ 42")
        self.assertEqual(rr.resumo_md({**TAREFA, "papel": "Outro"}, [], "{papel}"), "Outro")
        self.assertIn("**Operador:**", rr.resumo_md(TAREFA, [], "  "))  # vazio: o padrão

    def test_escape_das_celulas(self):
        md = rr.resumo_md(TAREFA, [acao("rodar", comando="grep -c x |\nwc -l"), acao("ler", caminho="a|b\\c.md")])
        self.assertIn("| 1 | rodar | grep -c x \\| wc -l | ✅ |", md)
        self.assertIn("| 2 | ler | a\\|b\\\\c.md | ✅ |", md)
        self.assertIn("`grep -c x | wc -l` ✅", md)  # fora da tabela, em código, numa linha

    def test_limites(self):
        acoes = [acao("rodar", comando=f"cmd{n} " + "x" * 200) for n in range(40)]
        md = rr.resumo_md(TAREFA, acoes)
        linhas = [l for l in md.splitlines() if l.startswith("| ") and "rodar" in l]
        self.assertEqual(len(linhas), rr.LINHAS_MAX)
        self.assertIn("| … | 10 anteriores |", md)
        self.assertTrue(linhas[0].startswith("| 11 | rodar | cmd10 "))
        self.assertLessEqual(len(rr.alvo("rodar", acoes[0]["args"])), rr.ALVO_MAX)
        comandos = md.split("**Comandos e testes:** ")[1].split("\n")[0]
        self.assertEqual(comandos.count("`") // 2, rr.COMANDOS_MAX)
        self.assertIn("cmd30", comandos)
        self.assertNotIn("cmd29", comandos)

    def test_tempo(self):
        self.assertEqual([rr.tempo(s) for s in (0, 3.7, 59, 60, 725, 3600, 3900, None, "x")],
                         ["0 s", "3 s", "59 s", "1 min", "12 min", "1 h", "1 h 5 min", "—", "—"])

    def test_validar(self):
        self.assertEqual(rr.validar("**{papel}**"), "**{papel}**")
        for v in ("", "   ", None, 3, "x" * (rr.MODELO_MAX + 1)):
            with self.subTest(v=v), self.assertRaises(rr.Invalido):
                rr.validar(v)


MODELO = "**{papel}** · {etapa}\n\n| # | Ação |\n| --- | --- |\n{linhas}\n\nArquivos: {arquivos} \"ok\""
REPO = {"repo": "acme/api", "vvpost": {"projeto": "api", "workspace": "vvpost", "ambiente": "vvbuilder"},
        "etapas": [{"desenvolver": {"agente": "acp-relay", "relay_resumo": MODELO}}]}
PAINEL = {"max_fixes": 2, "require_approval": True, "auto_approve_score": 101, "default_agent": "simulado"}


class NoEsteira(unittest.TestCase):
    def test_vai_para_as_regras_do_repositorio(self):
        spec = ev.validar_repo(REPO, 0)
        self.assertEqual(ea.campos(spec)["esteira"]["regras"], {"default_agent": "acp-relay", "relay_resumo": MODELO})

    def test_exportar_e_aplicar_de_novo_nao_perde_nada(self):
        with mock.patch.object(db, "settings", return_value=PAINEL):
            doc = ev.validar({"versao": 1, "repositorios": [REPO]})
            texto = ea.para_yaml(doc)
            de_novo = ev.validar(yaml.safe_load(texto))
        self.assertIn("relay_resumo: ", texto)
        self.assertIn("# o resumo da execução", texto)
        self.assertEqual(dict(de_novo["repositorios"][0]["etapas"])["desenvolver"]["relay_resumo"], MODELO)

    def test_do_banco_volta_ao_arquivo(self):
        row = {"id": 1, "name": "api", "full_name": "acme/api", "default_branch": "main", "vvpost_project": "api",
               "vvpost_workspace": "vvpost", "vvpost_environment": "vvbuilder", "vvcloud_app": None,
               "esteira": {"regras": {"relay_resumo": MODELO}}}
        with mock.patch.object(esteira, "_fonte", return_value=None), \
             mock.patch.object(esteira, "regras", return_value={**db.DEFAULT_SETTINGS, "relay_resumo": MODELO}):
            spec, _ = ea.de_banco(row)
        self.assertEqual(dict(spec["etapas"])["desenvolver"]["relay_resumo"], MODELO)

    def test_invalido(self):
        for v in ("", ["x"], "x" * 4001):
            with self.subTest(v=v), self.assertRaises(esteira.Invalido) as e:
                ev.validar_repo({**REPO, "etapas": [{"desenvolver": {"relay_resumo": v}}]}, 0)
            self.assertIn("desenvolver.relay_resumo", str(e.exception))

    def test_no_passo(self):
        with mock.patch.object(esteira, "regras", return_value={"relay_resumo": MODELO}):
            self.assertEqual(grafo_despacho.resumo_do_passo({"id": 7, "repo": "api"}), MODELO)
        for regras in ({}, {"relay_resumo": " "}):
            with mock.patch.object(esteira, "regras", return_value=regras):
                self.assertIsNone(grafo_despacho.resumo_do_passo({"id": 7, "repo": "api"}))
        with mock.patch.object(esteira, "regras", side_effect=RuntimeError("sem banco")), mock.patch.object(db, "log"):
            self.assertIsNone(grafo_despacho.resumo_do_passo({"id": 7, "repo": "api"}))


if __name__ == "__main__":
    unittest.main()

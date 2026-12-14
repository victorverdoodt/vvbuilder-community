"""O brief da frente da central (aprendizados do Claude Code, C10): as quatro partes e a lista das irmãs."""
import unittest
from unittest import mock

from fastapi import HTTPException

from app import api_jobs, central_brief

BRIEF = """Cadastro de salas na API de reservas.

## Objetivo
CRUD de salas com nome e capacidade.

## Pronto quando
vvpost run --env vvbuilder passa nos cenários de salas.

**Área de arquivos**: src/salas/, test/salas.test.ts
- Não tocar: src/agenda/** e o contrato.obk
"""


class Partes(unittest.TestCase):
    def test_acha_as_quatro_partes_em_titulo_linha_e_lista(self):
        p = central_brief.partes(BRIEF)
        self.assertEqual(set(p), {"objetivo", "pronto", "area", "nao_tocar"})
        self.assertEqual(p["objetivo"], "CRUD de salas com nome e capacidade.")
        self.assertEqual(p["area"], "src/salas/, test/salas.test.ts")
        self.assertEqual(central_brief.faltam(BRIEF), [])

    def test_diz_o_que_falta(self):
        self.assertEqual(central_brief.faltam("Objetivo: salas\nfaça o CRUD"), ["Pronto quando", "Área de arquivos", "Não tocar"])
        # O rótulo no meio de uma frase não conta.
        self.assertIn("Objetivo", central_brief.faltam("o objetivo é ter salas"))

    def test_area_sobreposta_por_pasta_ou_arquivo(self):
        self.assertEqual(central_brief.sobrepoe("src/salas/, test/x.ts", "src/salas/repo.ts e docs"), ["src/salas/repo.ts"])
        self.assertEqual(central_brief.sobrepoe("src/agenda/**", "src/salas/"), [])
        self.assertEqual(central_brief.sobrepoe("", "src/a"), [])


class Exigir(unittest.TestCase):
    def test_so_vale_para_a_central(self):
        self.assertIsNone(central_brief.exigir("qualquer pedido", "vvpost-cli"))
        self.assertEqual(central_brief.exigir(BRIEF, "central"), "src/salas/, test/salas.test.ts")

    def test_brief_incompleto_da_central_e_422_com_o_modelo(self):
        with mock.patch.object(central_brief.db, "log"), self.assertRaises(HTTPException) as e:
            central_brief.exigir("Objetivo: salas", "central")
        self.assertEqual(e.exception.status_code, 422)
        self.assertIn("falta Pronto quando, Área de arquivos, Não tocar", e.exception.detail)
        self.assertIn("## Não tocar", e.exception.detail)


class Irmas(unittest.TestCase):
    def test_lista_no_fim_do_pedido_com_aviso_de_area_em_comum(self):
        lista = [{"id": 12, "title": "Agenda", "status": "running", "area": "src/agenda/"},
                 {"id": 13, "title": "Salas v0", "status": "queued", "area": "src/salas/modelo.ts"},
                 {"id": 14, "title": "Docs", "status": "running", "area": None}]
        texto, avisos = central_brief.anexar("pedido", lista, "src/salas/")
        self.assertIn("## Frentes irmãs abertas (na largada)", texto)
        self.assertIn("- #12 Agenda (running): área src/agenda/", texto)
        self.assertIn("- #14 Docs (running): área não dita", texto)
        self.assertIn('canal_postar com para "job:<n>"', texto)
        self.assertEqual(avisos, ["#13 Salas v0 também mexe em src/salas/modelo.ts"])
        self.assertIn("Área em comum: #13 Salas v0", texto)
        self.assertEqual(central_brief.anexar("pedido", [], "src/x"), ("pedido", []))

    def test_irmas_sao_as_abertas_da_central_no_mesmo_repositorio(self):
        with mock.patch.object(central_brief.db, "q", return_value=[]) as q:
            central_brief.irmas("api")
        sql, origem, repo, terminadas, limite = q.call_args.args
        self.assertIn("NOT (status = ANY(%s))", sql)
        self.assertEqual((origem, repo, limite), ("central", "api", central_brief.IRMAS_MAX))
        self.assertIn("delivered", terminadas)


class CriarJob(unittest.TestCase):
    def test_execucao_da_central_grava_a_area_e_leva_as_irmas(self):
        body = api_jobs.JobInput(title="Salas", issue=BRIEF, repo="api", origem="central")
        irmas = [{"id": 13, "title": "Salas v0", "status": "queued", "area": "src/salas/modelo.ts"}]
        with mock.patch.object(api_jobs.db, "one", side_effect=[{"?column?": 1}, {"id": 20}]) as one, \
                mock.patch.object(api_jobs.central, "exigir_abrir"), \
                mock.patch.object(api_jobs.central_brief, "irmas", return_value=irmas), \
                mock.patch.object(api_jobs.esteira, "regras", return_value={"max_fixes": 2, "require_approval": True}), \
                mock.patch.object(api_jobs.esteira, "agente_padrao", return_value="claude-code"), \
                mock.patch.object(api_jobs.db, "event"), mock.patch.object(api_jobs.conducao, "start"):
            r = api_jobs.create_job(body)
        self.assertEqual(r["id"], 20)
        self.assertEqual(r["irmas"], [{"id": 13, "titulo": "Salas v0", "area": "src/salas/modelo.ts"}])
        self.assertEqual(r["sobreposicoes"], ["#13 Salas v0 também mexe em src/salas/modelo.ts"])
        insert = one.call_args_list[1].args
        self.assertIn("## Frentes irmãs abertas", insert[2])
        self.assertEqual(insert[7].obj, {"area": "src/salas/, test/salas.test.ts"})

    def test_execucao_do_painel_nao_muda(self):
        body = api_jobs.JobInput(title="Salas", issue="faça salas", repo="api")
        with mock.patch.object(api_jobs.db, "one", side_effect=[{"?column?": 1}, {"id": 21}]) as one, \
                mock.patch.object(api_jobs.central, "exigir_abrir"), \
                mock.patch.object(api_jobs.esteira, "regras", return_value={"max_fixes": 2, "require_approval": True}), \
                mock.patch.object(api_jobs.esteira, "agente_padrao", return_value="claude-code"), \
                mock.patch.object(api_jobs.db, "event"), mock.patch.object(api_jobs.conducao, "start"):
            self.assertEqual(api_jobs.create_job(body), {"id": 21})
        insert = one.call_args_list[1].args
        self.assertEqual((insert[2], insert[7]), ("faça salas", None))

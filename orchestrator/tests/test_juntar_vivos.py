"""O backlog relido atualiza a configuração do item rodando (projetos_backlog.juntar, CAMPOS_VIVOS). Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import json
import unittest
from unittest import mock

from app import projetos

from tests.test_projetos import item


class CamposVivos(unittest.TestCase):
    def test_juntar_atualiza_a_configuracao_do_item_rodando(self):
        # DW3, 05/11: o "modelo" do item 28 entrou na main com o job 423 rodando e o modelo_do_item seguia sem ele.
        rodando = {**item("28", "rodando", 423), "modelo_revisor": "velho", "smoke": {"command": ["velho"]}}
        feito = {**item("27", "feito", 400), "modelo": "o de quando rodou"}
        novos = projetos.ler_backlog(json.dumps({"itens": [
            {"id": "27", "titulo": "t", "descricao": "d", "criterio": "c", "modelo": "deepseek/deepseek-v4-pro"},
            {"id": "28", "titulo": "mudou", "descricao": "d", "criterio": "c", "modelo": "deepseek/deepseek-v4-pro"}]}), 30)
        out = {i["id"]: i for i in projetos.juntar([feito, rodando], novos, 30)}
        self.assertEqual(out["28"]["modelo"], "deepseek/deepseek-v4-pro")
        self.assertNotIn("modelo_revisor", out["28"])  # saiu do arquivo, sai do item
        self.assertNotIn("smoke", out["28"])
        # O título e o critério também seguem a principal (o recorte do 28 no DW3#69 com o 423 rodando).
        self.assertEqual((out["28"]["status"], out["28"]["titulo"], out["28"]["job_id"]), ("rodando", "mudou", 423))
        self.assertEqual(out["27"]["modelo"], "o de quando rodou")  # o feito não muda



BACKLOG = json.dumps({"itens": [
    {"id": "62", "titulo": "t", "descricao": "d", "criterio": "c"},
    {"id": "28", "titulo": "t", "descricao": "d", "criterio": "c", "modelo": "deepseek/deepseek-v4-pro",
     "smoke": {"command": ["python3", "-m", "unittest", "tests.test_m6_duelo.JogoTest"], "timeoutSeconds": 900}}]})


class ProjetoParado(unittest.TestCase):
    """DW3, 05/11: com o projeto parado (o 62 falhou), o tick não relia nada, e o fix-2 do 423 saiu no flash."""

    def projeto(self):
        return {"id": 1, "repo": "d/r", "status": "parado", "max_itens": 30, "itens": [
            item("62", "falhou", 421), {**item("28", "rodando", 423), "smoke": {"command": ["velho"]}}]}

    def rodar(self, p, *, backlog=BACKLOG):
        salvos, logs = [], []
        projetos._relido.pop(p["id"], None)
        with mock.patch.object(projetos, "backlog_do_repo", return_value=backlog), \
             mock.patch.object(projetos.db, "one", return_value={"connection_id": 1, "full_name": "d/r", "default_branch": "main"}), \
             mock.patch.object(projetos.db, "q", side_effect=lambda sql, *a: [p] if sql.startswith("SELECT * FROM projetos") else [] if sql.lstrip().startswith("SELECT") else salvos.append(a) or []), \
             mock.patch.object(projetos.db, "log", side_effect=lambda *a: logs.append(a)):
            projetos.tick()
        return salvos, logs

    def test_o_tick_do_projeto_parado_atualiza_o_item_rodando(self):
        p = self.projeto()
        salvos, logs = self.rodar(p)
        it = {i["id"]: i for i in p["itens"]}
        self.assertEqual(it["28"]["modelo"], "deepseek/deepseek-v4-pro")
        self.assertEqual(it["28"]["smoke"]["timeoutSeconds"], 900)
        self.assertEqual((it["28"]["status"], it["62"]["status"], p["status"]), ("rodando", "falhou", "parado"))
        self.assertEqual(len(salvos), 1)
        self.assertTrue(any("item(ns) 28" in str(x) for x in logs))
        # Na próxima volta, dentro de RELER_S, não relê de novo.
        salvos, _ = self.rodar_sem_limpar(p)
        self.assertEqual(salvos, [])

    def test_o_projeto_parado_segue_a_fila_da_principal(self):
        # DW3, 05/11: a main tirou o 28b, o 28c, o 62b e o 62c e criou o 68 (vvbuilder-DW3#72 e #74), e o projeto parado
        # seguia com os quatro pendentes e sem o 68. O 62 que falhou fica como está.
        p = self.projeto()
        p["itens"] += [item(k, depende_de=[k[:2]]) for k in ("28b", "28c", "62b", "62c")]
        backlog = json.dumps({"itens": [*json.loads(BACKLOG)["itens"], {"id": "68", "titulo": "t", "descricao": "d", "criterio": "c"}]})
        salvos, logs = self.rodar(p, backlog=backlog)
        self.assertEqual([(i["id"], i["status"]) for i in p["itens"]], [("62", "falhou"), ("28", "rodando"), ("68", "pendente")])
        self.assertEqual(p["itens"][0]["job_id"], 421)
        self.assertEqual(len(salvos), 1)
        self.assertTrue(any("saíram 28b, 28c, 62b, 62c; entraram 68" in str(x) for x in logs), logs)

    def test_o_teto_que_corta_a_fila_vira_aviso_no_projeto(self):
        # DW3, 05/11: depois do #262, o 67 e o 68 não entraram (max_itens 64) e nada avisava: o juntar corta em silêncio.
        p = {**self.projeto(), "max_itens": 3}
        extras = [{"id": k, "titulo": "t", "descricao": "d", "criterio": "c"} for k in ("67", "68")]
        backlog = json.dumps({"itens": [*json.loads(BACKLOG)["itens"], *extras]})
        salvos, logs = self.rodar(p, backlog=backlog)
        self.assertEqual([i["id"] for i in p["itens"]], ["62", "28", "67"])
        self.assertIn("1 item(ns) do backlog fora da fila (68): o projeto aceita até 3", p["aviso_backlog"])
        self.assertIn((p["aviso_backlog"], 1), salvos)
        self.assertTrue(any("fora da fila (68)" in str(x) for x in logs), logs)
        # Subiu o teto: o 68 entra e o aviso some.
        p["max_itens"] = 4
        salvos, _ = self.rodar(p, backlog=backlog)
        self.assertEqual([i["id"] for i in p["itens"]], ["62", "28", "67", "68"])
        self.assertIsNone(p["aviso_backlog"])
        self.assertIn((None, 1), salvos)

    def test_item_que_entra_com_o_projeto_parado_fica_feito_e_o_projeto_volta(self):
        # DW3, 05/11: o 62 falhou 2 vezes e parou o projeto; o Retomar do job 421 o devolveu a "rodando", o PR #78 entrou,
        # e o projeto seguiu parado com o motivo do 62 e o item rodando.
        p = {**self.projeto(), "teto_usd": 100, "motivo": "o item 62 falhou 2 vezes (último job #421)",
             "itens": [item("62", "rodando", 421), item("28", "pendente")]}
        jobs = {421: {"status": "delivered", "delivery": {"merged": True}}}
        with mock.patch.object(projetos, "_job", side_effect=lambda j: jobs.get(j, {})), \
             mock.patch.object(projetos, "gasto", return_value=10.0), mock.patch.object(projetos, "documentar"):
            salvos, logs = self.rodar(p)
        self.assertEqual([(i["id"], i["status"]) for i in p["itens"]], [("62", "feito"), ("28", "pendente")])
        self.assertEqual((p["status"], p["motivo"]), ("executando", None))
        self.assertIn((1,), salvos)  # o UPDATE que volta o projeto a executar
        self.assertTrue(any("voltou a executar" in str(x) for x in logs), logs)

    def test_parado_por_outro_motivo_segue_parado(self):
        p = {**self.projeto(), "teto_usd": 100, "motivo": "o item 62 falhou 2 vezes (último job #421); o item 63 falhou 2 vezes",
             "itens": [item("62", "rodando", 421), item("63", "falhou", 430)]}
        jobs = {421: {"status": "delivered", "delivery": {"merged": True}}}
        with mock.patch.object(projetos, "_job", side_effect=lambda j: jobs.get(j, {})), \
             mock.patch.object(projetos, "gasto", return_value=10.0), mock.patch.object(projetos, "documentar"):
            self.rodar(p)
        self.assertEqual(p["itens"][0]["status"], "feito")
        self.assertEqual(p["status"], "parado")

    def rodar_sem_limpar(self, p):
        salvos = []
        with mock.patch.object(projetos, "backlog_do_repo", side_effect=AssertionError("releu antes de RELER_S")), \
             mock.patch.object(projetos.db, "one", return_value={"status": "running"}), \
             mock.patch.object(projetos.db, "q", side_effect=lambda sql, *a: [p] if sql.startswith("SELECT * FROM projetos") else [] if sql.lstrip().startswith("SELECT") else salvos.append(a) or []), \
             mock.patch.object(projetos.db, "log"):
            projetos.tick()
        return salvos, None

    def test_backlog_invalido_fica_o_anterior(self):
        p = self.projeto()
        salvos, logs = self.rodar(p, backlog="não é json")
        self.assertEqual(salvos, [])
        self.assertNotIn("modelo", p["itens"][1])
        self.assertTrue(any("não foi relida" in str(x) for x in logs))


if __name__ == "__main__":
    unittest.main()

"""Subir o modelo do Fixer depois de rodadas sem avanço (esteira nova escalar_modelo; DW3, job 420 do item 28: três
rodadas no deepseek-flash no mesmo menu de troca). Sem banco: a assinatura do bloqueio, a subida na terceira rodada, a
volta quando avança, o modelo forte do item e o modelo no payload do passo.

    cd orchestrator && python3 -m unittest tests.test_escalar
"""

import json
import unittest
from unittest import mock

from app import graph  # noqa: I001 - o graph primeiro: ele importa os grafo_*
from app import grafo_escalar, projetos

JOB = {"id": 420, "repo": "r", "title": "t", "issue": "i", "agent": "opencode", "max_fixes": 5, "model": None}
TICKET = {"kind": "projeto", "projeto": 1, "item": "28", "fase": "execucao", "model": "deepseek/deepseek-flash"}


def gates(*nao_alcancado):
    return {"ok": False, "gates": {"smoke": {"ok": False, "nao_alcancado": list(nao_alcancado)}, "testes": {"ok": True}}}


# O mesmo bloqueio com números que mudam a cada rodada (o quadro, o tempo): não é avanço.
PRESO = [gates("m28: menu_troca = nao_alcancado (quadro 1201, 43 s)"), gates("m28: menu_troca = nao_alcancado (quadro 1388, 51 s)"),
         gates("m28: menu_troca = nao_alcancado (quadro 977, 40 s)")]
ANDOU = gates("m28: nocaute_volta = nao_alcancado (quadro 2200, 48 s)")


class Rodadas(unittest.TestCase):
    def rodar(self, sequencia, ligada=True, item=None, agente="opencode"):
        """O fix de cada rodada, com os gates da sequência antes dela. Devolve o modelo pedido em cada uma."""
        state = {"job_id": 420, "fixes": 0, "plan": "p", "critique": {}}
        modelos = []
        disp = mock.Mock(side_effect=lambda *a, **k: {"summary": "s", "roundFiles": ["tools/m28.py"]})
        job = {**JOB, "agent": agente}
        with mock.patch.object(graph, "job_of", return_value=job), mock.patch.object(graph, "_ticket", return_value=TICKET), \
             mock.patch.object(grafo_escalar.esteira_nova, "ligada", side_effect=lambda t, n: ligada and n == "escalar_modelo"), \
             mock.patch.object(projetos, "modelo_do_item", return_value=None), \
             mock.patch("app.regua.item_do_job", return_value=item or {"id": "28"}), \
             mock.patch.object(graph, "dispatch", disp), mock.patch.object(graph, "continuacoes"), \
             mock.patch.object(graph, "guarded", return_value=[]), mock.patch.object(graph.db, "event") as ev, \
             mock.patch.object(graph.db, "one", return_value={"result": {}}), mock.patch.object(graph.db, "merge_result") as mr:
            for g in sequencia:
                state = {**state, "gates": g}
                state.update(graph.fix(state))
                modelos.append(disp.call_args.args[3].get("_modelo_escalado"))
        self.eventos = " | ".join(str(c.args[2]) for c in ev.call_args_list)
        self.mr = mr
        return modelos

    def test_tres_rodadas_no_mesmo_bloqueio_sobem_na_terceira(self):
        self.assertEqual(self.rodar(PRESO), [None, None, "deepseek/deepseek-v4-pro"])
        self.assertIn("2 rodadas sem avanço", self.eventos)
        self.assertEqual(self.mr.call_args.args[1]["escaladas"], [{"rodada": 3, "de": "deepseek/deepseek-flash",
                                                                  "para": "deepseek/deepseek-v4-pro"}])

    def test_volta_ao_modelo_de_antes_quando_avanca(self):
        self.assertEqual(self.rodar([*PRESO, ANDOU]), [None, None, "deepseek/deepseek-v4-pro", None])
        self.assertIn("volta ao modelo de antes", self.eventos)

    def test_avanco_no_meio_zera_a_conta(self):
        self.assertEqual(self.rodar([PRESO[0], ANDOU, PRESO[1]]), [None, None, None])

    def test_desligada_nao_sobe(self):
        self.assertEqual(self.rodar(PRESO, ligada=False), [None, None, None])

    def test_agente_auto_fica_com_o_roteador(self):
        with mock.patch.object(graph.roteador, "nivel_do_fix", return_value="media"), \
             mock.patch.object(graph.roteador, "config", return_value={"teto": "maxima"}):
            self.assertEqual(self.rodar(PRESO, agente="auto"), [None, None, None])

    def test_modelo_forte_do_item(self):
        self.assertEqual(self.rodar(PRESO, item={"id": "28", "modelo_forte": "anthropic/claude-sonnet-5-5"})[-1],
                         "anthropic/claude-sonnet-5-5")

    def test_bloqueantes_do_revisor(self):
        def c(texto):
            return {"verdict": "mudar", "findings": [{"gravidade": "bloqueante", "arquivo": "a.py", "texto": texto}]}
        s1 = grafo_escalar.assinatura({"critique": c("a linha 12 lê a RAM de A duas vezes")}, True)
        s2 = grafo_escalar.assinatura({"critique": c("a linha 31 lê a RAM de A duas vezes")}, True)
        s3 = grafo_escalar.assinatura({"critique": c("o GIF só mostra o estado final")}, True)
        self.assertEqual(s1, s2)
        self.assertNotEqual(s1, s3)


class Modelo(unittest.TestCase):
    def test_irmao_forte(self):
        self.assertEqual(grafo_escalar.forte("opencode-go/deepseek-v4.1-flash", None), "opencode-go/deepseek-v4-pro")
        self.assertEqual(grafo_escalar.forte("claude-haiku-5-5", None), "claude-sonnet-5-5")
        self.assertIsNone(grafo_escalar.forte("deepseek/deepseek-v4-pro", None))
        self.assertIsNone(grafo_escalar.forte(None, None))

    def test_o_payload_do_fix_leva_o_modelo_forte(self):
        extra = {"iteration": 3, "_modelo_escalado": "deepseek/deepseek-v4-pro"}
        with mock.patch.object(graph.esteira, "aplicar_perfil", side_effect=lambda j, s, e: ({}, e)), \
             mock.patch.object(projetos, "modelo_do_item", return_value=None), \
             mock.patch.object(graph.mecanismos, "do_job", return_value={}), \
             mock.patch("app.grafo_despacho.esteira_nova.ligada", return_value=False), \
             mock.patch("app.grafo_despacho.notas_gerente.do_job", return_value=None), \
             mock.patch.object(graph, "notas_do_item", return_value=None), mock.patch.object(graph.db, "one", return_value={}):
            model, out = graph.extra_do_passo(JOB, TICKET, "fix-3", "fix", extra, nova=False)
        self.assertEqual(model, {"model": "deepseek/deepseek-v4-pro"})
        self.assertNotIn("_modelo_escalado", out)
        self.assertIn("_modelo_escalado", extra)  # o pedido do nó fica igual para a repetição (-c2, -r2)


class Backlog(unittest.TestCase):
    def test_modelo_forte_no_item(self):
        base = {"id": "28", "titulo": "t", "descricao": "d", "criterio": "c"}
        it = projetos.ler_backlog(json.dumps({"itens": [{**base, "modelo_forte": "deepseek/deepseek-v4-pro"}]}), 10)[0]
        self.assertEqual(it["modelo_forte"], "deepseek/deepseek-v4-pro")
        with self.assertRaises(projetos.BacklogInvalido):
            projetos.ler_backlog(json.dumps({"itens": [{**base, "modelo_forte": "um modelo forte"}]}), 10)


if __name__ == "__main__":
    unittest.main()

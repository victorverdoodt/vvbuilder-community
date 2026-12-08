"""O resumo degenerado do Fixer (vídeo, 11/11: o fix-7 do job 648 devolveu idiomas e símbolos misturados) sobe o
modelo na rodada seguinte, sem esperar as rodadas sem avanço. Sem banco:

    cd orchestrator && python3 -m unittest tests.test_resumo_degenerado
"""

import unittest
from unittest import mock

from app import graph  # noqa: F401,I001 (o graph carrega o grafo_escalar)
from app import grafo_escalar

LIXO = "修复 тест ∑∆ 服务器 kill() ≈≈ процесс §§ 完成 ¤¤ ∂∂ проверка ✓✓ 测试通过 ≠≠ ∞∞ сервер ⊕⊕ 进程 ⌘⌘ vite ⁂⁂ 完毕"
BOM = ("Mudei gates/prototipo.test.mjs: o vite sobe com detached e o after mata o grupo com process.kill(-pid). "
       "O node --test sai sozinho em 12 s; nada fica ouvindo na porta 4173.")


class Degenerado(unittest.TestCase):
    def test_lixo_acusa(self):
        self.assertIsNotNone(grafo_escalar.degenerado(LIXO))

    def test_resumo_normal_e_curto_nao_acusam(self):
        self.assertIsNone(grafo_escalar.degenerado(BOM))
        self.assertIsNone(grafo_escalar.degenerado("Corrigi o teste (ação rápida, não é lixo)." * 3))
        self.assertIsNone(grafo_escalar.degenerado("∑∆"))

    def test_citacao_em_japones_ou_emoji_nao_acusa(self):
        jp = ("Corrigi a fonte do menu: a string 「ドラゴンの剣を手に入れた」 agora quebra a linha certo, e o teste "
              "confere a largura de cada glifo com a tabela da fonte original do jogo, sem cortar o último caractere.")
        emoji = ("Troquei o identificador do botão 🚀 lançar para lançar_foguete e o teste de acessibilidade agora "
                 "lê o rótulo; o ✓ do resumo da tela continua igual, e o snapshot foi regerado sem outras mudanças.")
        self.assertIsNone(grafo_escalar.degenerado(jp))
        self.assertIsNone(grafo_escalar.degenerado(emoji))

    def test_sobe_o_modelo_na_rodada_seguinte(self):
        job = {"id": 648, "repo": "r", "agent": "opencode"}
        st = {"assinaturas_fix": ["a"], "fix_summary": LIXO}
        with mock.patch.object(graph, "_ticket", return_value={}), \
             mock.patch.object(grafo_escalar.esteira_nova, "ligada", return_value=True), \
             mock.patch.object(grafo_escalar, "modelo_base", return_value="nvidia/fraco"), \
             mock.patch.object(grafo_escalar, "forte", return_value="nvidia/forte"), \
             mock.patch("app.regua.item_do_job", return_value={}), \
             mock.patch.object(grafo_escalar.db, "event") as ev, mock.patch.object(grafo_escalar.db, "one", return_value={}), \
             mock.patch.object(grafo_escalar.db, "merge_result"):
            self.assertEqual(grafo_escalar.escolher(job, st, 8, "b"), "nvidia/forte")
        self.assertIn("degenerado", ev.call_args.args[2])

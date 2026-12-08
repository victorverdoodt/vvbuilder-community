"""O que a entrega precisa e o que falta (faltantes.py): o backlog declara recursos_necessarios e produz, a esteira decide
entre seguir, pedir, prototipar e parar, o gerente registra o recurso e o item volta para a fila. Sem banco.

    cd orchestrator && python3 -m unittest tests.test_faltantes
"""

import json
import unittest
from unittest import mock

from app import faltantes, projetos, protocolo
from tests.test_projetos import ComTick, item


def backlog(*itens):
    return json.dumps({"itens": [{"id": i, "titulo": i, "descricao": "d", "criterio": "c", **extra} for i, extra in itens]})


class Backlog(unittest.TestCase):
    def test_le_recursos_e_produz(self):
        it = projetos.ler_backlog(backlog(("1", {"recursos_necessarios": ["repositorio", {"tipo": "produto", "para": "gravar o app"}],
                                               "produz": ["prototipo/*", "/roteiro.md"]}), ("2", {})), 30)
        self.assertEqual(it[0]["recursos_necessarios"], [{"tipo": "repositorio"}, {"tipo": "produto", "para": "gravar o app"}])
        self.assertEqual(it[0]["produz"], ["prototipo/*", "roteiro.md"])
        self.assertNotIn("recursos_necessarios", it[1])
        self.assertNotIn("produz", it[1])

    def test_recusa_o_invalido(self):
        for extra, erro in [({"recursos_necessarios": ["cafe"]}, "recursos_necessarios aceita"),
                            ({"recursos_necessarios": "repositorio"}, "lista"),
                            ({"recursos_necessarios": [{"tipo": "voz", "para": "x" * 201}]}, "texto curto"),
                            ({"produz": ["../fora"]}, "produz é uma lista"),
                            ({"produz": "roteiro.md"}, "produz é uma lista")]:
            with self.assertRaisesRegex(projetos.BacklogInvalido, erro):
                projetos.ler_backlog(backlog(("1", extra)), 30)


class Decisao(unittest.TestCase):
    def setUp(self):
        self.item = {**item("v1"), "titulo": "Vídeo do produto", "recursos_necessarios": [{"tipo": "produto", "para": "gravar as telas"}, {"tipo": "voz"}]}

    def test_com_tudo_segue(self):
        p = {"repo": "d/r", "recursos": [{"tipo": "repositorio", "ref": "d/app"}, {"tipo": "voz", "ref": "ELEVENLABS_API_KEY"}]}
        self.assertEqual(faltantes.decidir(self.item, p, {}), ("seguir", None))
        # A página e o protótipo também valem como produto.
        self.assertEqual(faltantes.faltantes(self.item, [{"tipo": "pagina", "ref": "https://x"}]), [{"tipo": "voz"}])
        self.assertEqual(faltantes.faltantes(self.item, [{"tipo": "prototipo"}, {"tipo": "voz"}]), [])

    def test_sem_produto_a_receita_decide(self):
        p = {"repo": "d/r", "recursos": []}
        acao, ped = faltantes.decidir(self.item, p, {})
        self.assertEqual((acao, ped["tipo"], ped["item"]), ("pedir", "produto", "v1"))
        self.assertEqual(protocolo.validar("espera_voce", {k: v for k, v in ped["pacote"].items() if k != "cortada"}), [])
        self.assertEqual(ped["pacote"]["pedido"], {"tipo": "produto", "para": "v1", "detalhe": "gravar as telas"})
        self.assertTrue(any("prototipar" in o for o in ped["pacote"]["opcoes"]))
        self.assertEqual(faltantes.decidir(self.item, p, {"sem_produto": "prototipar"}), ("prototipar", {"tipo": "produto", "para": "gravar as telas"}))
        acao, motivo = faltantes.decidir(self.item, p, {"sem_produto": "parar"})
        self.assertEqual(acao, "parar")
        self.assertIn("sem_produto", motivo)
        # A regra vem da receita quando ninguém passa.
        with mock.patch("app.esteira.regras", return_value={"sem_produto": "prototipar"}):
            self.assertEqual(faltantes.decidir(self.item, p)[0], "prototipar")

    def test_o_que_nao_e_produto_sempre_pede(self):
        p = {"repo": "d/r", "recursos": [{"tipo": "repositorio", "ref": "d/app"}]}
        acao, ped = faltantes.decidir(self.item, p, {"sem_produto": "prototipar"})
        self.assertEqual((acao, ped["tipo"]), ("pedir", "voz"))
        self.assertIn("ElevenLabs", ped["texto"])


class Registro(unittest.TestCase):
    def projeto(self):
        v1 = {**item("v1"), "recursos_necessarios": [{"tipo": "produto"}]}
        v2 = {**item("v2"), "recursos_necessarios": [{"tipo": "produto"}, {"tipo": "voz"}]}
        p = {"id": 3, "repo": "d/r", "itens": [v1, v2, item("v3")], "recursos": [], "pedidos": []}
        for it in (v1, v2):
            faltantes.pedir(p, it, faltantes.decidir(it, p, {})[1])
        return p

    def test_pedir_tira_da_fila_uma_vez_por_item(self):
        p = self.projeto()
        self.assertEqual([i["status"] for i in p["itens"]], [faltantes.STATUS, faltantes.STATUS, "pendente"])
        faltantes.pedir(p, p["itens"][0], faltantes.decidir(p["itens"][0], p, {})[1])
        self.assertEqual([x["item"] for x in p["pedidos"]], ["v2", "v1"])

    def test_registrar_devolve_quem_ficou_coberto(self):
        p = self.projeto()
        self.assertEqual(faltantes.registrar(p, {"tipo": "repositorio", "ref": "d/app", "origem": "gerente"}), ["v1"])
        self.assertEqual([i["status"] for i in p["itens"]], ["pendente", faltantes.STATUS, "pendente"])
        self.assertEqual([x["item"] for x in p["pedidos"]], ["v2"])
        self.assertEqual(faltantes.registrar(p, {"tipo": "voz", "ref": "ELEVENLABS_API_KEY"}), ["v2"])
        self.assertEqual(p["pedidos"], [])
        self.assertEqual(faltantes.mecanismos(p["recursos"]), {"audio": True})
        self.assertEqual(faltantes.mecanismos([{"tipo": "pagina"}]), {"web": True})

    def test_responder_prototipar_seguir_e_parar(self):
        p = self.projeto()
        self.assertEqual(faltantes.responder(p, "v1", "prototipar"), "prototipar")
        self.assertTrue(p["itens"][0]["prototipar"])
        self.assertEqual(p["itens"][0]["status"], "pendente")
        self.assertEqual([r["tipo"] for r in p["recursos"]], ["prototipo"])
        # O protótipo agora cobre o produto do v2; só a voz falta nele.
        self.assertEqual(faltantes.faltantes(p["itens"][1], p["recursos"]), [{"tipo": "voz"}])
        with self.assertRaisesRegex(ValueError, "não está esperando"):
            faltantes.responder(p, "v1", "seguir")
        with self.assertRaisesRegex(ValueError, "prototipar, seguir ou parar"):
            faltantes.responder(p, "v2", "x")
        self.assertEqual(faltantes.responder(p, "v2", "parar"), "parar")
        self.assertEqual(p["itens"][1]["status"], faltantes.STATUS)  # parar não mexe no item: o projeto é que para
        self.assertEqual(faltantes.responder(p, "v2", "seguir"), "seguir")
        self.assertEqual((p["itens"][1]["status"], p["itens"][1]["sem_recurso"]), ("pendente", ["produto"]))
        self.assertEqual(p["pedidos"], [])

    def test_prototipar_so_responde_a_produto(self):
        p = {"id": 3, "repo": "d/r", "itens": [{**item("v2"), "recursos_necessarios": [{"tipo": "voz"}]}], "recursos": [], "pedidos": []}
        faltantes.pedir(p, p["itens"][0], faltantes.decidir(p["itens"][0], p, {})[1])
        with self.assertRaisesRegex(ValueError, "só responde a um pedido de produto"):
            faltantes.responder(p, "v2", "prototipar")

    def test_nota_do_prompt(self):
        p = {"recursos": [{"tipo": "repositorio", "ref": "d/app", "descricao": "o app"}, {"tipo": "prototipo", "ref": "prototipo/"}]}
        it = {**item("v1"), "prototipar": True, "produz": ["prototipo/*", "roteiro.md"], "sem_recurso": ["voz"]}
        n = faltantes.nota(p, it)
        for trecho in ("/entrada/repos/", "repositorio: d/app (o app)", "prototipo/", "decidiu prototipar", "roteiro.md", "seguir sem: voz"):
            self.assertIn(trecho, n)
        self.assertEqual(faltantes.nota({"recursos": []}, item("v1")), "")


class NoTick(ComTick):
    def tick(self, p, **kw):
        # O tick relê o backlog do repositório: o arquivo é o mesmo que os itens do projeto.
        arquivo = backlog(*[(i["id"], {"recursos_necessarios": [r["tipo"] for r in i["recursos_necessarios"]]} if i.get("recursos_necessarios") else {})
                            for i in p["itens"]])
        return super().tick(p, backlog=arquivo, **kw)

    def test_item_sem_produto_espera_o_gerente_e_o_projeto_nao_conclui(self):
        p = self.projeto(itens=[{**item("v1"), "recursos_necessarios": [{"tipo": "produto"}]}], recursos=[], pedidos=[])
        with mock.patch("app.esteira.regras", return_value={}):
            criados, updates = self.tick(p)
        self.assertEqual(criados, [])
        self.assertEqual(p["itens"][0]["status"], faltantes.STATUS)
        self.assertEqual(p["pedidos"][0]["tipo"], "produto")
        self.assertFalse(any("concluido" in u[0] or "parado" in u[0] for u in updates))
        # Mais um tick: nada anda e nada para.
        criados, updates = self.tick(p)
        self.assertEqual(criados, [])
        self.assertFalse(any("parado" in u[0] for u in updates))
        # O gerente registrou o repositório: o item volta e o próximo tick o despacha, com o recurso no prompt.
        self.assertEqual(faltantes.registrar(p, {"tipo": "repositorio", "ref": "d/app"}), ["v1"])
        criados, _ = self.tick(p)
        self.assertEqual((criados[0][0], criados[0][1]), ("execucao", "v1"))
        self.assertIn("/entrada/repos/", criados[0][2])

    def test_receita_prototipar_abre_o_item_com_a_ordem(self):
        p = self.projeto(itens=[{**item("v1"), "recursos_necessarios": [{"tipo": "produto"}]}, {**item("v2"), "recursos_necessarios": [{"tipo": "produto"}]}],
                         recursos=[], pedidos=[])
        with mock.patch("app.esteira.regras", return_value={"sem_produto": "prototipar"}):
            criados, _ = self.tick(p)
        self.assertEqual((criados[0][0], criados[0][1]), ("execucao", "v1"))
        self.assertIn("decidiu prototipar", criados[0][2])
        self.assertEqual([r["tipo"] for r in p["recursos"]], ["prototipo"])
        self.assertEqual(faltantes.faltantes(p["itens"][1], p["recursos"]), [])

    def test_receita_parar_para_o_projeto(self):
        p = self.projeto(itens=[{**item("v1"), "recursos_necessarios": [{"tipo": "produto"}]}], recursos=[], pedidos=[])
        with mock.patch("app.esteira.regras", return_value={"sem_produto": "parar"}):
            criados, updates = self.tick(p)
        self.assertEqual(criados, [])
        self.assertIn("status = 'parado'", updates[-1][0])
        self.assertIn("sem_produto", updates[-1][1][0])


if __name__ == "__main__":
    unittest.main()

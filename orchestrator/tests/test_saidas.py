"""Fila de saída (saidas.py) e a comunicação curta: comentário gravado antes, enviado em ordem por destino, com reenvio
e descarte registrado; confirmação depois do Planner dizendo o que vai mudar. Sem banco (db e GitHub são dublês):

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

from app import github, graph, saidas, tickets

GH = {"kind": "github", "connection_id": 5, "repo": "acme/api", "number": 12}


class FilaFalsa:
    """O pedaço da tabela saidas que enviar_pendentes lê e escreve."""

    def __init__(self, rows):
        self.rows = rows

    def q(self, sql, *args):
        s = " ".join(sql.split())
        if s.startswith("SELECT"):
            return [dict(r) for r in sorted(self.rows, key=lambda r: (r["chave"], r["id"])) if not r.get("enviada") and not r.get("descartada")]
        r = next(x for x in self.rows if x["id"] == args[-1])
        if "enviada_em = now()" in s:
            r["enviada"] = True
        elif "descartada_em" in s:
            r["descartada"], r["motivo"] = True, args[0]
        else:
            r["tentativas"], r["vez"] = args[0], False
        return []


def row(i, chave="a", tentativas=0, vez=True):
    return {"id": i, "job_id": 7, "destino": {**GH, "n": i}, "chave": chave, "texto": f"m{i}", "tentativas": tentativas, "vez": vez}


class Enviar(unittest.TestCase):
    def passada(self, rows, falha=lambda d: None):
        fila, mandadas = FilaFalsa(rows), []

        def mandar(destino, texto):
            e = falha(destino)
            if e:
                raise e
            mandadas.append(texto)
        with mock.patch.object(saidas.db, "q", side_effect=fila.q), mock.patch.object(saidas.db, "event"), \
             mock.patch.object(saidas.db, "log"), mock.patch.object(saidas, "_mandar", side_effect=mandar):
            saidas.enviar_pendentes()
        return mandadas, fila.rows

    def test_em_ordem_por_destino(self):
        mandadas, _ = self.passada([row(2), row(1), row(3, "b")])
        self.assertEqual(mandadas, ["m1", "m2", "m3"])

    def test_falha_segura_as_de_tras_do_mesmo_destino(self):
        erro = lambda d: github.GitHubError("GitHub respondeu 502", 502) if d["n"] == 1 else None
        mandadas, rows = self.passada([row(1), row(2), row(3, "b")], erro)
        self.assertEqual(mandadas, ["m3"])
        self.assertEqual(rows[0]["tentativas"], 1)

    def test_depois_de_tres_falhas_as_de_tras_passam(self):
        mandadas, _ = self.passada([row(1, tentativas=3, vez=False), row(2)])
        self.assertEqual(mandadas, ["m2"])
        mandadas, _ = self.passada([row(1, tentativas=1, vez=False), row(2)])
        self.assertEqual(mandadas, [])

    def test_destino_que_nao_existe_e_descartado(self):
        erro = lambda d: github.GitHubError("GitHub respondeu 404 em POST", 404) if d["n"] == 1 else None
        mandadas, rows = self.passada([row(1), row(2)], erro)
        self.assertTrue(rows[0]["descartada"])
        self.assertIn("não existe mais", rows[0]["motivo"])
        self.assertEqual(mandadas, ["m2"])
        erro = lambda d: github.GitHubError("GitHub respondeu 403: Issue is locked", 403)
        _, rows = self.passada([row(1)], erro)
        self.assertIn("trancada", rows[0]["motivo"])


class Enfileirar(unittest.TestCase):
    def test_teto_de_palavras_e_marca_nos_trackers(self):
        inserts = []
        with mock.patch.object(saidas.db, "one", side_effect=lambda *a: inserts.append(a) or {"id": 1}):
            saidas.enfileirar(7, GH, " ".join(["palavra"] * 150))
            saidas.enfileirar(7, {"kind": "tracker", "source_id": 2, "external_id": "ENG-1"}, "Pronto.")
        self.assertEqual(len(inserts[0][4].split()), 100)
        self.assertTrue(inserts[0][4].endswith("…"))
        self.assertEqual(inserts[0][3], "github:5:acme/api#12")
        self.assertTrue(inserts[1][4].startswith(saidas.MARCA_TRACKER))

    def test_notify_vai_para_a_fila(self):
        with mock.patch.object(tickets.db, "one", return_value={"ticket": {"kind": "github_issues", "external_id": "#12"}, "connection_id": 5, "full_name": "acme/api"}), \
             mock.patch.object(tickets.saidas, "enfileirar") as enf:
            tickets.notify(7, "oi")
        enf.assert_called_once_with(7, GH, "oi")
        cont = {"kind": "github_issues", "external_id": "#12", "continuacao": {"pr": 40}}
        with mock.patch.object(tickets.db, "one", return_value={"ticket": cont, "connection_id": 5, "full_name": "acme/api"}):
            self.assertEqual(tickets.destino(7)["number"], 40)
        with mock.patch.object(tickets.db, "one", return_value={"ticket": {"kind": "projeto"}, "connection_id": 5, "full_name": "acme/api"}):
            self.assertIsNone(tickets.destino(7))


class Confirmacao(unittest.TestCase):
    def test_linha_do_plano(self):
        self.assertEqual(graph.confirmacao_do_plano("**Confirmação:** trocar o texto do botão para \"Entrar\"\n- a.ts:1"), 'trocar o texto do botão para "Entrar"')
        self.assertEqual(graph.confirmacao_do_plano("- a.ts:1\nComplexidade: simples"), "")

    def confirmar(self, ja: bool, ticket: dict, frase: str = ""):
        def one(sql, *a):
            return {"c": ja} if "confirmado" in sql else {"ticket": ticket}
        with mock.patch.object(graph.db, "one", side_effect=one), mock.patch.object(graph.db, "merge_result"), \
             mock.patch.object(graph.tickets, "notify") as notify:
            graph.confirmar({"id": 7, "title": "Arrumar o 404"}, frase)
        return notify

    def test_uma_vez_com_a_frase_ou_o_titulo(self):
        self.assertTrue(self.confirmar(False, {}, "trocar o botão.").call_args.args[1].startswith("Vou fazer: trocar o botão. Acompanhe em"))
        self.assertIn("Vou fazer: Arrumar o 404.", self.confirmar(False, {}).call_args.args[1])
        self.confirmar(True, {}).assert_not_called()
        self.assertIn("atualizar este PR", self.confirmar(False, {"continuacao": {"autor": "victor"}}).call_args.args[1])


if __name__ == "__main__":
    unittest.main()

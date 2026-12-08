"""O item que patina se divide sozinho (esteira nova dividir; DW3, madrugada de 04 para 05/11: o 421 no item 62 e o 423
no item 28 chegaram a 10 e 11 rodadas de correção até o gerente dividir à mão, no vvbuilder-DW3#69). Sem banco: quando
patina, a proposta do Planner e a validação, o backlog novo, a troca no projeto, a aplicação pelo líder, o passo e as
rotas do grafo.

    cd orchestrator && python3 -m unittest tests.test_dividir
"""

import base64
import json
import unittest
from unittest import mock

from app import graph  # noqa: I001 - o graph primeiro: ele importa os grafo_*
from app import grafo, grafo_dividir, projetos, projetos_divisao

# O critério do 62 antes do recorte (9 frases).
CRITERIO_62 = (
    "tests/test_m7_jogo.py com /entrada sobe duas instâncias, A desafia B para o card game do jogo e as duas entram na mesma "
    "partida do jogo, cada uma com o baralho da conta no servidor (itens 44 e 45); cada jogada escolhida numa instância aparece "
    "na outra, no lugar da escolha da CPU, conferida na tela e na RAM das duas; as duas terminam com o resultado decidido e "
    "validado pelo servidor de sessão do item 29, igual nas duas telas. Jogada inválida ou fora de turno é recusada sem quebrar "
    "a partida. Grava evidencias/m7-jogo.json, quadros de cada instância e o GIF em evidencias/midia/m7-cartas.gif, sem bytes "
    "da ROM; documenta em vvpost/docs/itens/62-m7-jogo.md sem endereço de RAM. Prova de gameplay como no AGENTS.md; core fake "
    "não conta. Caminho (decisão do Victor, ADR-011): usa o cliente da recompilação dos itens 25 e 26.")
ITEM = {"id": "62", "titulo": "M7: card game nas duas instâncias", "descricao": "d", "criterio": CRITERIO_62,
        "status": "rodando", "job_id": 421, "tentativas": [{"job_id": 417, "status": "cancelado"}, {"job_id": 419, "status": "gates_failed"}],
        "depende_de": ["29", "60"]}
JOB = {"id": 421, "repo": "d/r", "title": "t", "issue": "Projeto #1, item 62\n\nCritério de pronto: ...", "agent": "opencode",
       "max_fixes": 3}
TICKET = {"kind": "projeto", "projeto": 1, "item": "62", "fase": "execucao"}

# O recorte que o gerente fez à mão, como a proposta do Planner.
PROPOSTA = {"subitens": [
    {"titulo": "M7 (62a): jogada pelo controle nas duas instâncias", "descricao": "a jogada pelo pad, A → B → A",
     "criterio": "A carta é jogada pelo controle real e aparece na outra instância, A → B → A. Fora deste item: pastas e set.",
     "frases": [1, 2, 4, 5, 6, 7, 8, 9], "depende_de": []},
    {"titulo": "M7 (62b): pastas das contas e invocação remota", "descricao": "d",
     "criterio": "A mão do lado 1 tem ids válidos da pasta da outra conta.", "frases": [1], "depende_de": ["a"]},
    {"titulo": "M7 (62c): set apurado pelo servidor", "descricao": "d",
     "criterio": "O resultado do set é igual nas duas telas e ao do servidor.", "frases": [3], "depende_de": ["b"]}]}
RESPOSTA = "O mecanismo da jogada já passa; o que travou é o resultado e as pastas.\n\n```json\n" + json.dumps(PROPOSTA) + "\n```"


def ligada(nomes=("dividir",)):
    return mock.patch.object(grafo_dividir.esteira_nova, "ligada", side_effect=lambda t, n: n in nomes)


class Patinando(unittest.TestCase):
    def motivo(self, fixes, antes=0, sem_rodada=False, item=None, nomes=("dividir",), state=None, custo=(0.0, None), notas=()):
        with ligada(nomes), mock.patch.object(graph, "_ticket", return_value=TICKET), \
             mock.patch.object(grafo_dividir.notas_gerente_mod(), "do_job", return_value=list(notas)), \
             mock.patch("app.regua.item_do_job", return_value=item or ITEM), \
             mock.patch.object(grafo_dividir, "rodadas_anteriores", return_value=antes), \
             mock.patch.object(grafo_dividir, "_custo_do_item", return_value=custo):
            return grafo_dividir.patinando(JOB, {"fixes": fixes, **(state or {})}, sem_rodada)

    def test_o_421_teria_dividido_no_primeiro_fix(self):
        # O 62 vinha de 6 correções (2 no 417, 4 no 419): no gates-1 do 421 (04/11 23:56) já patinava.
        m = self.motivo(1, antes=6)
        self.assertIn("7 rodadas de correção no item (6 nas tentativas anteriores)", m)

    def test_o_423_teria_dividido_no_primeiro_fix(self):
        # O 28 vinha de 3 (1 no 418, 2 no 420): no gates-1 do 423 (05/11 00:44).
        self.assertIsNotNone(self.motivo(1, antes=3))

    def test_item_novo_nao_divide_cedo(self):
        self.assertIsNone(self.motivo(0, antes=9))  # nenhuma rodada neste job ainda
        self.assertIsNone(self.motivo(3))
        self.assertIsNotNone(self.motivo(4))

    def test_correcoes_no_fim_dividem_com_menos(self):
        self.assertIsNone(self.motivo(2, sem_rodada=True))
        self.assertIn("as correções acabaram", self.motivo(3, sem_rodada=True))

    def test_o_mesmo_bloqueio_voltando_entra_no_motivo(self):
        self.assertIn("o mesmo bloqueio voltou", self.motivo(4, state={"assinaturas_fix": ["x", "y", "x"]}))
        self.assertIn("bloqueio diferente", self.motivo(4, state={"assinaturas_fix": ["x", "y", "z"]}))

    def test_custo_muito_acima_da_mediana(self):
        self.assertIn("vezes a mediana", self.motivo(2, custo=(9.0, 1.0)))
        self.assertIsNone(self.motivo(2, custo=(2.0, 1.0)))
        self.assertIsNone(self.motivo(2, custo=(9.0, None)))  # sem itens feitos bastantes

    def test_nao_divide(self):
        self.assertIsNone(self.motivo(9, nomes=()))  # a flag desligada
        self.assertIsNone(self.motivo(9, item={**ITEM, "dividido_de": "62"}))  # o pedaço não se divide de novo
        self.assertIsNone(self.motivo(9, item={**ITEM, "criterio": "Uma frase só"}))
        self.assertIsNone(self.motivo(9, state={"divisoes": 1}))  # uma vez por job

    def test_nota_que_pede_para_nao_dividir(self):
        # DW3, 05/11: a nota 153 ("NÃO divida o 62") já estava no job e o 421 dividiu mesmo assim.
        self.assertIsNone(self.motivo(9, notas=[{"id": 153, "texto": "NÃO divida o 62: faltam só dois pontos"}]))
        self.assertIsNotNone(self.motivo(9, notas=[{"id": 150, "texto": "olhe o set do servidor"}]))
        with mock.patch.object(grafo_dividir.notas_gerente_mod(), "do_job", side_effect=RuntimeError("banco")):
            self.assertEqual(grafo_dividir.nota_contra(421), -1)  # sem ler as notas, não divide

    def test_pedido_curto_da_auditoria_nao_e_patinar(self):
        # DW3, 05/11: a auditoria final do 421 pediu 2 pontos pequenos, que cabiam numa rodada.
        curto = {"gates": {"ok": True}, "critique": {"findings": [
            {"gravidade": "bloqueante", "arquivo": "tests/test_m7_jogo.py", "texto": "o GIF não é gravado", "auditoria": True},
            {"gravidade": "bloqueante", "arquivo": "vvpost/docs/itens/62-m7-jogo.md", "texto": "tem endereço de RAM"}]}}
        self.assertIsNone(self.motivo(9, state=curto))
        longo = {**curto, "critique": {"findings": curto["critique"]["findings"] * 2}}
        self.assertIsNotNone(self.motivo(9, state=longo))
        # O mesmo bloqueio que volta não é pedido curto: patina.
        self.assertIsNotNone(self.motivo(9, state={**curto, "assinaturas_fix": ["x", "x"]}))
        # Com os gates falhando não é pedido do Revisor.
        self.assertIsNotNone(self.motivo(9, state={**curto, "gates": {"ok": False}}))

    def test_conflito_nao_divide(self):
        with ligada(), mock.patch("app.regua.item_do_job", return_value=ITEM):
            self.assertIsNone(grafo_dividir._item(JOB, {**TICKET, "resolver_conflito": {"pr": 1}}))


class Proposta(unittest.TestCase):
    def test_o_recorte_do_gerente_vale(self):
        subs, erros = grafo_dividir.validar(ITEM, grafo_dividir.ler_proposta(RESPOSTA))
        self.assertEqual(erros, [])
        self.assertEqual([(s["id"], s["depende_de"]) for s in subs], [("62", []), ("62b", ["62"]), ("62c", ["62b"])])

    def test_pedaco_sem_dependencia_vem_depois_do_primeiro(self):
        p = json.loads(json.dumps(PROPOSTA))
        p["subitens"][2]["depende_de"] = []
        subs, _ = grafo_dividir.validar(ITEM, p)
        self.assertEqual(subs[2]["depende_de"], ["62"])

    def test_dependencia_pelo_id(self):
        p = json.loads(json.dumps(PROPOSTA))
        p["subitens"][2]["depende_de"] = ["62a", "62b"]
        subs, erros = grafo_dividir.validar(ITEM, p)
        self.assertEqual((erros, subs[2]["depende_de"]), ([], ["62", "62b"]))

    def test_pedaco_que_repete_um_item_do_backlog(self):
        # DW3, 05/11: o 28c repetia o 64, que o recorte à mão já tinha criado.
        backlog = [{"id": "66", "criterio": "Nas duas instâncias, a mão do lado 1 tem ids válidos da pasta da outra conta."}]
        p = json.loads(json.dumps(PROPOSTA))
        p["subitens"][1]["criterio"] = "A mão do lado 1 tem ids válidos da pasta da outra conta, nas duas instâncias."
        self.assertIn("repete o item 66", " ".join(grafo_dividir.validar(ITEM, p, backlog)[1]))

    def test_frase_coberta_por_outro_item(self):
        backlog = [{"id": "66", "criterio": "pastas"}, {"id": "67", "criterio": "set"}]
        p = {"subitens": [PROPOSTA["subitens"][0]], "cobertas": {"3": "67"}}
        subs, erros = grafo_dividir.validar(ITEM, p, backlog)
        self.assertEqual((erros, [s["id"] for s in subs]), ([], ["62"]))  # só reduzir o item vale
        p["cobertas"] = {"3": "99"}
        self.assertIn("99, que não está no backlog", " ".join(grafo_dividir.validar(ITEM, p, backlog)[1]))
        self.assertIn("1 a 4", " ".join(grafo_dividir.validar(ITEM, {"subitens": [], "cobertas": {"3": "67"}}, backlog)[1]))

    def test_o_que_nao_vale(self):
        def erros(muda):
            p = json.loads(json.dumps(PROPOSTA))
            muda(p["subitens"])
            return " | ".join(grafo_dividir.validar(ITEM, p)[1])
        self.assertIn("frases 3", erros(lambda s: s.pop()))
        self.assertIn("não depende de outro subitem", erros(lambda s: s[0].update(depende_de=["b"])))
        self.assertIn("só de um subitem anterior", erros(lambda s: s[1].update(depende_de=["c"])))
        self.assertIn("critério inteiro", erros(lambda s: s[0].update(frases=list(range(1, 10)))))
        self.assertIn("não tem criterio", erros(lambda s: s[1].update(criterio="")))
        self.assertIn("2 a 4", erros(lambda s: s.extend([s[1]] * 3)))
        self.assertIn("não trouxe", " ".join(grafo_dividir.validar(ITEM, grafo_dividir.ler_proposta("sem json"))[1]))


BACKLOG = {"itens": [
    {"id": "60", "titulo": "t", "descricao": "d", "criterio": "c", "depende_de": []},
    {"id": "62", "titulo": "velho", "descricao": "d", "criterio": CRITERIO_62, "depende_de": ["60"], "revisao_humana": True,
     "smoke": {"command": ["python3", "-m", "unittest", "tests.test_m7_jogo.ProvaTest"]}, "auditoria": ["pergunta"], "extra": 1},
    {"id": "63", "titulo": "t", "descricao": "d", "criterio": "c"},
    {"id": "70", "titulo": "t", "descricao": "d", "criterio": "c", "depende_de": ["62", {"qualquer_de": ["62", "63"]}]}]}


def subitens():
    return grafo_dividir.validar(ITEM, PROPOSTA)[0]


class Backlog(unittest.TestCase):
    def test_o_item_fica_com_a_primeira_parte_e_os_outros_vem_logo_depois(self):
        novo = json.loads(projetos_divisao.dividir_backlog(json.dumps(BACKLOG), "62", subitens()))
        ids = [i["id"] for i in novo["itens"]]
        self.assertEqual(ids, ["60", "62", "62b", "62c", "63", "70"])
        it = novo["itens"][1]
        self.assertEqual((it["titulo"], it["depende_de"], it["extra"], it["auditoria"]),
                         ("M7 (62a): jogada pelo controle nas duas instâncias", ["60"], 1, ["pergunta"]))
        b = novo["itens"][2]
        self.assertEqual((b["depende_de"], b["dividido_de"], b["revisao_humana"]), (["62"], "62", True))
        self.assertIn("smoke", b)
        self.assertNotIn("auditoria", b)  # as perguntas são do critério inteiro
        # Quem dependia do 62, pela ordem ou explícito, continua dependendo dele (do mecanismo), como no recorte à mão.
        self.assertEqual(novo["itens"][4]["depende_de"], ["62"])
        self.assertEqual(novo["itens"][5]["depende_de"], ["62", {"qualquer_de": ["62", "63"]}])
        lidos = projetos.ler_backlog(json.dumps(novo), 100)
        self.assertEqual({i["id"]: i.get("dividido_de") for i in lidos}["62c"], "62")

    def test_troca_no_projeto(self):
        texto = projetos_divisao.dividir_backlog(json.dumps(BACKLOG), "62", subitens())
        novos = projetos.ler_backlog(texto, 100)
        p = {"itens": [{**novos[0], "status": "feito"}, {**ITEM, "smoke": {"command": ["velho"]}}, {**novos[4], "status": "pendente"}]}
        lista, pedacos = projetos_divisao.trocar_no_projeto(p, p["itens"][1], novos)
        self.assertEqual([(i["id"], i["status"]) for i in lista], [("60", "feito"), ("62", "rodando"), ("62b", "pendente"),
                                                                    ("62c", "pendente"), ("63", "pendente")])
        self.assertEqual([i["id"] for i in pedacos], ["62b", "62c"])
        self.assertEqual((lista[1]["job_id"], len(lista[1]["tentativas"])), (421, 2))  # o job e as tentativas ficam
        self.assertTrue(lista[1]["criterio"].startswith("A carta é jogada pelo controle real"))
        self.assertEqual(lista[3]["depende_de"], ["62b"])


class Aplicar(unittest.TestCase):
    def rodar(self, estado="pedida", falha=None, revisao=False, pr=None, base=CRITERIO_62, extra_item=None, arquivo=None):
        p = {"id": 1, "repo": "d/r", "max_itens": 4, "esteira_nova": ["dividir"],
             "itens": [{"id": "60", "titulo": "t", "descricao": "d", "criterio": "c", "depende_de": [], "status": "feito",
                        "job_id": 1, "tentativas": []}, {**ITEM, **({"revisao_humana": True} if revisao else {}), **(extra_item or {})}]}
        d = {"estado": estado, "de": "62", "motivo": "7 rodadas", "subitens": subitens(), "criterio_base": base,
             **({"pr": 71} if estado == "em_revisao" else {})}
        job = {"id": 421, "issue": "Projeto #1, item 62\n\nCritério de pronto: velho", "result": {"divisao": d}}
        estado_arquivo = {"texto": json.dumps(arquivo or BACKLOG)}
        chamadas, gravados, merges = [], [], []

        def call(metodo, caminho, token, body=None):
            chamadas.append((metodo, caminho))
            if falha and falha in caminho:
                raise projetos.github.GitHubError("recusado", 422)
            if metodo == "GET" and "/contents/" in caminho:
                return {"content": base64.b64encode(estado_arquivo["texto"].encode()).decode(), "sha": "s1"}
            if "/git/ref/heads/" in caminho:
                return {"object": {"sha": "base"}}
            if metodo == "PUT":
                gravados.append(base64.b64decode(body["content"]).decode())
            return {}

        def juntar(*a, **k):
            merges.append(a)
            estado_arquivo["texto"] = gravados[-1]

        def one(sql, *a):
            if "FROM repos" in sql:
                return {"connection_id": 1, "full_name": "d/r", "default_branch": "main"}
            if "FROM jobs" in sql:
                return job
            return {"id": 421}  # a troca do estado para "aplicando"

        if pr and pr.get("merged"):
            estado_arquivo["texto"] = projetos_divisao.dividir_backlog(json.dumps(BACKLOG), "62", subitens())
        with mock.patch.object(projetos.github, "installation_token", return_value="tk"), \
             mock.patch.object(projetos.github, "call", side_effect=call), \
             mock.patch.object(projetos.github, "open_pull_request", return_value={"number": 71}), \
             mock.patch.object(projetos.github, "merge_pull_request", side_effect=juntar), \
             mock.patch.object(projetos.github, "pull_request", return_value=pr or {}), \
             mock.patch.object(projetos_divisao.esteira_nova, "ligadas", side_effect=lambda pid, item: set(p["esteira_nova"])), \
             mock.patch.object(projetos.db, "one", side_effect=one), mock.patch.object(projetos.db, "q") as q, \
             mock.patch.object(projetos.db, "merge_result") as mr, mock.patch.object(projetos.db, "log") as log:
            projetos_divisao.aplicar(p)
        self.p, self.q, self.mr, self.log, self.gravados, self.merges = p, q, mr, log, gravados, merges
        return p

    def estado(self):
        return self.mr.call_args.args[1]["divisao"]

    def test_abre_o_pr_e_nunca_junta(self):
        # DW3, 05/11: os PRs #71 (item 28) e #73 (item 62) entraram sozinhos e mudaram o critério sem o Victor.
        for revisao in (False, True):
            p = self.rodar(revisao=revisao)
            self.assertEqual(self.merges, [])
            self.assertEqual([i["id"] for i in json.loads(self.gravados[0])["itens"]], ["60", "62", "62b", "62c", "63", "70"])
            self.assertEqual((self.estado()["estado"], self.estado()["pr"]), ("em_revisao", 71))
            self.assertEqual([i["id"] for i in p["itens"]], ["60", "62"])  # o projeto não muda antes de a pessoa juntar

    def test_pessoa_junta_e_vale_o_que_esta_na_principal(self):
        p = self.rodar(estado="em_revisao", pr={"merged": True, "state": "closed"})
        self.assertEqual([i["id"] for i in p["itens"]], ["60", "62", "62b", "62c"])
        self.assertEqual(p["max_itens"], 4)
        self.assertEqual(self.estado()["estado"], "aplicada")
        issue = next(c.args[1] for c in self.q.call_args_list if c.args[0].startswith("UPDATE jobs SET issue"))
        self.assertIn("este job entrega só a primeira parte", issue)
        self.assertIn("62c: M7 (62c): set apurado pelo servidor", issue)
        self.assertIn("dividido em 62, 62b, 62c (PR #71)", str(self.log.call_args))

    def test_pessoa_fecha_o_pr(self):
        p = self.rodar(estado="em_revisao", revisao=True, pr={"merged": False, "state": "closed"})
        self.assertEqual((self.estado()["estado"], len(p["itens"])), ("recusada", 2))

    def test_pr_aberto_segue_esperando(self):
        self.rodar(estado="em_revisao", revisao=True, pr={"merged": False, "state": "open"})
        self.mr.assert_not_called()

    def test_critério_que_mudou_na_principal_nao_vale(self):
        # DW3, 05/11: o 423 recortou o critério de antes do #69.
        p = self.rodar(base="o critério antigo, de antes do recorte à mão")
        self.assertEqual((self.estado()["estado"], self.gravados, len(p["itens"])), ("falhou", [], 2))
        self.assertIn("mudou na principal", self.estado()["erro"])

    def test_id_que_ja_existe_no_backlog_nao_vale(self):
        arquivo = {"itens": [*BACKLOG["itens"], {"id": "62b", "titulo": "t", "descricao": "d", "criterio": "c", "depende_de": []}]}
        self.rodar(arquivo=arquivo)
        self.assertIn("62b já estão no backlog", self.estado()["erro"])

    def test_github_recusa_e_nada_muda(self):
        p = self.rodar(falha="/git/refs")
        self.assertEqual([i["id"] for i in p["itens"]], ["60", "62"])
        self.assertEqual(self.estado()["estado"], "falhou")
        self.assertEqual(self.gravados, [])

    def test_so_a_pedida(self):
        p = self.rodar(estado="abandonada")
        self.assertEqual(len(p["itens"]), 2)
        self.mr.assert_not_called()

    def test_flag_desligada_nem_le(self):
        with mock.patch.object(projetos_divisao.esteira_nova, "ligadas", return_value=set()), \
             mock.patch.object(projetos.db, "one", side_effect=AssertionError("leu")):
            projetos_divisao.aplicar({"id": 1, "itens": [dict(ITEM)], "esteira_nova": []})

    def test_regressao_job_425_dividir_ligado_pelo_nucleo_e_aplicado(self):
        # DW3, 07/11: o núcleo ligou o dividir (o passo rodou), mas o aplicador só olhava o ambiente e as flags do dono,
        # e a proposta ficou "pedida" até ser abandonada.
        with mock.patch.object(projetos_divisao.esteira_nova, "ligadas", return_value={"dividir"}) as lig, \
             mock.patch.object(projetos.db, "one", return_value={"id": 421, "issue": "", "result": {}}):
            projetos_divisao.aplicar({"id": 1, "itens": [dict(ITEM)], "esteira_nova": []})
        lig.assert_called_with(1, ITEM["id"])


class Passo(unittest.TestCase):
    def rodar(self, resposta=RESPOSTA, estados=("aplicada",), gates_ok=False, notas=()):
        st = list(estados)
        state = {"job_id": 421, "fixes": 3, "gates": {"ok": gates_ok, "gates": {}}, "plan": "p",
                 "critique": {"findings": [{"gravidade": "bloqueante", "texto": "x"}]} if gates_ok else {},
                 "assinaturas_fix": ["a", "b", "c"]}

        def one(sql, *a):
            if sql.startswith("SELECT result"):
                return {"result": {"divisao": {"estado": st.pop(0) if len(st) > 1 else st[0]}}}
            return None

        with ligada(), mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph, "_ticket", return_value=TICKET), \
             mock.patch("app.regua.item_do_job", return_value=ITEM), mock.patch.object(grafo_dividir, "rodadas_anteriores", return_value=6), \
             mock.patch.object(graph, "dispatch", return_value={"plan": resposta}) as disp, mock.patch.object(graph.time, "sleep"), \
             mock.patch.object(graph.db, "one", side_effect=one), mock.patch.object(graph.db, "q") as q, \
             mock.patch.object(graph.db, "event") as ev, mock.patch.object(graph.db, "merge_result") as mr, \
             mock.patch.object(grafo_dividir.notas_gerente_mod(), "do_job", return_value=list(notas)):
            out = grafo_dividir.dividir(state)
            rota = grafo_dividir.after_dividir({**state, **out})
        self.disp, self.q, self.ev, self.mr = disp, q, ev, mr
        return out, rota

    def test_dividido_segue_com_a_primeira_parte(self):
        out, rota = self.rodar()
        self.assertEqual((out["divisao_ok"], out["assinaturas_fix"], rota), (True, [], "fix"))
        self.assertEqual(self.disp.call_args.args[1:3], ("dividir", "plan"))
        prompt = self.disp.call_args.args[3]["prompt"]
        self.assertIn("1. tests/test_m7_jogo.py", prompt)
        self.assertIn("as correções acabaram", prompt)
        self.assertEqual(self.mr.call_args.args[1]["divisao"]["estado"], "pedida")
        self.assertIn("GREATEST(max_fixes", self.q.call_args.args[0])

    def test_planner_recusa_e_nota_contra(self):
        out, rota = self.rodar(resposta='Faltam dois pontos.\n\n```json\n{"nao_dividir": "cabe numa rodada"}\n```')
        self.assertEqual((out["divisao_ok"], rota), (False, "gates_failed"))
        self.assertEqual(self.mr.call_args.args[1]["divisao"]["estado"], "recusada_planner")
        # A nota que pede para não dividir vence a proposta, e vai no pedido ao Planner.
        out, _ = self.rodar(notas=[{"id": 153, "autor": "Victor", "texto": "NÃO divida o 62"}])
        self.assertIn("nota 153 (Victor): NÃO divida o 62", self.disp.call_args.args[3]["prompt"])
        self.assertEqual((out["divisao_ok"], self.mr.call_args.args[1]["divisao"]["porque"]),
                         (False, "a nota 153 pede para não dividir o item"))

    def test_com_os_gates_passando_o_revisor_olha_de_novo(self):
        out, rota = self.rodar(gates_ok=True)
        self.assertEqual((out["critique"], rota), ({}, "critique"))

    def test_proposta_invalida_segue_o_caminho_de_sempre(self):
        out, rota = self.rodar(resposta="não sei dividir")
        self.assertEqual((out["divisao_ok"], rota), (False, "gates_failed"))  # 3 de 3 correções: pararia
        self.assertEqual(self.mr.call_args.args[1]["divisao"]["estado"], "invalida")

    def test_o_lider_nao_aplicou(self):
        out, rota = self.rodar(estados=("falhou",))
        self.assertEqual((out["divisao_ok"], rota), (False, "gates_failed"))


class Rotas(unittest.TestCase):
    def test_after_gates_desvia_quando_patina(self):
        job = {**JOB, "max_fixes": 5}
        with mock.patch.object(graph, "job_of", return_value=job), \
             mock.patch.object(grafo_dividir, "patinando", return_value="7 rodadas"), mock.patch.object(graph.db, "event"):
            self.assertEqual(graph.after_gates({"job_id": 421, "fixes": 1, "gates": {"ok": False}}), "dividir")
            self.assertEqual(graph.after_gates({"job_id": 421, "fixes": 5, "gates": {"ok": False}}), "dividir")
        with mock.patch.object(graph, "job_of", return_value=job), mock.patch.object(grafo_dividir, "patinando", return_value=None), \
             mock.patch.object(graph.db, "event"):
            self.assertEqual(graph.after_gates({"job_id": 421, "fixes": 1, "gates": {"ok": False}}), "fix")

    def test_desenho_so_com_a_flag(self):
        item = {"kind": "projeto", "projeto": 1, "item": "62"}
        base = {"ticket": item, "flags": set(), "vvcloud": False, "revisor_paralelo": False}
        nos = [n["id"] for n in grafo.resolver({**base, "flags": {"dividir"}})["nos"]]
        self.assertIn("dividir", nos)
        self.assertNotIn("dividir", [n["id"] for n in grafo.resolver(base)["nos"]])


if __name__ == "__main__":
    unittest.main()

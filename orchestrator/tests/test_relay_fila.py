"""A fila do relay no orquestrador (relay_fila.py): o kit publica e atende pelo portão, o chat pega, pede ações e entrega.

As regras sem banco (o db.q e o db.one de mentira) rodam sempre; o caminho inteiro no Postgres, com VVBUILDER_TEST_DB:

    cd orchestrator && python3 -m unittest tests.test_relay_fila
"""

import asyncio
import os
import unittest
from unittest import mock

from app import relay_fila as fila

DB = os.environ.get("VVBUILDER_TEST_DB")


class Regras(unittest.TestCase):
    def test_espera_fica_no_teto(self):
        self.assertEqual(fila._espera(None), fila.ESPERA_PADRAO_S)
        self.assertEqual(fila._espera(90), fila.ESPERA_MAX_S)
        self.assertEqual(fila._espera(-3), 0)
        self.assertEqual(fila._espera("x"), fila.ESPERA_PADRAO_S)
        self.assertEqual(fila._espera("2.5"), 2.5)

    def test_publicar_nova(self):
        with mock.patch.object(fila.db, "q") as q, mock.patch.object(fila.db, "one", return_value={"id": "s1"}) as one:
            self.assertEqual(fila.publicar(7, "s1", "Faça X.", "api", ["vvpost"], "code"), {"id": "s1"})
        args = one.call_args.args
        self.assertIn("INSERT INTO relay_tarefas", args[0])
        self.assertEqual(args[1:5], ("s1", 7, "code", "Faça X."))
        self.assertIn("DELETE FROM relay_tarefas", q.call_args.args[0])  # a faxina das fechadas antigas

    def test_id_de_outro_job_nao_e_continuado(self):
        with mock.patch.object(fila.db, "q"), mock.patch.object(fila.db, "one", side_effect=[None, {"id": "s1", "job_id": 8, "estado": "entregue", "passo": "code"}]):
            with self.assertRaises(fila.Erro) as e:
                fila.publicar(7, "s1", "x", "api", [], "code")
        self.assertEqual(e.exception.status, 409)

    def test_id_invalido(self):
        with self.assertRaises(fila.Erro) as e:
            fila.publicar(7, "../x", "x", "api", [], None)
        self.assertEqual(e.exception.status, 400)

    def test_republicar_aberta_no_mesmo_passo_nao_muda(self):
        existente = {"id": "s1", "job_id": 7, "estado": "em_andamento", "passo": "code"}
        with mock.patch.object(fila.db, "q") as q, mock.patch.object(fila.db, "one", side_effect=[None, existente]):
            fila.publicar(7, "s1", "x", "api", [], "code")
        self.assertEqual(len(q.call_args_list), 1)  # só a faxina

    def test_entregue_volta_como_continuacao(self):
        for estado, passo in (("entregue", "fix-1"), ("desistiu", "fix-1"), ("encerrada", "code"), ("em_andamento", "fix-1")):
            existente = {"id": "s1", "job_id": 7, "estado": estado, "passo": "code"}
            with mock.patch.object(fila.db, "q") as q, mock.patch.object(fila.db, "one", side_effect=[None, existente]):
                fila.publicar(7, "s1", "Agora o fix.", "api", [], passo)
            sql, *args = q.call_args.args
            self.assertIn("estado = 'esperando'", sql, estado)
            self.assertEqual(args[:2], ["\n\n--- continuação ---\nAgora o fix.", passo])
            self.assertIn("o passo recomeçou", q.call_args_list[1].args[0])  # as ações sem resposta do turno antigo

    def test_kit_de_outro_job_recebe_404(self):
        with mock.patch.object(fila.db, "one", return_value={"id": "s1", "job_id": 8, "estado": "esperando"}):
            with self.assertRaises(fila.Erro) as e:
                asyncio.run(fila.proxima_acao(7, "s1", 0))
        self.assertEqual(e.exception.status, 404)

    def test_sem_acao_volta_none_no_prazo(self):
        respostas = [{"id": "s1", "job_id": 7, "estado": "esperando"}]
        with mock.patch.object(fila.db, "one", side_effect=lambda *a: respostas.pop(0) if respostas else None), mock.patch.object(fila, "INTERVALO_S", 0.01):
            self.assertIsNone(asyncio.run(fila.proxima_acao(7, "s1", 0.02)))

    def test_acao_entregue_ao_kit(self):
        acao = {"id": "a1", "tipo": "ler", "args": {"caminho": "x"}}
        with mock.patch.object(fila.db, "one", side_effect=[{"id": "s1", "job_id": 7, "estado": "em_andamento"}, acao]) as one:
            self.assertEqual(asyncio.run(fila.proxima_acao(7, "s1", 5)), acao)
        self.assertIn("FOR UPDATE SKIP LOCKED", one.call_args.args[0])

    def test_tipo_desconhecido(self):
        with self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.acao("tk", None, "apagar_tudo", {}))
        self.assertEqual(e.exception.status, 400)

    def test_acao_sem_token_ou_com_token_de_tarefa_fechada(self):
        with self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.acao(None, None, "ler", {"caminho": "x"}))
        self.assertEqual((e.exception.status, e.exception.codigo), (403, "RELAY_TOKEN"))
        for linha in ({"id": "s1", "estado": "entregue"}, None):
            with mock.patch.object(fila.db, "one", return_value=linha), self.assertRaises(fila.Erro) as e:
                asyncio.run(fila.acao("tk", None, "ler", {"caminho": "x"}))
            self.assertEqual(e.exception.corpo()["codigo"], "RELAY_TOKEN")
        # O tarefa_id que vem tem que ser o do token.
        with mock.patch.object(fila.db, "one", return_value={"id": "s1", "estado": "em_andamento"}), self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.acao("tk", "s2", "ler", {"caminho": "x"}))
        self.assertEqual(e.exception.status, 403)
        # O banco só vê o sha256 do token.
        with mock.patch.object(fila.db, "one", return_value=None) as one, self.assertRaises(fila.Erro):
            fila.etapa("segredo")
        self.assertEqual(one.call_args.args[1], fila._sha("segredo"))
        self.assertNotIn("segredo", str(one.call_args))

    def test_estado_conta_e_marca_o_largado(self):
        abertas = [{"id": "a", "estado": "esperando", "parado_s": 10.0, "rodando": False},
                   {"id": "b", "estado": "em_andamento", "parado_s": 16 * 60.0, "rodando": False},
                   {"id": "c", "estado": "em_andamento", "parado_s": 20 * 60.0, "rodando": True},
                   {"id": "d", "estado": "em_andamento", "parado_s": 60.0, "rodando": False}]
        with mock.patch.object(fila.db, "q", side_effect=[[], abertas]), mock.patch.object(fila.db, "one", return_value={"s": 90.0}):
            e = fila.estado()
        self.assertEqual(e["esperando"], 1)
        self.assertEqual(e["ultima_atividade_ha_min"], 1.5)
        self.assertEqual([(t["tarefa_id"], t["largado"], t["acao_rodando"]) for t in e["em_andamento"]],
                         [("b", True, False), ("c", False, True), ("d", False, False)])
        self.assertEqual(e["em_andamento"][0]["parado_ha_min"], 16.0)

    def test_estado_sem_nada(self):
        with mock.patch.object(fila.db, "q", side_effect=[[], []]), mock.patch.object(fila.db, "one", return_value={"s": None}):
            self.assertEqual(fila.estado(), {"esperando": 0, "em_andamento": [], "ultima_atividade_ha_min": None})

    def test_passo_morto_sai_da_fila(self):
        with mock.patch.object(fila.db, "q") as q:
            fila.encerrar_mortas()
        sql = q.call_args.args[0]
        self.assertIn("k.status IN ('queued', 'running')", sql)
        self.assertIn("r.passo IS NOT NULL", sql)

    def test_proxima_vazia_diz_se_terminou(self):
        with mock.patch.object(fila.db, "q"), mock.patch.object(fila.db, "one", side_effect=[None, {"abertas": False, "parada": True}]):
            self.assertEqual(asyncio.run(fila.proxima(0)), {"vazia": True, "terminou": True})
        with mock.patch.object(fila.db, "q"), mock.patch.object(fila.db, "one", side_effect=[None, {"abertas": True, "parada": True}]):
            self.assertEqual(asyncio.run(fila.proxima(0)), {"vazia": True, "terminou": False})
        with mock.patch.object(fila.db, "q"), mock.patch.object(fila.db, "one", return_value={"id": "s2", "repo": "api"}) as one:
            self.assertEqual(asyncio.run(fila.proxima(0, exceto="s1")), {"tarefa_id": "s2", "repo": "api"})
        self.assertEqual(one.call_args.args[1], "s1")


ANDAMENTO = {"id": "s1", "job_id": 7, "repo": "api", "passo": "plan", "estado": "em_andamento", "etapa": "plan", "ferramentas": None}


class TokenEPapel(unittest.TestCase):
    def test_pegar_devolve_token_papel_e_grava_so_o_sha(self):
        tarefa = {"id": "s1", "repo": "api", "job_id": 7, "passo": "critique-1", "prompt": "Revise.", "mcps": ["vvpost"]}
        passo = {"step": "critique", "ferramentas": {"permitir": ["leitura"], "bloquear": ["install_plugins"]}, "do_revisor": None}
        with mock.patch.object(fila.db, "q") as q, mock.patch.object(fila.db, "one", side_effect=[tarefa, passo]), \
             mock.patch.object(fila.db, "j", side_effect=lambda v: v):
            r = fila.pegar("s1")
        self.assertEqual((r["id"], r["papel"], r["formato_entrega"]), ("s1", "Revisor", {"resultado": "json"}))
        self.assertGreaterEqual(len(r["token"]), 32)
        self.assertNotIn("escrever", r["acoes"]["relay"])
        self.assertEqual(r["acoes"]["ferramentas_do_passo"], {"permitir": ["leitura"], "bloquear": ["install_plugins"]})
        self.assertIn("`resultado`", r["instrucoes_papel"])
        self.assertIn("resumo_md", r["modelo_resposta"])
        sql, sha, etapa, regra, tid = q.call_args.args
        self.assertIn("token_sha", sql)
        self.assertEqual((sha, etapa, tid), (fila._sha(r["token"]), "critique", "s1"))
        self.assertEqual(regra, passo["ferramentas"])

    def test_o_revisor_em_paralelo_usa_a_regra_do_pedido_dele(self):
        with mock.patch.object(fila.db, "one", return_value={"step": "gates", "ferramentas": None, "do_revisor": {"permitir": None, "bloquear": ["x"]}}):
            self.assertEqual(fila.regra_do_passo(7, "gates-1"), ("critique", {"permitir": None, "bloquear": ["x"]}))
        self.assertEqual(fila.regra_do_passo(7, None), (None, None))

    def test_plan_recusa_escrever_no_servidor(self):
        with mock.patch.object(fila.db, "one", return_value=ANDAMENTO), mock.patch.object(fila.db, "q") as q, self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.acao("tk", None, "escrever", {"caminho": "x", "conteudo": "y"}))
        corpo = e.exception.corpo()
        self.assertEqual((e.exception.status, corpo["codigo"]), (403, "RELAY_PAPEL"))
        self.assertIn("ler", corpo["permitidas"])
        self.assertNotIn("escrever", corpo["permitidas"])
        q.assert_not_called()  # nada entrou na fila do kit

    def test_mcp_chamar_fora_da_regra(self):
        t = {**ANDAMENTO, "etapa": "code", "ferramentas": {"permitir": ["leitura"], "bloquear": ["get_brand"]}}
        for nome in ("execute_flow", "get_brand"):
            with mock.patch.object(fila.db, "one", return_value=t), mock.patch.object(fila.db, "q"), self.assertRaises(fila.Erro) as e:
                asyncio.run(fila.acao("tk", None, "mcp_chamar", {"servidor": "vvpost", "ferramenta": nome}))
            self.assertEqual(e.exception.corpo()["codigo"], "RELAY_PAPEL")
            self.assertEqual(e.exception.corpo()["ferramentas_do_passo"], t["ferramentas"])
        # O nome em "nome" vale também; a permitida entra na fila.
        with mock.patch.object(fila.db, "one", return_value=t), mock.patch.object(fila.db, "q"), self.assertRaises(fila.Erro):
            asyncio.run(fila.acao("tk", None, "mcp_chamar", {"servidor": "vvpost", "nome": "execute_flow"}))
        respostas = [t, {"id": "a1"}, {"ok": True, "saida": "x", "tipo": "mcp_chamar", "ferramentas": t["ferramentas"]}, {**t, "criada": 0}]
        with mock.patch.object(fila.db, "one", side_effect=lambda *a: respostas.pop(0)) as one, mock.patch.object(fila.db, "q"):
            r = asyncio.run(fila.acao("tk", None, "mcp_chamar", {"servidor": "vvpost", "ferramenta": "get_source"}, 1))
        self.assertTrue(r["pronta"])
        self.assertIn("**Operador:** relay · Coder · **Etapa:** plan · **Job:** #7 (api)", r["resumo_md"])
        self.assertIn("INSERT INTO relay_acoes", one.call_args_list[1].args[0])

    def test_mcp_esquema_fora_da_regra(self):
        t = {**ANDAMENTO, "etapa": "code", "ferramentas": {"permitir": ["leitura"], "bloquear": []}}
        with mock.patch.object(fila.db, "one", return_value=t), mock.patch.object(fila.db, "q"), self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.acao("tk", None, "mcp_esquema", {"servidor": "vvpost", "ferramenta": "execute_flow"}))
        self.assertEqual(e.exception.corpo()["codigo"], "RELAY_PAPEL")

    def test_mcp_chamar_do_kit_pela_regra_do_plugin(self):
        kits = [{"ferramenta": "vv-blender", "plugin": "vvpost-ferramenta-blender", "uso": "render"},
                {"ferramenta": "ffmpeg", "plugin": "vvpost-ferramenta-midia", "uso": "converte"}]
        t = {**ANDAMENTO, "etapa": "code", "ferramentas": {"permitir": ["plugin:vvpost-ferramenta-blender/*"], "bloquear": []}, "kits": kits}
        # O ffmpeg, de um plugin fora da regra, nem entra na fila; o argumento pode vir em JSON em texto.
        for argumentos in ({"ferramenta": "ffmpeg", "argumentos": ["-i", "a.mp4"]}, '{"ferramenta": "ffmpeg"}'):
            with mock.patch.object(fila.db, "one", return_value=t), mock.patch.object(fila.db, "q") as q, self.assertRaises(fila.Erro) as e:
                asyncio.run(fila.acao("tk", None, "mcp_chamar", {"servidor": "kit", "ferramenta": "executar", "argumentos": argumentos}))
            self.assertEqual(e.exception.corpo()["codigo"], "RELAY_PAPEL")
            self.assertIn("ffmpeg", e.exception.corpo()["erro"])
            self.assertEqual([k["ferramenta"] for k in e.exception.corpo()["ferramentas_do_passo"]["kits"]], ["vv-blender"])
        # O vv-blender entra; o ferramentas (a lista) e o esquema do executar também.
        for tipo, args in (("mcp_chamar", {"servidor": "kit", "ferramenta": "executar", "argumentos": {"ferramenta": "vv-blender"}}),
                           ("mcp_chamar", {"servidor": "kit", "ferramenta": "ferramentas"}),
                           ("mcp_esquema", {"servidor": "kit", "ferramenta": "executar"})):
            fila.conferir(t, tipo, args)
        # Sem ferramenta de kit liberada, nem a lista do kit.
        sem = {**t, "ferramentas": {"permitir": ["leitura"], "bloquear": []}}
        with self.assertRaises(fila.Erro):
            fila.conferir(sem, "mcp_chamar", {"servidor": "kit", "ferramenta": "ferramentas"})

    def test_quem_perde_a_corrida_com_o_entregar_leva_403(self):
        # A instrução que põe na fila confere o token e o em_andamento de novo: sem linha, a tarefa já saiu dele.
        with mock.patch.object(fila.db, "one", side_effect=[ANDAMENTO, None]), mock.patch.object(fila.db, "q"), self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.acao("tk", None, "ler", {"caminho": "x"}))
        self.assertEqual((e.exception.status, e.exception.codigo), (403, "RELAY_TOKEN"))
        with mock.patch.object(fila.db, "one", side_effect=[ANDAMENTO, None]), mock.patch.object(fila.db, "q"), self.assertRaises(fila.Erro):
            fila.desistir("tk", None, "x")

    def test_mcp_listar_volta_filtrado(self):
        regra = {"permitir": ["leitura"], "bloquear": []}
        with mock.patch.object(fila.db, "one", return_value={"ok": True, "saida": "## vvpost\n- get_source: lê\n- execute_flow: roda",
                                                            "tipo": "mcp_listar", "ferramentas": regra}):
            r = fila._ler("a1")
        self.assertIn("get_source", r["saida"])
        self.assertNotIn("execute_flow", r["saida"])

    def test_a_imagem_do_ler_passa_do_limite_de_texto_ate_o_dela(self):
        img = "imagem: a.png (9 bytes)\n" + fila.MARCA_IMAGEM + "data:image/png;base64," + "A" * (fila.SAIDA_MAX + 10)
        self.assertEqual(fila._cortar_saida(img), img)
        grande = "imagem: a.png\n" + fila.MARCA_IMAGEM + "A" * fila.IMAGEM_SAIDA_MAX
        self.assertEqual(fila._cortar_saida(grande), "imagem: a.png (a imagem passou do limite da fila e não volta ao chat)")
        self.assertEqual(len(fila._cortar_saida("x" * (fila.SAIDA_MAX + 5))), fila.SAIDA_MAX)

    def test_publicar_guarda_os_kits_do_worker(self):
        kits = [{"ferramenta": "vv-blender", "plugin": "vvpost-ferramenta-blender", "kit": "blender", "uso": "render"}]
        with mock.patch.object(fila.db, "q"), mock.patch.object(fila.db, "one", return_value={"id": "s1"}) as one, \
             mock.patch.object(fila.db, "j", side_effect=lambda v: v):
            fila.publicar(7, "s1", "Faça X.", "api", ["vvpost"], "code", kits)
        self.assertIn("kits", one.call_args.args[0])
        self.assertIn(kits, one.call_args.args)

    def test_entregar_leva_o_resultado_ao_kit(self):
        respostas = [ANDAMENTO, {"id": "a1"}, {"ok": True, "saida": "entregue", "tipo": "entregar", "ferramentas": None}, None]
        with mock.patch.object(fila.db, "one", side_effect=lambda *a: respostas.pop(0)) as one, mock.patch.object(fila.db, "q"), \
             mock.patch.object(fila.db, "j", side_effect=lambda v: v):
            asyncio.run(fila.entregar("tk", None, "Aprovado.", {"veredito": "aprovar", "achados": []}, 1))
        sql, fecha, *_, args = one.call_args_list[1].args
        self.assertIn("estado = 'em_andamento'", sql)
        self.assertEqual(fecha, "entregue")
        # O JSON do passo vai no fim do resumo, depois da marca: o kit 0.3.0 (que só conhece o resumo) também o passa.
        self.assertEqual(args, {"resumo": 'Aprovado.\n\n[resultado do relay]\n{"veredito": "aprovar", "achados": []}'})
        with self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.entregar("tk", None, "x", ["não é objeto"]))
        self.assertEqual(e.exception.status, 400)

    def test_aguardar_depois_de_entregar_so_o_proprio_entregar(self):
        entregue = {"id": "s1", "estado": "entregue"}
        with mock.patch.object(fila.db, "one", side_effect=[entregue, {"tipo": "entregar"}]), mock.patch.object(fila.db, "q"):
            self.assertTrue(fila._tocar("tk", "a1"))
        with mock.patch.object(fila.db, "one", side_effect=[entregue, {"tipo": "ler"}]), self.assertRaises(fila.Erro) as e:
            fila._tocar("tk", "a2")
        self.assertEqual(e.exception.codigo, "RELAY_TOKEN")
        with self.assertRaises(fila.Erro) as e:
            fila._tocar(None, "a1")
        self.assertEqual(e.exception.status, 403)

    def test_etapa_do_token(self):
        acoes = [{"tipo": "ler", "args": {"caminho": "calc.py"}, "estado": "entregue", "ok": True, "segundos": 1.2}]
        with mock.patch.object(fila.db, "one", return_value={**ANDAMENTO, "criada": 0, "na_etapa_s": 125.0, "resumo_modelo": None}), \
             mock.patch.object(fila.db, "q", return_value=acoes):
            e = fila.etapa("tk")
        self.assertEqual((e["tarefa_id"], e["job_id"], e["repo"], e["passo"], e["papel"], e["estado"]),
                         ("s1", 7, "api", "plan", "Planner", "em_andamento"))
        for k in ("instrucoes_papel", "acoes", "formato_entrega"):
            self.assertIn(k, e)
        self.assertEqual(e["modelo_resposta"], fila.relay_resumo.MODELO_RESPOSTA)
        self.assertIn("| 1 | ler | calc.py | ✅ | 1 s |", e["resumo_md"])
        self.assertIn("**Tempo na etapa:** 2 min", e["resumo_md"])

    def test_resumo_no_modelo_do_passo_e_so_as_acoes_do_turno(self):
        linha = {"id": "s1", "passo": "code", "etapa": "code", "job_id": 7, "repo": "api", "criada": "t0", "na_etapa_s": 5,
                 "resumo_modelo": "{papel} em {etapa}: {comandos}"}
        acoes = [{"tipo": "rodar", "args": {"comando": "pytest"}, "estado": "fila", "ok": None, "segundos": 2}]
        with mock.patch.object(fila.db, "one", return_value=linha), mock.patch.object(fila.db, "q", return_value=acoes) as q:
            self.assertEqual(fila.resumo_da_etapa("s1"), "Coder em code: `pytest` ⏳")
        self.assertIn("criada >= %s", q.call_args.args[0])
        self.assertEqual(q.call_args.args[1:], ("s1", "t0"))
        with mock.patch.object(fila.db, "one", return_value=None):
            self.assertEqual(fila.resumo_da_etapa("s9"), "")

    def test_publicar_guarda_o_modelo_do_payload_do_passo(self):
        with mock.patch.object(fila.db, "q"), mock.patch.object(fila.db, "one", return_value={"id": "s1"}) as one:
            fila.publicar(7, "s1", "x", "api", [], "gates-1")
        sql, *args = one.call_args.args
        self.assertIn("payload->'revisor'->>'relay_resumo'", sql)
        self.assertEqual(args[-2:], [7, "gates-1"])

    def test_continuacao_apaga_o_token(self):
        existente = {"id": "s1", "job_id": 7, "estado": "entregue", "passo": "code"}
        with mock.patch.object(fila.db, "q") as q, mock.patch.object(fila.db, "one", side_effect=[None, existente]):
            fila.publicar(7, "s1", "Corrija.", "api", [], "fix-1")
        self.assertIn("token_sha = NULL", q.call_args.args[0])
        self.assertIn("pegada = NULL", q.call_args.args[0])
        self.assertEqual(q.call_args.args[-3:], (7, "fix-1", "s1"))  # o modelo do resumo do passo novo


@unittest.skipUnless(DB, "VVBUILDER_TEST_DB não definido")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from app import db
        if db.DATABASE_URL != DB or db.pool.closed:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            db.DATABASE_URL = DB
            db.pool = ConnectionPool(DB, min_size=1, max_size=5, open=False,
                                     kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
        if db.pool.closed:
            db.pool.open(wait=True)
        with db.pool.connection() as c:
            c.execute("DROP SCHEMA public CASCADE")
            c.execute("CREATE SCHEMA public")
        db.init()
        fila.init()
        from app import relay_modo
        relay_modo.init()
        self.db = db
        db.q("INSERT INTO repos (name) VALUES ('api')")
        self.job = db.one("INSERT INTO jobs (repo, title, issue, agent, status) VALUES ('api', 'T', 'faça', 'acp-relay', 'running') RETURNING id")["id"]
        db.q("INSERT INTO tasks (job_id, key, step, payload, status) VALUES (%s, 'code', 'code', '{}', 'running')", self.job)
        p = mock.patch.object(fila, "INTERVALO_S", 0.05)
        p.start()
        self.addCleanup(p.stop)

    def kit(self, tid, responder):
        """O kit: pega a próxima ação e devolve o resultado."""
        async def rodar():
            acao = await fila.proxima_acao(self.job, tid, 5)
            await asyncio.to_thread(fila.resultado, self.job, tid, acao["id"], True, responder(acao))
            return acao
        return rodar()

    def test_o_caminho_inteiro(self):
        self.assertEqual(fila.publicar(self.job, "s1", "Implemente soma.", "api", ["vvpost"], "code"), {"id": "s1"})
        self.assertEqual(fila.estado()["esperando"], 1)
        t = fila.tarefas()["tarefas"][0]
        self.assertEqual((t["id"], t["job_id"], t["passo"], t["estado"], t["inicio_do_pedido"]), ("s1", self.job, "code", "esperando", "Implemente soma."))
        pega = fila.pegar()
        self.assertEqual((pega["id"], pega["prompt"], pega["mcps"], pega["passo"], pega["papel"]), ("s1", "Implemente soma.", ["vvpost"], "code", "Coder"))
        tk = pega["token"]
        self.assertEqual(fila.etapa(tk)["tarefa_id"], "s1")
        with self.assertRaises(fila.Erro):
            fila.pegar()  # nenhuma esperando
        with self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.acao(None, None, "ler", {"caminho": "calc.py"}, 0))  # sem token
        self.assertEqual(e.exception.codigo, "RELAY_TOKEN")

        async def os_dois():
            return await asyncio.gather(fila.acao(tk, None, "ler", {"caminho": "calc.py"}, 5), self.kit("s1", lambda a: "1\tdef soma"))
        r, acao = asyncio.run(os_dois())
        self.assertEqual((r["pronta"], r["ok"], r["saida"]), (True, True, "1\tdef soma"))
        self.assertEqual((acao["tipo"], acao["args"]), ("ler", {"caminho": "calc.py"}))
        with self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.aguardar(tk, r["acao_id"], 0))  # já entregue
        self.assertEqual(e.exception.status, 404)

        # Sem o kit responder no prazo: a ação fica pendente e o chat aguarda depois.
        r = asyncio.run(fila.acao(tk, "s1", "rodar", {"comando": "make"}, 0.1))
        self.assertFalse(r["pronta"])
        self.assertTrue(fila.estado()["em_andamento"][0]["acao_rodando"])

        async def depois():
            return await asyncio.gather(fila.aguardar(tk, r["acao_id"], 5), self.kit("s1", lambda a: "ok"))
        self.assertEqual(asyncio.run(depois())[0]["saida"], "ok")

        async def entrega():
            return await asyncio.gather(fila.entregar(tk, None, "feito", None, 5), self.kit("s1", lambda a: "entregue"))
        r, acao = asyncio.run(entrega())
        self.assertTrue(r["pronta"])
        self.assertEqual(acao["args"], {"resumo": "feito"})
        with self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.acao(tk, None, "ler", {"caminho": "calc.py"}, 0))  # depois de entregar
        self.assertEqual(e.exception.codigo, "RELAY_TOKEN")
        self.assertEqual(fila.estado()["em_andamento"], [])
        self.assertEqual(asyncio.run(fila.proxima(0, exceto="s1")), {"vazia": True, "terminou": False})

        # O turno seguinte da esteira na mesma sessão: continuação.
        self.db.q("UPDATE tasks SET status = 'done' WHERE job_id = %s", self.job)
        self.db.q("INSERT INTO tasks (job_id, key, step, payload, status) VALUES (%s, 'fix-1', 'fix', '{}', 'running')", self.job)
        fila.publicar(self.job, "s1", "Corrija.", "api", [], "fix-1")
        self.assertEqual(asyncio.run(fila.proxima(0)), {"tarefa_id": "s1", "repo": "api"})
        de_novo = fila.pegar("s1")
        self.assertEqual(de_novo["prompt"], "Implemente soma.\n\n--- continuação ---\nCorrija.")
        self.assertEqual(de_novo["papel"], "Fixer")
        with self.assertRaises(fila.Erro):
            fila.etapa(tk)  # o token do turno anterior não vale
        self.assertEqual(fila.desistir(de_novo["token"], "s1", "impossível"), {"ok": True})
        self.assertEqual(asyncio.run(fila.proxima_acao(self.job, "s1", 1))["tipo"], "desistir")

    def test_kits_do_worker_pela_regra_do_plugin(self):
        self.db.q("UPDATE tasks SET payload = %s WHERE job_id = %s",
                  self.db.j({"ferramentas": {"permitir": ["plugin:vvpost-ferramenta-blender/*", "leitura"], "bloquear": []}}), self.job)
        kits = [{"ferramenta": "vv-blender", "plugin": "vvpost-ferramenta-blender", "kit": "blender", "uso": "render"},
                {"ferramenta": "ffmpeg", "plugin": "vvpost-ferramenta-midia", "kit": "midia", "uso": "converte"}]
        fila.publicar(self.job, "s1", "Renderize.", "api", ["kit"], "code", kits)
        pega = fila.pegar("s1")
        self.assertNotIn("kits", pega)
        self.assertEqual([k["ferramenta"] for k in pega["acoes"]["ferramentas_do_passo"]["kits"]], ["vv-blender"])
        self.assertEqual(fila.etapa(pega["token"])["acoes"]["ferramentas_do_passo"]["kits"][0]["plugin"], "vvpost-ferramenta-blender")
        with self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.acao(pega["token"], None, "mcp_chamar",
                                  {"servidor": "kit", "ferramenta": "executar", "argumentos": {"ferramenta": "ffmpeg"}}, 0))
        self.assertEqual(e.exception.codigo, "RELAY_PAPEL")
        chamada = {"servidor": "kit", "ferramenta": "executar", "argumentos": {"ferramenta": "vv-blender", "argumentos": ["versao"]}}

        async def os_dois():
            return await asyncio.gather(fila.acao(pega["token"], None, "mcp_chamar", chamada, 5), self.kit("s1", lambda a: "saída 0"))
        r, acao = asyncio.run(os_dois())
        self.assertEqual((r["ok"], acao["args"]), (True, chamada))

    def test_papel_e_regra_do_payload_do_passo(self):
        self.db.q("""UPDATE tasks SET key = 'plan', step = 'plan', payload = %s WHERE job_id = %s""",
                  self.db.j({"ferramentas": {"permitir": ["leitura"], "bloquear": []}}), self.job)
        fila.publicar(self.job, "s1", "Planeje.", "api", ["vvpost"], "plan")
        pega = fila.pegar("s1")
        self.assertEqual(pega["papel"], "Planner")
        with self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.acao(pega["token"], None, "escrever", {"caminho": "x", "conteudo": "y"}, 0))
        self.assertEqual(e.exception.codigo, "RELAY_PAPEL")
        with self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.acao(pega["token"], None, "mcp_chamar", {"servidor": "vvpost", "ferramenta": "execute_flow"}, 0))
        self.assertEqual(e.exception.codigo, "RELAY_PAPEL")

        async def listar():
            return await asyncio.gather(fila.acao(pega["token"], None, "mcp_listar", {}, 5),
                                        self.kit("s1", lambda a: "## vvpost\n- get_source: lê\n- execute_flow: roda"))
        r, _ = asyncio.run(listar())
        self.assertIn("get_source", r["saida"])
        self.assertNotIn("execute_flow", r["saida"])

    def test_resumo_md_preenchido_pelo_servidor(self):
        self.db.q("UPDATE tasks SET payload = %s WHERE job_id = %s",
                  self.db.j({"relay_resumo": "{papel} · {etapa} · #{job}\n{linhas}\n{arquivos} | {comandos} | {x}"}), self.job)
        fila.publicar(self.job, "s1", "Implemente.", "api", [], "code")
        pega = fila.pegar("s1")
        tk = pega["token"]
        self.assertIn("modelo_resposta", pega)

        async def escrever():
            return await asyncio.gather(fila.acao(tk, None, "escrever", {"caminho": "a|b.py", "conteudo": "SEGREDO"}, 5),
                                        self.kit("s1", lambda a: "gravado"))
        r, _ = asyncio.run(escrever())
        self.assertIn("| 1 | escrever | a\\|b.py | ✅ |", r["resumo_md"])
        self.assertNotIn("SEGREDO", r["resumo_md"])
        self.assertTrue(r["resumo_md"].startswith(f"Coder · code · #{self.job}\n"))
        self.assertIn("`a|b.py` | nenhum | {x}", r["resumo_md"])
        # A ação que ainda não voltou entra com ⏳, e o aguardar traz o resumo de novo.
        r = asyncio.run(fila.acao(tk, None, "rodar", {"comando": "pytest -q"}, 0))
        self.assertIn("| 2 | rodar | pytest -q | ⏳ |", r["resumo_md"])

        async def depois():
            return await asyncio.gather(fila.aguardar(tk, r["acao_id"], 5), self.kit("s1", lambda a: "1 passed"))
        r, _ = asyncio.run(depois())
        self.assertIn("`pytest -q` ✅", r["resumo_md"])
        self.assertNotIn("1 passed", r["resumo_md"])
        self.assertIn("| 2 | rodar | pytest -q | ✅ |", fila.etapa(tk)["resumo_md"])

        async def entrega():
            return await asyncio.gather(fila.entregar(tk, None, "feito", None, 5), self.kit("s1", lambda a: "entregue"))
        r, _ = asyncio.run(entrega())
        self.assertIn("| 3 | entregar | — | ✅ |", r["resumo_md"])
        # O turno seguinte começa a tabela de novo.
        self.db.q("UPDATE tasks SET status = 'done' WHERE job_id = %s", self.job)
        self.db.q("INSERT INTO tasks (job_id, key, step, payload, status) VALUES (%s, 'fix-1', 'fix', '{}', 'running')", self.job)
        fila.publicar(self.job, "s1", "Corrija.", "api", [], "fix-1")
        e = fila.etapa(fila.pegar("s1")["token"])
        self.assertIn("**Operador:** relay · Fixer · **Etapa:** fix-1", e["resumo_md"])  # o modelo padrão (o fix não tem)
        self.assertIn("**Arquivos tocados:** nenhum", e["resumo_md"])

    def test_passo_que_acabou_nao_aparece(self):
        fila.publicar(self.job, "s1", "x", "api", [], "code")
        self.db.q("UPDATE tasks SET status = 'cancelled' WHERE job_id = %s", self.job)
        self.assertEqual(fila.tarefas(), {"tarefas": []})
        self.assertEqual(fila.estado()["esperando"], 0)
        with self.assertRaises(fila.Erro) as e:
            fila.pegar("s1")
        self.assertEqual(e.exception.status, 409)

    def test_kit_encerra_e_quem_esperava_recebe_a_falha(self):
        fila.publicar(self.job, "s1", "x", "api", [], "code")
        tk = fila.pegar("s1")["token"]
        r = asyncio.run(fila.acao(tk, "s1", "rodar", {"comando": "make"}, 0))
        fila.encerrar(self.job, "s1", "o chat ficou 2 h sem agir")
        with self.assertRaises(fila.Erro) as e:
            asyncio.run(fila.aguardar(tk, r["acao_id"], 1))  # a tarefa encerrada não aceita mais o token
        self.assertEqual(e.exception.codigo, "RELAY_TOKEN")
        r = self.db.one("SELECT ok, saida FROM relay_acoes WHERE id = %s", r["acao_id"])
        self.assertEqual((r["ok"], r["saida"]), (False, "o passo foi encerrado: o chat ficou 2 h sem agir"))
        self.assertEqual(fila.estado()["em_andamento"], [])
        # O kit de outro job não vê a tarefa; o mesmo id publicado por outro job é recusado.
        with self.assertRaises(fila.Erro) as e:
            fila.resultado(self.job + 1, "s1", "x", True, "")
        self.assertEqual(e.exception.status, 404)
        with self.assertRaises(fila.Erro) as e:
            fila.publicar(self.job + 1, "s1", "x", "api", [], "code")
        self.assertEqual(e.exception.status, 409)

    def test_terminou_depois_de_15_min_sem_tarefa_nova(self):
        self.assertEqual(asyncio.run(fila.proxima(0)), {"vazia": True, "terminou": True})
        fila.publicar(self.job, "s1", "x", "api", [], "code")
        tk = fila.pegar("s1")["token"]
        asyncio.run(fila.entregar(tk, "s1", "fim", None, 0))
        self.assertFalse(asyncio.run(fila.proxima(0))["terminou"])
        self.db.q("UPDATE relay_tarefas SET criada = now() - interval '16 minutes'")
        self.assertTrue(asyncio.run(fila.proxima(0))["terminou"])


if __name__ == "__main__":
    unittest.main()

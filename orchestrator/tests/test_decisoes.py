"""O registro das decisões (decisoes.py), a triagem da falha dos gates em sombra (triagem.py) e o invariante de não
repetir o mesmo estado (mesmo_estado.py). Sem banco, as regras; com VVBUILDER_TEST_DB, o registro, o fechamento e a API:

    cd orchestrator && python3 -m unittest tests.test_decisoes
"""

import os
import time
import unittest
from unittest import mock

from app import decisoes, mesmo_estado, projetos, triagem

DB = os.environ.get("VVBUILDER_TEST_DB")


def gates(ok=False, **gs):
    return {"ok": ok, "gates": gs}


def hist(*falhas):
    """gate_history com uma rodada por lista de gates que falharam."""
    return [{"iteration": n, "ok": not f, "gates": {**{g: False for g in f}, "lint": True}} for n, f in enumerate(falhas)]


class Triagem(unittest.TestCase):
    def classe(self, r, h=None):
        return triagem.classificar(r, h or hist(["smoke"]), projetos.POR_TEMPO)

    def test_classes(self):
        casos = {
            "infra": gates(smoke={"ok": False, "output": "OSError: no space left on device"}),
            "parado": gates(smoke={"ok": False, "exitCode": None, "parado": "o smoke ficou 95 s sem progresso (parado_s 90)"}),
            "tempo": gates(tests={"ok": False, "grupos": {"gpu": {"ok": False, "exitCode": -9, "segundos": 1800}}}),
            "nao_alcancado": gates(smoke={"ok": False, "exitCode": 0, "nao_alcancado": ["m7.json: resultado = nao_alcancado"]}),
            "codigo": gates(tests={"ok": False, "exitCode": 1, "output": "AssertionError: esperava 3"}),
        }
        for esperada, r in casos.items():
            with self.subTest(esperada):
                t = self.classe(r)
                self.assertEqual(t["classe"], esperada)
                self.assertEqual(t["sugestao"], triagem.SUGESTAO[esperada])

    def test_grupo_do_teste_aparece_pelo_nome(self):
        t = self.classe(gates(tests={"ok": False, "grupos": {"gpu": {"ok": False, "exitCode": 1}, "rede": {"ok": True}}}))
        self.assertEqual(t["falhos"], ["tests:gpu"])

    def test_mesma_falha_tres_rodadas_pede_replanejar(self):
        r = gates(tests={"ok": False, "exitCode": 1, "output": "x"})
        t = self.classe(r, hist(["tests"], ["tests"], ["tests"]))
        self.assertTrue(t["repetida"])
        self.assertEqual(t["sugestao"], "replanejar")
        self.assertFalse(self.classe(r, hist(["smoke"], ["tests"], ["tests"]))["repetida"])
        # A falha que não é do código continua pedindo medir, repetida ou não.
        parado = gates(smoke={"ok": False, "parado": "sem progresso"})
        self.assertEqual(self.classe(parado, hist(["smoke"], ["smoke"], ["smoke"]))["sugestao"], "medir")

    def test_nota_nova_mantem_o_fix_na_falha_repetida(self):
        na = gates(smoke={"ok": False, "nao_alcancado": True})
        h = hist(["smoke"], ["smoke"], ["smoke"])
        self.assertEqual(triagem.classificar(na, h, projetos.POR_TEMPO)["sugestao"], "replanejar")
        t = triagem.classificar(na, h, projetos.POR_TEMPO, nota_nova=True)
        self.assertEqual((t["sugestao"], t["nota_nova"]), ("fix", True))
        self.assertIn("nota nova do gerente", t["sinais"])

    def test_registra_a_regra_e_a_sombra(self):
        job = {"id": 423, "repo": "dw3", "max_fixes": 3, "ticket": {"kind": "projeto", "projeto": "7"}}
        r = gates(smoke={"ok": False, "parado": "o smoke ficou 95 s sem progresso"})
        with mock.patch.object(decisoes, "registrar", return_value=1) as reg, mock.patch.object(triagem, "_nota_nova", return_value=False):
            triagem.registrar(job, 1, r, hist([], ["smoke"]))
            triagem.registrar(job, 3, r, hist([], ["smoke"]))
        primeira, ultima = reg.call_args_list
        self.assertEqual(primeira.args, ("triagem", "fix"))
        self.assertEqual((primeira.kwargs["regra"], primeira.kwargs["modelo"]), ("fix", "medir"))
        self.assertEqual(primeira.kwargs["contexto"]["classe"], "parado")
        self.assertEqual(primeira.kwargs["task_key"], "gates-1")
        self.assertEqual(primeira.kwargs["projeto"], 7)
        # no teto, a regra de hoje para; a sombra nunca sugere parar (a entrega vale tudo: o grafo diagnostica, teto.py)
        self.assertEqual((ultima.args[1], ultima.kwargs["modelo"]), ("parar", "medir"))

    def test_o_aprendiz_decide_sem_parar_e_o_classificador_fica_na_sombra(self):
        from app import aprendiz
        job = {"id": 423, "repo": "dw3", "max_fixes": 3, "ticket": {}}
        r = gates(smoke={"ok": False, "parado": "o smoke ficou 95 s sem progresso"})
        # O histórico diz que medir resolve e fix não; no aplicado o aprendiz escolhe medir, e parar nunca é opção.
        h = [{"ponto": "triagem", "escolha": e, "recompensa": rec, "repo": "dw3"} for e, rec in
             [("medir", 1.0)] * 30 + [(o, 0.0) for o in ("fix", "corrigir_infra", "replanejar") for _ in range(30)]
             + [("parar", 1.0)] * 40]
        with mock.patch.object(decisoes, "registrar", return_value=9) as reg, mock.patch.object(triagem, "_nota_nova", return_value=False), \
                mock.patch.object(aprendiz, "historico", return_value=h), mock.patch.object(aprendiz, "_degrau", return_value="aplicado"), \
                mock.patch.object(aprendiz, "EXPLORA_APLICADO", 0.0):
            acao, did = triagem.decidir(job, 1, r, hist([], ["smoke"]))
        self.assertEqual((acao, did), ("medir", 9))
        kw = reg.call_args.kwargs
        self.assertEqual(kw["opcoes"], triagem.APRENDIZ)
        self.assertNotIn("parar", kw["opcoes"])
        self.assertEqual((kw["regra"], kw["modelo"], kw["politica"]), ("fix", "medir", "modelo"))
        self.assertEqual(kw["contexto"]["aprendiz"], "medir")
        # Na sombra, a regra de hoje decide (o fix: sem o núcleo, o classificador não age).
        with mock.patch.object(decisoes, "registrar", return_value=9), mock.patch.object(triagem, "_nota_nova", return_value=False), \
                mock.patch.object(aprendiz, "historico", return_value=h), mock.patch.object(aprendiz, "_degrau", return_value="sombra"):
            self.assertEqual(triagem.decidir(job, 1, r, hist([], ["smoke"]))[0], None)
        # No teto o aprendiz não decide: a regra para e o grafo diagnostica.
        with mock.patch.object(decisoes, "registrar", return_value=9) as reg, mock.patch.object(triagem, "_nota_nova", return_value=False), \
                mock.patch.object(aprendiz, "decidir") as dec:
            self.assertEqual(triagem.decidir(job, 3, r, hist([], ["smoke"])), (None, 9))
        dec.assert_not_called()
        self.assertEqual(reg.call_args.args, ("triagem", "parar"))

    def test_a_triagem_sobe_pelo_criterio_de_producao(self):
        # Saiu do SO_GUARDA em 08/11 (sintetico_snips.py): sobe ao aplicado como qualquer ponto.
        from app import aprendiz
        e = {"fechadas": 200, "aprendiz": 0.9, "regra": 0.5, "amostra_efetiva": 100, "erro_padrao": 0.01}
        mudar = mock.Mock()
        self.assertEqual(aprendiz.tick({"aprendiz:triagem": {"degrau": "guarda"}}, mudar, "auto", est={"triagem": e}), 1)
        self.assertEqual(mudar.call_args[0][:2], ("aprendiz:triagem", "aplicado"))
        with mock.patch("app.nucleo_mcp._em_guarda", return_value=[{"alvo": "aprendiz:triagem", "degrau": "aplicado"}]):
            self.assertEqual(aprendiz._degrau("triagem"), "aplicado")
        with mock.patch.object(aprendiz, "SO_GUARDA", frozenset({"triagem"})):  # o freio segue para outro ponto
            mudar.reset_mock()
            self.assertEqual(aprendiz.tick({"aprendiz:triagem": {"degrau": "guarda"}}, mudar, "auto", est={"triagem": e}), 0)
            mudar.assert_not_called()

    def test_nunca_derruba_os_gates(self):
        with mock.patch.object(triagem, "classificar", side_effect=RuntimeError("x")), mock.patch("app.db.log"):
            self.assertIsNone(triagem.registrar({"id": 1, "max_fixes": 2}, 0, gates(), []))


def item(**extra):
    return {"id": "28a", "titulo": "t", "status": "rodando", "job_id": 423, "tentativas": [], **extra}


class MesmoEstado(unittest.TestCase):
    def por_tempo(self, p, it, estado):
        with mock.patch.object(mesmo_estado, "do_item", return_value=estado), mock.patch.object(projetos, "_salvar"), \
             mock.patch.object(projetos, "_largar_passos"), mock.patch.object(projetos.db, "log") as log, \
             mock.patch.object(decisoes, "registrar") as reg:
            projetos._por_tempo(p, it, "gates: o smoke saiu com -9 em 95 s")
        return log, reg

    def test_repete(self):
        t = lambda s, e: {"status": s, "estado": e}  # noqa: E731
        self.assertTrue(mesmo_estado.repete([t("tempo", "a"), t("tempo", "a")]))
        self.assertTrue(mesmo_estado.repete([t("tempo_retomado", "a"), t("tempo", "a")]))
        self.assertFalse(mesmo_estado.repete([t("tempo", "a"), t("tempo", "b")]))
        self.assertFalse(mesmo_estado.repete([t("gates_failed", "a"), t("tempo", "a")]))
        self.assertFalse(mesmo_estado.repete([{"status": "tempo"}, {"status": "tempo"}]))  # sem estado medido, não age
        self.assertFalse(mesmo_estado.repete([t("tempo", "a")]))

    def test_segunda_igual_para_o_item(self):
        it = item(tentativas=[{"job_id": 421, "status": "tempo", "erro": "x", "estado": "abc"}])
        p = {"id": 1, "repo": "dw3", "itens": [it]}
        log, reg = self.por_tempo(p, it, "abc")
        self.assertEqual((it["status"], it["parado_por"], it["mesmo_estado"]), ("parado", "tempo", "abc"))
        self.assertIn("mesmo estado", log.call_args.args[1])
        self.assertEqual(reg.call_args.args, ("repetir", "parar"))
        self.assertEqual((reg.call_args.kwargs["regra"], reg.call_args.kwargs["trilhos"]), ("repetir", ["mesmo_estado"]))

    def test_estado_novo_repete_como_antes(self):
        it = item(tentativas=[{"job_id": 421, "status": "tempo", "erro": "x", "estado": "abc"}])
        p = {"id": 1, "repo": "dw3", "itens": [it]}
        _, reg = self.por_tempo(p, it, "def")
        self.assertEqual(it["status"], "pendente")
        self.assertNotIn("mesmo_estado", it)
        self.assertEqual(reg.call_args.args, ("repetir", "repetir"))
        self.assertEqual(it["tentativas"][-1]["estado"], "def")

    def test_sem_estado_medido_segue_a_regra_de_tempo_max(self):
        tempos = [{"job_id": j, "status": "tempo"} for j in (1, 2)]
        it = item(tentativas=tempos)
        p = {"id": 1, "repo": "dw3", "itens": [it]}
        _, reg = self.por_tempo(p, it, None)
        self.assertEqual((it["status"], it["parado_por"]), ("parado", "tempo"))
        self.assertNotIn("mesmo_estado", it)
        self.assertEqual((reg.call_args.args[1], reg.call_args.kwargs["regra"]), ("parar", "parar"))

    def test_auto_cura_so_devolve_quando_algo_mudou(self):
        it = item(status="parado", parado_por="tempo", parado_em=time.time() - 3600, mesmo_estado="abc",
                  tentativas=[{"job_id": 423, "status": "tempo", "erro": "x", "estado": "abc"}])
        p = {"id": 1, "itens": [it]}
        with mock.patch.object(projetos.esteira_nova, "ligadas", return_value={"auto_cura"}):
            with mock.patch.object(mesmo_estado, "do_item", return_value="abc"):
                self.assertFalse(projetos.curavel(p, it))
            with mock.patch.object(mesmo_estado, "do_item", return_value=None):
                self.assertFalse(projetos.curavel(p, it))
            with mock.patch.object(mesmo_estado, "do_item", return_value="novo"):
                self.assertTrue(projetos.curavel(p, it))
                with mock.patch.object(projetos, "worker_saudavel", return_value="pc"), mock.patch.object(projetos, "_salvar"), \
                     mock.patch.object(projetos.db, "log"):
                    projetos._curar_parados_por_tempo(p)
        self.assertEqual(it["status"], "pendente")
        self.assertNotIn("mesmo_estado", it)


class Fechar(unittest.TestCase):
    def test_triagem(self):
        d = {"contexto": {"rodada": 1, "falharam": ["smoke"]}}
        job = {"status": "running", "result": {"gate_history": hist([], ["smoke"], ["smoke"])}}
        self.assertEqual(decisoes.resultado_triagem(d, job), ({"gates_seguintes": False, "falharam": ["smoke"], "mesma_falha": True}, 0.0))
        job = {"status": "running", "result": {"gate_history": hist([], ["smoke"], [])}}
        self.assertEqual(decisoes.resultado_triagem(d, job)[1], 1.0)
        self.assertIsNone(decisoes.resultado_triagem(d, {"status": "running", "result": {"gate_history": hist([], ["smoke"])}}))
        self.assertEqual(decisoes.resultado_triagem(d, {"status": "gates_failed", "result": {}}), ({"job": "gates_failed"}, 0.0))

    def test_triagem_no_teto_espera_o_job(self):
        d = {"contexto": {"rodada": 1, "falharam": ["smoke"]}}
        res = {"gate_history": hist([], ["smoke"], ["smoke"]), "teto_iteracoes": [2]}  # o teto diagnosticou nos gates 2
        self.assertIsNone(decisoes.resultado_triagem(d, {"status": "running", "result": res}))
        self.assertEqual(decisoes.resultado_triagem(d, {"status": "delivered", "result": res})[1], 0.5)
        self.assertEqual(decisoes.resultado_triagem(d, {"status": "gates_failed", "result": res})[1], 0.0)
        self.assertEqual(decisoes.resultado_triagem(d, {"status": "delivered", "result": {**res, "errada": {}}})[1], 0.0)
        self.assertEqual(decisoes.resultado_triagem(d, {"status": "delivered", "result": {"errada": {}}})[1], 0.0)
        res["teto_iteracoes"] = [3]  # o teto em outra rodada: como antes
        self.assertEqual(decisoes.resultado_triagem(d, {"status": "delivered", "result": res})[1], 0.0)

    def test_repetir(self):
        d = {"item": "28a", "contexto": {"tentativas": 1}}
        self.assertIsNone(decisoes.resultado_repetir(d, [item(tentativas=[{"status": "tempo"}])]))
        self.assertEqual(decisoes.resultado_repetir(d, [item(tentativas=[{"status": "tempo"}, {"status": "tempo", "job_id": 5}])])[1], 0.0)
        self.assertEqual(decisoes.resultado_repetir(d, [item(tentativas=[{"status": "tempo"}, {"status": "gates_failed"}])])[1], 1.0)
        self.assertEqual(decisoes.resultado_repetir(d, [item(status="feito")]), ({"item": "feito"}, 1.0))

    def test_assinatura_sem_numeros(self):
        self.assertEqual(decisoes.assinatura("Sem resposta do worker em 6300 s"), decisoes.assinatura("sem resposta do worker em 12 s"))


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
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
        db.script(decisoes.SCHEMA)
        from app import esteira_nova, notas_gerente, projetos as pj
        notas_gerente.init()
        db.script(pj.SCHEMA)
        self.db, self.esteira_nova = db, esteira_nova

    def job(self, status="running", result=None, ticket=None):
        return self.db.one("INSERT INTO jobs (title, issue, repo, agent, status, result, ticket) VALUES ('t', 'i', 'dw3', 'a', %s, %s, %s) "
                           "RETURNING id", status, self.db.j(result or {}), self.db.j(ticket or {}))["id"]

    def test_registra_fecha_e_resume(self):
        jid = self.job(result={"gate_history": hist([], ["smoke"])})
        did = triagem.registrar({"id": jid, "repo": "dw3", "max_fixes": 2}, 1,
                                gates(smoke={"ok": False, "parado": "sem progresso"}), hist([], ["smoke"]))
        self.assertIsNotNone(did)
        self.assertEqual(decisoes.fechar_abertas(), 0)  # os gates seguintes ainda não rodaram
        self.db.q("UPDATE jobs SET result = %s WHERE id = %s", self.db.j({"gate_history": hist([], ["smoke"], [])}), jid)
        self.assertEqual(decisoes.fechar_abertas(), 1)
        r = decisoes.listar(dias=30, ponto=None, ultimas=5)
        ponto = r["pontos"][0]
        self.assertEqual((ponto["ponto"], ponto["total"], ponto["discordou"], ponto["fechadas"], ponto["recompensa"]),
                         ("triagem", 1, 1, 1, 1.0))
        self.assertEqual(ponto["escolhas"], [{"escolha_regra": "fix", "escolha_modelo": "medir", "n": 1}])
        self.assertEqual(r["ultimas"][0]["resultado"]["gates_seguintes"], True)

    def test_decisao_velha_sem_resultado(self):
        did = decisoes.registrar("triagem", "fix", job_id=None)
        self.db.q("UPDATE decisoes SET criada = now() - interval '30 days' WHERE id = %s", did)
        decisoes.fechar_abertas()
        self.assertEqual(self.db.one("SELECT status FROM decisoes WHERE id = %s", did)["status"], "sem_dado")

    def test_nota_nova_depois_da_rodada_anterior(self):
        jid = self.job()
        self.db.q("INSERT INTO tasks (job_id, key, step, payload, status, finished_at) VALUES (%s, 'gates-1', 'gates', '{}', 'done', now() - interval '1 hour')", jid)
        self.assertFalse(triagem._nota_nova(jid, 2))
        self.db.q("INSERT INTO notas_gerente (job_id, autor, texto) VALUES (%s, 'v', 'medido')", jid)
        self.assertTrue(triagem._nota_nova(jid, 2))
        self.assertFalse(triagem._nota_nova(jid + 1, 2))

    def test_estado_muda_com_nota_e_boot(self):
        p = {"id": 7, "agent": "opencode", "model": "m", "itens": [item()]}
        it = p["itens"][0]
        antes = mesmo_estado.do_item(p, it, "saiu com -9")
        self.assertIsNotNone(antes)
        self.assertEqual(antes, mesmo_estado.do_item(p, it, "saiu com -9"))
        jid = self.job(ticket={"kind": "projeto", "projeto": 7, "item": "28a"})
        self.db.q("INSERT INTO notas_gerente (job_id, autor, texto) VALUES (%s, 'v', 'meça antes')", jid)
        com_nota = mesmo_estado.do_item(p, it, "saiu com -9")
        self.assertNotEqual(antes, com_nota)
        self.db.q("INSERT INTO workers (name, last_seen, info, boot_em) VALUES ('pc', now(), '{}', now())")
        self.assertNotEqual(com_nota, mesmo_estado.do_item(p, it, "saiu com -9"))


if __name__ == "__main__":
    unittest.main()

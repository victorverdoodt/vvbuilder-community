"""O job parado (alerta_parado.py): o orquestrador tenta resolver pelos caminhos que já existem e só chama o dono no caso
extremo. DW3, 27/11: dois jobs ficaram uns 10 h parados porque quem avisava era uma sessão do Claude no PC, e ela caiu.
Sem banco, a detecção e o plano; com VVBUILDER_TEST_DB, as tentativas, a escalada e o aviso sem repetir:

    cd orchestrator && python3 -m unittest tests.test_alerta_parado
"""

import os
import time
import unittest
from unittest import mock

from fastapi import HTTPException

from app import alerta_parado

DB = os.environ.get("VVBUILDER_TEST_DB")
AGORA = 1_800_000_000.0


def job(**campos):
    return {"id": 7, "title": "item 28", "status": "running", "current_step": "fix-3", "espera_por": None, "bloqueantes": 0,
            "ultimo_s": AGORA - 60, "projeto": None, "falha_infra": False, "passo": None, **campos}


class Situacao(unittest.TestCase):
    def tipo(self, **campos):
        s = alerta_parado.situacao(job(**campos), AGORA, 30)
        return s and s[0]

    def test_as_cinco_paradas(self):
        self.assertEqual(self.tipo(status="failed"), "falhou")
        self.assertEqual(self.tipo(status="gates_failed"), "falhou")
        self.assertEqual(self.tipo(status="budget_exceeded"), "teto")
        self.assertEqual(self.tipo(status="paused", espera_por="victor"), "nota")
        self.assertEqual(self.tipo(status="awaiting_approval", bloqueantes=2), "revisao")
        self.assertEqual(self.tipo(ultimo_s=AGORA - 31 * 60), "sem_evento")

    def test_o_que_anda_nao_para(self):
        self.assertIsNone(self.tipo())
        self.assertIsNone(self.tipo(ultimo_s=AGORA - 29 * 60))
        self.assertIsNone(self.tipo(status="awaiting_approval"))
        self.assertIsNone(self.tipo(status="paused"))  # o botão de parar: quem apertou sabe
        self.assertIsNone(self.tipo(status="delivered", espera_por="victor"))
        self.assertIsNone(alerta_parado.situacao(job(ultimo_s=AGORA - 999 * 60), AGORA, 0))  # 0 desliga

    def test_limites_pelas_regras_do_painel(self):
        padrao = {"sem_evento_min": 30.0, "tentativas_max": 2, "espaco_min": 10.0, "worker_espera_min": 5.0, "reinicios_max": 2}
        self.assertEqual(alerta_parado.limites({}), padrao)
        self.assertEqual(alerta_parado.limites({"alerta_sem_evento_min": 45, "alerta_tentativas_max": 0, "alerta_espaco_min": "x",
                                                "alerta_worker_reinicios_max": 3}),
                         {**padrao, "sem_evento_min": 45.0, "tentativas_max": 0, "reinicios_max": 3})


class Plano(unittest.TestCase):
    CTX = {"agora": AGORA, "worker_no_ar": True, "projeto_parado": False, "ultima_s": 0.0, "espaco_s": 600}

    def plano(self, tipo, ctx=None, **campos):
        return alerta_parado.plano(job(**campos), tipo, {**self.CTX, **(ctx or {})})

    def test_o_que_so_o_dono_resolve_escala_na_hora(self):
        self.assertEqual(self.plano("teto", status="budget_exceeded")[0], "escalar")
        self.assertIn("subir o teto", self.plano("teto", status="budget_exceeded")[1])
        self.assertEqual(self.plano("falhou", status="release_failed")[0], "escalar")
        self.assertEqual(self.plano("nota", status="paused", espera={"by": "victor"})[0], "escalar")
        self.assertEqual(self.plano("falhou", {"projeto_parado": True}, status="failed", projeto=3)[0], "escalar")
        self.assertEqual(self.plano("sem_evento", passo="running")[0], "escalar")

    def test_a_cota_do_provedor_e_do_dono(self):
        cota = {"provedor": "anthropic", "passo": "code", "desde": "2026-11-28T12:00:00Z"}
        s = alerta_parado.situacao(job(cota=cota, ultimo_s=AGORA - 90 * 60), AGORA, 30)
        self.assertEqual(s[0], "cota")  # não é "sem evento": o passo espera a cota
        self.assertIn("espera a cota de anthropic", s[1])
        p = self.plano("cota", cota=cota)
        self.assertEqual(p[0], "escalar")
        self.assertIn("recarregar o saldo do provedor anthropic ou colar outra chave em Regras / trocar o modelo", p[1])
        self.assertEqual(self.plano("cota", {"worker_no_ar": False}, cota=cota)[0], "escalar")  # sem escada do worker

    def test_conducao_viva_nao_conduz_de_novo(self):
        p = self.plano("sem_evento", conduzido=True)
        self.assertEqual(p[0], "escalar")
        self.assertIn("conduzir de novo não cabe", p[1])

    def test_as_acoes_por_caso(self):
        self.assertEqual(self.plano("falhou", status="failed"), ("acao", "retomar"))
        self.assertEqual(self.plano("falhou", status="failed", falha_infra=True, projeto=3), ("acao", "retomar"))
        self.assertEqual(self.plano("falhou", status="gates_failed"), ("acao", "gates_de_novo"))
        self.assertEqual(self.plano("revisao", status="awaiting_approval", bloqueantes=1), ("acao", "pedir_mudanca"))
        self.assertEqual(self.plano("sem_evento"), ("acao", "conduzir"))
        vencida = {"by": "o teto de rodadas", "auto": "a nota", "desde": AGORA - 3600}
        self.assertEqual(self.plano("nota", status="paused", espera=vencida), ("acao", "nota_automatica"))

    def test_o_projeto_cuida_da_falha_do_item(self):
        self.assertEqual(self.plano("falhou", status="gates_failed", projeto=3)[0], "resolvido")

    def test_esperar_o_prazo_e_a_fila(self):
        self.assertEqual(self.plano("nota", status="paused", espera={"auto": "a nota", "desde": AGORA - 60})[0], "esperar")
        self.assertEqual(self.plano("sem_evento", {"ultima_s": AGORA - 60}, passo="queued")[0], "esperar")
        self.assertEqual(self.plano("sem_evento", {"ultima_s": AGORA - 3600}, passo="queued")[0], "escalar")

    def test_worker_offline_escala_em_vez_de_agir(self):
        p = self.plano("falhou", {"worker_no_ar": False}, status="failed")
        self.assertEqual(p[0], "escalar")
        self.assertIn("worker offline", p[1])

    def test_pedir_mudanca_nunca_aprova(self):
        from app import api_jobs
        with mock.patch.object(api_jobs, "decide") as decide:
            alerta_parado._pedir_mudanca({"id": 7})
        d = decide.call_args.args[1]
        self.assertEqual((d.approved, d.changes), (False, True))
        self.assertIn("sem mudar testes, gates nem o critério", d.note)

    def test_retomar_e_gates_sem_correcao_a_mais(self):
        from app import api_jobs
        with mock.patch.object(api_jobs, "retomar_automatico") as retry, mock.patch.object(api_jobs, "retomar_nos_gates") as gates:
            alerta_parado._retomar({"id": 7})
            alerta_parado._gates_de_novo({"id": 7})
        retry.assert_called_once_with(7)
        gates.assert_called_once_with(7)


@unittest.skipUnless(DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class NoBanco(unittest.TestCase):
    def setUp(self):
        from app import db, leases, observability, projetos, status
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
        db.script(leases.SCHEMA)
        from app import replicas
        db.script(replicas.SCHEMA)
        db.script(projetos.SCHEMA)
        db.script(observability.SCHEMA)
        db.script(status.SCHEMA)
        db.script(alerta_parado.SCHEMA)
        from app import webhook_espera
        db.script(webhook_espera.SCHEMA)
        from app import recuperacao_worker
        db.script(recuperacao_worker.SCHEMA)
        self.rw = recuperacao_worker
        db.q("UPDATE alertas_job_inicio SET em = now() - interval '1 hour'")
        db.q("INSERT INTO workers (name, last_seen, info) VALUES ('pc', now(), '{}')")
        self.db, self.status = db, status
        p = mock.patch.object(status, "AVISOS_URL", "https://exemplo.invalid/hook")
        p.start()
        self.addCleanup(p.stop)
        e = mock.patch.object(status, "enviar")
        self.enviar = e.start()
        self.addCleanup(e.stop)
        # Nenhuma ação de verdade: cada teste diz o que a ação faz; a que ele não disse falha se for chamada.
        # A escada da recuperação do worker roda de verdade (só mexe no banco).
        self.acoes = {k: mock.Mock(side_effect=AssertionError(f"ação {k} não esperada")) for k in alerta_parado.ACOES
                      if k not in alerta_parado.RECUPERACAO}
        a = mock.patch.dict(alerta_parado.ACOES, self.acoes)
        a.start()
        self.addCleanup(a.stop)
        self.t = time.time()

    def novo(self, status="running", ticket=None, result=None):
        jid = self.db.one("INSERT INTO jobs (title, issue, repo, agent, status, current_step, ticket, result) "
                          "VALUES ('item', 'i', 'dw3', 'a', %s, 'fix-1', %s, %s) RETURNING id",
                          status, self.db.j(ticket) if ticket else None, self.db.j(result or {}))["id"]
        self.db.event(jid, "info", "começou")
        return jid

    def evento_em(self, jid, depois_min):
        self.db.q("INSERT INTO job_events (job_id, kind, text, at) VALUES (%s, 'step', 'pego por pc', to_timestamp(%s))",
                  jid, self.t + depois_min * 60)

    def acao(self, nome, efeito=None):
        m = mock.Mock(side_effect=efeito)
        alerta_parado.ACOES[nome] = self.acoes[nome] = m
        return m

    def volta(self, depois_min=0.0):
        return alerta_parado.vigiar(self.t + depois_min * 60)

    def mandados(self):
        return [c.args[0] for c in self.enviar.call_args_list]

    def episodio(self, jid):
        return self.db.one("SELECT * FROM alertas_job WHERE job_id = %s ORDER BY id DESC LIMIT 1", jid)

    def eventos(self, jid):
        return [e["text"] for e in self.db.q("SELECT text FROM job_events WHERE job_id = %s AND text LIKE %s ORDER BY id",
                                             jid, alerta_parado.PREFIXO + "%")]

    def test_resolve_sozinho_sem_chamar_o_dono(self):
        jid = self.novo("failed")
        retomar = self.acao("retomar", lambda j: (self.db.set_job(j["id"], status="running"), self.evento_em(j["id"], 0)))
        self.assertEqual(self.volta(), [(jid, "falhou")])
        retomar.assert_called_once()
        self.assertEqual(self.episodio(jid)["estado"], "resolvendo")
        self.assertIn("tentativa 1 de 2", self.eventos(jid)[0])
        self.assertEqual(self.volta(1), [(jid, "voltou:falhou")])
        ep = self.episodio(jid)
        self.assertEqual((ep["estado"], ep["fim"]), ("resolvido", "andou"))
        self.assertEqual(self.mandados(), [])  # nem a parada nem a volta chegam ao dono
        self.assertEqual(alerta_parado.listar(), [])

    def test_tentativas_acabam_e_escala_uma_vez_com_o_que_foi_tentado(self):
        jid = self.novo("failed")
        retomar = self.acao("retomar")  # não resolve: o job segue failed
        self.volta()
        self.volta(5)  # dentro do espaço: não tenta de novo
        self.assertEqual(retomar.call_count, 1)
        self.volta(11)
        self.assertEqual(retomar.call_count, 2)
        self.assertEqual(self.mandados(), [])
        self.volta(22)
        self.assertEqual(retomar.call_count, 2)
        self.assertEqual(len(self.mandados()), 1)
        self.assertIn("Tentei: o Retomar do job", self.mandados()[0])
        self.assertIn("Preciso de você: as 2 tentativa(s) automáticas acabaram", self.mandados()[0])
        self.assertEqual(alerta_parado.listar()[0]["estado"], "escalado")
        self.volta(40)
        self.volta(60)
        self.assertEqual((retomar.call_count, len(self.mandados())), (2, 1))  # sem repetir
        self.db.set_job(jid, status="running")
        self.evento_em(jid, 61)
        self.assertEqual(self.volta(61), [(jid, "voltou:falhou")])
        self.assertEqual(len(self.mandados()), 2)
        self.assertIn("voltou a andar", self.mandados()[1])
        self.assertEqual(self.episodio(jid)["estado"], "escalado")

    def test_o_limite_vale_para_o_job_somando_os_episodios(self):
        jid = self.novo("failed")
        self.acao("retomar", lambda j: self.db.set_job(j["id"], status="running"))
        for n in range(2):
            self.volta(n * 12)       # tenta
            self.volta(n * 12 + 1)   # andou: resolvido
            self.db.set_job(jid, status="failed")
        self.volta(25)
        self.assertEqual(self.acoes["retomar"].call_count, 2)
        self.assertEqual(self.episodio(jid)["estado"], "escalado")
        self.assertEqual(len(self.mandados()), 1)

    def test_a_acao_que_deu_erro_nao_se_repete(self):
        jid = self.novo("gates_failed")
        gates = self.acao("gates_de_novo", HTTPException(409, "O job não voltou nos gates"))
        self.volta()
        self.assertIn("deu erro: O job não voltou nos gates", self.eventos(jid)[0])
        self.volta(30)
        gates.assert_called_once()
        self.assertIn("os gates de novo sobre a principal já deu erro", self.mandados()[0])

    def test_teto_escala_na_hora_sem_acao_e_sem_mexer_no_teto(self):
        self.db.q("INSERT INTO settings (key, value) VALUES ('job_budget_usd', '5')")
        pid = self.db.one("""INSERT INTO projetos (repo, objetivo, agent, teto_usd, itens, status)
                             VALUES ('dw3', 'o', 'a', 10, '[]', 'executando') RETURNING id""")["id"]
        jid = self.novo("budget_exceeded", ticket={"kind": "projeto", "projeto": pid, "item": "28"})
        self.volta()
        self.volta(30)
        self.assertEqual(self.episodio(jid)["estado"], "escalado")
        self.assertEqual(len(self.mandados()), 1)
        self.assertIn("nada (a saída é do dono)", self.mandados()[0])
        self.assertIn("subir o teto", self.mandados()[0])
        for m in self.acoes.values():
            m.assert_not_called()
        self.assertEqual(self.db.settings()["job_budget_usd"], 5)
        self.assertEqual(float(self.db.one("SELECT teto_usd FROM projetos WHERE id = %s", pid)["teto_usd"]), 10.0)
        self.assertEqual(self.db.one("SELECT status, max_fixes FROM jobs WHERE id = %s", jid),
                         {"status": "budget_exceeded", "max_fixes": 2})

    # ------------------------------------------------------------ a escada da recuperação do worker

    def worker_caiu(self):
        self.db.q("UPDATE workers SET last_seen = now() - interval '20 minutes'")

    def worker_voltou(self):
        self.db.q("UPDATE workers SET last_seen = now()")

    def recuperacao(self, jid):
        """Os degraus da escada feitos no job, somando os episódios."""
        return [t["acao"] for r in self.db.q("SELECT tentativas FROM alertas_job WHERE job_id = %s ORDER BY id", jid)
                for t in r["tentativas"] if t["acao"] in alerta_parado.RECUPERACAO]

    def test_worker_volta_na_espera_sem_degrau_e_sem_aviso(self):
        self.worker_caiu()
        jid = self.novo("failed")
        retomar = self.acao("retomar", lambda j: (self.db.set_job(j["id"], status="running"), self.evento_em(j["id"], 3)))
        self.volta()
        self.volta(2)  # dentro da espera: nada
        retomar.assert_not_called()
        self.worker_voltou()
        self.volta(3)
        retomar.assert_called_once()
        self.volta(4)
        self.assertEqual(self.episodio(jid)["estado"], "resolvido")
        self.assertEqual(self.recuperacao(jid), [])
        self.assertEqual(self.mandados(), [])

    def test_passo_sem_sinal_nao_volta_para_a_fila_e_o_reinicio_e_a_prova(self):
        """Regra 1 do item 4 (Orca): o silêncio não prova que o agente parou. A escada não devolve o passo; o reinício
        pedido ao vigia local é a prova (o boot do worker devolve os passos dele), e o episódio fecha sem chamar o dono."""
        from app import api_worker, leases
        self.worker_caiu()
        jid = self.novo("running")
        tid = self.db.one("INSERT INTO tasks (job_id, key, step, payload, status, worker, claimed_at, heartbeat_at) "
                          "VALUES (%s, 'fix-1', 'fix', '{}', 'running', 'pc', now() - interval '30 minutes', "
                          "now() - interval '20 minutes') RETURNING id", jid)["id"]
        self.assertEqual([t["id"] for t in leases.expire()], [tid])
        self.assertEqual(self.db.one("SELECT status FROM tasks WHERE id = %s", tid)["status"], "running")  # sem prova, fica
        self.assertEqual(self.volta(), [(jid, "desconhecido")])
        self.volta(6)
        self.assertEqual(self.recuperacao(jid), ["pedir_reinicio"])
        self.assertEqual(self.db.one("SELECT status FROM tasks WHERE id = %s", tid)["status"], "running")
        api_worker.requeue_worker("pc")  # o vigia reiniciou o contêiner: o boot do worker é a prova
        self.worker_voltou()
        t = self.db.one("SELECT status, desconhecido_em, attempts FROM tasks WHERE id = %s", tid)
        self.assertEqual((t["status"], t["desconhecido_em"], t["attempts"]), ("queued", None, 1))
        self.assertEqual(self.volta(7), [(jid, "voltou:desconhecido")])
        self.assertEqual(self.episodio(jid)["estado"], "resolvido")
        self.assertEqual(self.mandados(), [])

    def test_tira_so_a_drenagem_automatica(self):
        jid = self.novo("failed")
        self.db.q("INSERT INTO drenagem (name, autor) VALUES ('pc', 'atualizar.sh')")
        retomar = self.acao("retomar", lambda j: (self.db.set_job(j["id"], status="running"), self.evento_em(j["id"], 7)))
        self.volta()
        self.volta(6)
        self.assertEqual(self.recuperacao(jid), ["liberar_drenagem"])
        self.assertIsNone(self.db.one("SELECT 1 AS x FROM drenagem WHERE name = 'pc'"))
        self.volta(7)
        retomar.assert_called_once()
        self.volta(8)
        self.assertEqual(self.episodio(jid)["estado"], "resolvido")
        self.assertEqual(self.mandados(), [])

    def test_a_drenagem_de_uma_pessoa_fica_e_escala(self):
        jid = self.novo("failed")
        self.db.q("INSERT INTO drenagem (name, autor) VALUES ('pc', 'victor')")
        for m in (0, 6, 17, 28):
            self.volta(m)
        self.assertEqual(self.db.one("SELECT autor FROM drenagem WHERE name = 'pc'")["autor"], "victor")
        self.assertEqual(self.recuperacao(jid), [])  # o worker tem sinal: não há o que reiniciar
        self.assertEqual(self.episodio(jid)["estado"], "escalado")
        self.assertIn("worker offline", self.mandados()[0])
        self.acoes["retomar"].assert_not_called()

    def test_pede_o_reinicio_e_resolve_quando_o_vigia_reinicia(self):
        self.worker_caiu()
        jid = self.novo("failed")
        retomar = self.acao("retomar", lambda j: (self.db.set_job(j["id"], status="running"), self.evento_em(j["id"], 8)))
        self.volta()
        self.volta(6)
        self.assertEqual(self.recuperacao(jid), ["pedir_reinicio"])
        pedido = self.rw.consultar("pc")
        self.assertEqual((pedido["reiniciar"], pedido["pedido"]), (True, 1))
        self.rw.feito("pc", self.rw.Feito(pedido=1, por="vigia-worker"))  # o vigia local reiniciou o contêiner
        self.worker_voltou()
        self.assertFalse(self.rw.consultar("pc")["reiniciar"])
        self.volta(8)
        retomar.assert_called_once()
        self.volta(9)
        self.assertEqual(self.episodio(jid)["estado"], "resolvido")
        self.assertEqual(self.mandados(), [])

    def test_escada_esgotada_chama_o_dono_com_o_que_foi_tentado(self):
        self.worker_caiu()
        jid = self.novo("running")
        self.db.q("UPDATE job_events SET at = now() - interval '45 minutes' WHERE job_id = %s", jid)
        self.db.q("INSERT INTO tasks (job_id, key, step, payload, status, worker, claimed_at) "
                  "VALUES (%s, 'fix-1', 'fix', '{}', 'running', 'pc', now() - interval '30 minutes')", jid)
        for m in (0, 6, 7, 40, 45, 51, 56, 62, 80):
            self.volta(m)
        self.assertEqual(self.recuperacao(jid), ["pedir_reinicio", "pedir_reinicio"])
        self.assertEqual(self.rw.consultar("pc")["pedido"], 2)
        self.assertEqual(self.episodio(jid)["estado"], "escalado")
        self.assertEqual(len(self.mandados()), 1)
        self.assertIn("worker offline", self.mandados()[0])
        self.assertIn("pedir o reinício do contêiner", self.mandados()[0])
        self.assertEqual(self.db.one("SELECT status FROM tasks WHERE job_id = %s", jid)["status"], "running")  # nunca devolvido

    def test_desconhecido_sem_reinicio_pede_a_confirmacao_ao_dono(self):
        self.worker_caiu()
        jid = self.novo("running")
        tid = self.db.one("INSERT INTO tasks (job_id, key, step, payload, status, worker, claimed_at, desconhecido_em) "
                          "VALUES (%s, 'fix-1', 'fix', '{}', 'running', 'pc', now() - interval '30 minutes', now()) RETURNING id",
                          jid)["id"]
        for m in (0, 6, 17, 28, 40):
            self.volta(m)
        self.assertEqual(self.recuperacao(jid), ["pedir_reinicio", "pedir_reinicio"])
        self.assertEqual(self.episodio(jid)["estado"], "escalado")
        self.assertEqual(len(self.mandados()), 1)
        self.assertIn("não há prova de que o agente parou", self.mandados()[0])
        self.assertIn(f"POST /api/tasks/{tid}/parou", self.mandados()[0])
        from app import parada
        self.assertTrue(parada.confirmar_parada(tid, parada.QuemConfirma(por="victor"))["voltou_para_a_fila"])
        self.evento_em(jid, 41)
        self.assertEqual(self.volta(41), [(jid, "voltou:desconhecido")])
        self.assertIn("voltou a andar", self.mandados()[1])

    def test_disjuntor_aberto_escala_sem_retomar(self):
        from app import parada
        jid = self.novo("failed")
        parada.abrir(jid, f"job-{jid}", "code", 3, "infraestrutura: erro no código do worker")
        self.volta()
        self.volta(6)
        self.acoes["retomar"].assert_not_called()
        self.assertEqual(self.episodio(jid)["estado"], "escalado")
        self.assertIn("disjuntor da cadeia", self.mandados()[0])
        self.assertIn("o automático não reabre", self.mandados()[0])

    def test_worker_com_drenagem_fixa_nao_ganha_pedido(self):
        self.worker_caiu()
        self.db.q("INSERT INTO drenagem (name, autor, fixa) VALUES ('pc', 'victor', true)")
        jid = self.novo("failed")
        for m in (0, 6, 17):
            self.volta(m)
        self.assertEqual(self.rw.consultar("pc")["pedido"], 0)
        self.assertEqual(self.episodio(jid)["estado"], "escalado")

    def test_revisao_com_bloqueante_pede_mudanca_e_nao_aprova(self):
        jid = self.novo("awaiting_approval", result={"auditoria": {"findings": [{"gravidade": "bloqueante"}]}})
        pedir = self.acao("pedir_mudanca")
        self.volta()
        pedir.assert_called_once()
        self.assertEqual(self.db.one("SELECT status FROM jobs WHERE id = %s", jid)["status"], "awaiting_approval")
        self.assertEqual(self.mandados(), [])

    def test_nota_pedida_por_pessoa_escala_e_a_da_esteira_entra_depois_do_prazo(self):
        pessoa = self.novo("paused", result={"esperar_nota": {"by": "victor", "desde": self.t}})
        esteira = self.novo("paused", result={"esperar_nota": {"by": "o teto de rodadas", "auto": "use o mapa", "desde": self.t}})
        nota = self.acao("nota_automatica")
        self.volta()
        self.assertEqual(self.episodio(pessoa)["estado"], "escalado")
        self.assertEqual(self.episodio(esteira)["estado"], "resolvendo")
        nota.assert_not_called()
        self.volta(21)
        nota.assert_called_once()
        self.assertEqual(nota.call_args.args[0]["id"], esteira)

    def test_sem_evento_conduz_de_novo_e_escala_se_a_fila_nao_anda(self):
        jid = self.novo("running")
        self.db.q("UPDATE job_events SET at = now() - interval '45 minutes' WHERE job_id = %s", jid)
        conduzir = self.acao("conduzir", lambda j: self.db.q(
            "INSERT INTO tasks (job_id, key, step, payload, status) VALUES (%s, 'fix-1', 'fix', '{}', 'queued')", j["id"]))
        self.assertEqual(self.volta(), [(jid, "sem_evento")])
        conduzir.assert_called_once()
        self.volta(5)  # o evento da própria tentativa não conta como andar, e a fila tem um espaço para andar
        self.assertEqual(self.mandados(), [])
        self.volta(11)
        self.assertIn("nenhuma máquina o pega", self.mandados()[0])
        conduzir.assert_called_once()

    def test_cota_escala_na_hora_sem_tentar_e_fecha_quando_o_passo_volta(self):
        jid = self.novo("running", result={"esperando_cota": {"provedor": "anthropic", "passo": "code",
                                                              "desde": "2026-11-28T12:00:00Z"}})
        self.db.q("UPDATE jobs SET driver = 'orq', driver_seen = now() WHERE id = %s", jid)
        self.db.q("UPDATE job_events SET at = now() - interval '45 minutes' WHERE job_id = %s", jid)
        self.assertEqual(self.volta(), [(jid, "cota")])
        self.assertEqual(self.episodio(jid)["estado"], "escalado")
        self.assertIn("Tentei: nada (a saída é do dono)", self.mandados()[0])
        self.assertIn("recarregar o saldo do provedor anthropic ou colar outra chave em Regras / trocar o modelo",
                      self.mandados()[0])
        self.volta(30)
        self.assertEqual(len(self.mandados()), 1)
        for m in self.acoes.values():
            m.assert_not_called()
        # A cota voltou: o passo roda de novo e a marca sai (grafo_despacho.esperar_cota).
        self.db.q("UPDATE jobs SET result = result - 'esperando_cota' WHERE id = %s", jid)
        self.evento_em(jid, 31)
        self.assertEqual(self.volta(31), [(jid, "voltou:cota")])
        self.assertEqual(len(self.mandados()), 2)
        self.assertIn("saiu de a espera da cota do provedor", self.mandados()[1])

    def test_conducao_viva_nao_e_conduzida_de_novo(self):
        jid = self.novo("running")
        self.db.q("UPDATE jobs SET driver = 'orq', driver_seen = now() WHERE id = %s", jid)
        self.db.q("UPDATE job_events SET at = now() - interval '45 minutes' WHERE job_id = %s", jid)
        self.volta()
        self.acoes["conduzir"].assert_not_called()
        self.assertEqual(self.episodio(jid)["estado"], "escalado")
        self.assertIn("conduzir de novo não cabe", self.mandados()[0])
        self.assertIn("Tentei: nada", self.mandados()[0])

    def test_ja_esta_rodando_nao_conta_como_tentativa(self):
        jid = self.novo("running")
        self.db.q("UPDATE job_events SET at = now() - interval '45 minutes' WHERE job_id = %s", jid)
        corrida = [HTTPException(409, "O job já está rodando."), None]
        conduzir = self.acao("conduzir", lambda j: (_ for _ in ()).throw(corrida.pop(0)) if corrida[0] else None)
        self.volta()  # a condução pegou o job entre a leitura e a ação
        t, = self.episodio(jid)["tentativas"]
        self.assertEqual((t["ok"], t["conta"]), (True, False))
        self.assertEqual(self.mandados(), [])
        self.volta(5)  # o espaço vale
        self.assertEqual(conduzir.call_count, 1)
        self.volta(11)  # conduz de novo: a primeira não foi tentativa, nem erro
        self.assertEqual(conduzir.call_count, 2)
        self.assertIn("tentativa 1 de 2", self.eventos(jid)[-1])
        self.assertEqual(self.mandados(), [])

    def test_sem_evento_com_o_passo_rodando_escala(self):
        jid = self.novo("running")
        self.db.q("UPDATE job_events SET at = now() - interval '45 minutes' WHERE job_id = %s", jid)
        self.db.q("INSERT INTO tasks (job_id, key, step, payload, status) VALUES (%s, 'fix-1', 'fix', '{}', 'running')", jid)
        self.volta()
        self.assertIn("roda com sinal do worker", self.mandados()[0])

    def test_projeto_segue_o_item_e_o_projeto_parado_escala(self):
        pid = self.db.one("""INSERT INTO projetos (repo, objetivo, agent, teto_usd, itens, status)
                             VALUES ('dw3', 'o', 'a', 10, '[]', 'executando') RETURNING id""")["id"]
        jid = self.novo("gates_failed", ticket={"kind": "projeto", "projeto": pid, "item": "28"})
        self.volta()
        self.volta(30)
        self.assertEqual(self.episodio(jid)["estado"], "resolvido")
        self.assertEqual(self.mandados(), [])
        self.db.q("UPDATE projetos SET status = 'parado' WHERE id = %s", pid)
        outro = self.novo("failed", ticket={"kind": "projeto", "projeto": pid, "item": "29"})
        self.volta(31)
        self.assertEqual(self.episodio(outro)["estado"], "escalado")
        self.assertEqual(len(self.mandados()), 1)

    def test_zero_tentativas_escala_direto(self):
        self.db.q("INSERT INTO settings (key, value) VALUES ('alerta_tentativas_max', '0')")
        jid = self.novo("failed")
        self.volta()
        self.assertEqual(self.episodio(jid)["estado"], "escalado")
        self.assertIn("as tentativas automáticas estão desligadas", self.mandados()[0])
        self.acoes["retomar"].assert_not_called()

    def test_a_parada_de_antes_do_alerta_so_fica_gravada(self):
        jid = self.novo("failed")
        self.db.q("UPDATE alertas_job_inicio SET em = now() + interval '1 hour'")
        self.volta()
        self.assertEqual(self.episodio(jid)["estado"], "anterior")
        self.acoes["retomar"].assert_not_called()
        self.assertEqual(self.mandados(), [])

    def test_falha_velha_nao_abre(self):
        jid = self.novo("failed")
        self.db.q("UPDATE jobs SET updated_at = now() - interval '2 days' WHERE id = %s", jid)
        self.assertEqual(self.volta(), [])

    def test_projeto_com_vigia_recebe_a_escalada_nos_avisos(self):
        pid = self.db.one("""INSERT INTO projetos (repo, objetivo, agent, teto_usd, itens, status, esteira_nova)
                             VALUES ('dw3', 'o', 'a', 10, '[]', 'executando', %s) RETURNING id""", self.db.j(["vigia"]))["id"]
        self.novo("budget_exceeded", ticket={"kind": "projeto", "projeto": pid, "item": "28"})
        self.volta()
        self.assertEqual([a["tipo"] for a in self.status.get_avisos(pid)], ["job_parado"])
        self.assertEqual(len(self.mandados()), 1)


if __name__ == "__main__":
    unittest.main()

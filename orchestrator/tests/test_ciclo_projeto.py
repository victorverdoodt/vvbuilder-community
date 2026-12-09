"""O ciclo de vida de um projeto de ponta a ponta: o orquestrador de verdade (Postgres, o grafo com checkpoint, projetos.py,
os leases) com o worker, o agente e o GitHub simulados (ciclo_harness.py). Cada cenário é um defeito que apareceu no
benchmark do Digimon World 3 (DW3) e só se via em produção.

Precisa de um Postgres vazio (o banco é apagado a cada cenário):

    VVBUILDER_TEST_DB=postgresql://vvbuilder:vvbuilder@localhost:5432/vvbuilder python -m unittest tests.test_ciclo_projeto

Sem VVBUILDER_TEST_DB, os cenários são pulados.
"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from unittest import mock

from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import ciclo_harness as h  # noqa: E402

if h.DB:
    from app import api_jobs, api_worker, budget, conducao, db, graph, leases, projetos


def passo(step: str | None = None, key: str | None = None, job: int | None = None, vezes: int | None = None, resultado=None):
    """Uma regra do roteiro: o passo (pelo step, pela chave ou pelo job) devolve `resultado` (um dict, uma exceção ou
    uma função), no máximo `vezes` vezes."""
    cont = {"n": 0}

    def regra(t, _job):
        if step and t["step"] != step or key and t["key"] != key or job and t["job_id"] != job:
            return None
        if vezes is not None and cont["n"] >= vezes:
            return None
        cont["n"] += 1
        return resultado
    return regra


@unittest.skipUnless(h.DB, "defina VVBUILDER_TEST_DB com um Postgres vazio")
class CicloDoProjeto(unittest.TestCase):
    def setUp(self):
        self.m = h.Mundo().subir()

    def tearDown(self):
        self.m.descer()

    def jobs_do_item(self, iid: str) -> list[dict]:
        return db.q("SELECT id, status FROM jobs WHERE ticket->>'item' = %s ORDER BY id", iid)

    # ------------------------------------------------------------ o caminho feliz

    def test_itens_entram_na_ordem_das_dependencias(self):
        pid = self.m.projeto([{"id": "1"}, {"id": "2", "depende_de": ["1"]}])
        self.m.ate(lambda: self.m.p(pid)["status"] == "concluido", msg="o projeto concluir")
        jobs = db.q("SELECT id, ticket->>'item' AS item FROM jobs WHERE ticket->>'fase' = 'execucao' ORDER BY id")
        self.assertEqual([j["item"] for j in jobs], ["1", "2"])
        self.assertTrue(all(pr["merged"] for pr in self.m.prs.values()))

    # ------------------------------------------------------------ passo longo e lease

    def test_passo_longo_com_sinal_nao_volta_para_a_fila(self):
        """O Coder que passa do tempo de parede continua (no worker) e dá sinal: o reaper dos leases não o devolve à fila."""
        solta = threading.Event()

        def demora():
            solta.wait(30)
            return {"summary": "feito depois de continuar por tempo", "continuacoes_tempo": 2}
        self.m.roteiro.append(passo("code", resultado=demora))
        pid = self.m.projeto([{"id": "1"}])
        self.m.ate(lambda: db.one("SELECT 1 FROM tasks WHERE step = 'code' AND status = 'running'"), msg="o Coder começar")
        # O sinal mais velho que um lease seria devolvido; o que chegou agora fica.
        time.sleep(0.3)
        self.assertEqual(leases.expire(), [])
        solta.set()
        self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o item entrar")
        self.assertEqual(sum(1 for _, k in self.m.passos if k == "code"), 1)

    def test_passo_sem_sinal_espera_a_prova_e_roda_de_novo(self):
        from app import parada
        solta = threading.Event()
        self.m.roteiro.append(passo("code", vezes=1, resultado=lambda: solta.wait(30) and None))
        pid = self.m.projeto([{"id": "1"}])
        self.m.ate(lambda: db.one("SELECT 1 FROM tasks WHERE step = 'code' AND status = 'running'"), msg="o Coder começar")
        # O worker some: o sinal fica velho, mas o silêncio não prova que o agente parou (parada.py): o passo fica
        # desconhecido e não volta para a fila. A máquina que volta dizendo que não roda o passo é a prova.
        db.q(f"UPDATE tasks SET heartbeat_at = now() - interval '{leases.LEASE_S + 5} seconds', worker = 'sumiu' WHERE step = 'code'")
        self.assertEqual([t["key"] for t in leases.expire()], ["code"])
        time.sleep(0.5)
        self.assertEqual(db.one("SELECT status FROM tasks WHERE step = 'code'")["status"], "running")
        self.assertEqual(sum(1 for _, k in self.m.passos if k == "code"), 1)
        self.assertEqual(parada.da_maquina("sumiu", None), [])  # worker antigo, sem a lista: nada se prova
        self.assertEqual([t["key"] for t in parada.da_maquina("sumiu", [])], ["code"])
        self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o item entrar")
        solta.set()
        self.assertEqual(sum(1 for _, k in self.m.passos if k == "code"), 2)
        self.assertEqual(len(self.jobs_do_item("1")), 1)

    # ------------------------------------------------------------ conflito no PR

    def test_conflito_no_pr_e_resolvido_sem_replanejar(self):
        self.m.recusar_merge.add(1)  # o primeiro PR não junta: outro item entrou antes na mesma parte
        mock.patch.object(projetos, "RESOLVER_CONFLITO", True).start()
        self.addCleanup(mock.patch.stopall)
        pid = self.m.projeto([{"id": "1"}])
        self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o item entrar depois do conflito")
        jobs = db.q("SELECT id, ticket->>'fase' AS fase, ticket->'resolver_conflito'->>'pr' AS pr FROM jobs WHERE ticket->>'item' = '1' ORDER BY id")
        self.assertEqual([j["fase"] for j in jobs], ["execucao", "conflito"])
        self.assertEqual(jobs[1]["pr"], "1")
        tent = self.m.item(pid, "1")["tentativas"]
        self.assertEqual([t["status"] for t in tent], ["conflito"])
        # A resolução não roda o Planner (o código já está na branch).
        self.assertNotIn((jobs[1]["id"], "plan"), self.m.passos)
        # A métrica: a resolução entrou sem o Coder nem o Fixer (o agente simulado não grava agent_runs).
        self.assertEqual({k: projetos.conflitos(pid)[k] for k in ("resolucoes", "sem_agente")}, {"resolucoes": 1, "sem_agente": 1})
        db.q("INSERT INTO agent_runs (job_id, step, agent, cost_usd) VALUES (%s, 'code', 'opencode', 0.1)", jobs[1]["id"])
        self.assertEqual(projetos.conflitos(pid)["sem_agente"], 0)

    # ------------------------------------------------------------ evidência

    def test_evidencia_que_perde_o_resultado_roda_de_novo(self):
        """job #301: o sandbox saiu sem devolver o resultado (o aviso colado na linha) depois dos gates aprovados."""
        self.m.roteiro.append(passo("evidence", vezes=1, resultado=RuntimeError("o sandbox saiu com 0 sem devolver o resultado")))
        with mock.patch.object(graph, "EVIDENCIA_PAUSA_S", 0):
            pid = self.m.projeto([{"id": "1"}])
            self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o item entrar")
        self.assertEqual([k for _, k in self.m.passos if k.startswith("evidence")], ["evidence", "evidence-e2"])
        self.assertEqual(len(self.jobs_do_item("1")), 1)
        self.assertEqual(self.m.item(pid, "1")["tentativas"], [])

    def test_evidencia_que_nao_volta_para_o_projeto_sem_gastar_tentativa_e_retoma_o_mesmo_job(self):
        quebrado = {"sim": True}
        self.m.roteiro.append(lambda t, _: RuntimeError("o sandbox saiu com 0") if t["step"] == "evidence" and quebrado["sim"] else None)
        with mock.patch.object(graph, "EVIDENCIA_PAUSA_S", 0):
            pid = self.m.projeto([{"id": "1"}])
            self.m.ate(lambda: self.m.p(pid)["status"] == "parado", msg="o projeto parar pela falha do worker")
            i = self.m.item(pid, "1")
            job = i["job_id"]
            self.assertEqual((i["status"], i["tentativas"]), ("rodando", []))
            self.assertIn("worker", self.m.p(pid)["motivo"])
            quebrado["sim"] = False  # o worker foi corrigido
            projetos.retomar(pid, projetos.RetomarInput())
            self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o mesmo job entregar depois de retomar")
        self.assertEqual([j["id"] for j in self.jobs_do_item("1")], [job])
        # O Coder não rodou de novo: o job continuou do checkpoint, na evidência.
        self.assertEqual(sum(1 for j, k in self.m.passos if j == job and k == "code"), 1)

    # ------------------------------------------------------------ cancelado e nada a fazer

    def test_cancelado_volta_para_a_fila_sem_gastar_tentativa(self):
        solta = threading.Event()
        self.m.roteiro.append(passo("code", vezes=1, resultado=lambda: solta.wait(30) and None))
        pid = self.m.projeto([{"id": "1"}])
        self.m.ate(lambda: db.one("SELECT 1 FROM tasks WHERE step = 'code' AND status = 'running'"), msg="o Coder começar")
        primeiro = self.m.item(pid, "1")["job_id"]
        api_jobs.cancel(primeiro, api_jobs.CancelInput(by="teste"))
        solta.set()
        self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o item entrar no segundo job")
        tent = self.m.item(pid, "1")["tentativas"]
        self.assertEqual([(t["job_id"], t["status"]) for t in tent], [(primeiro, "cancelado")])

    def test_nada_a_fazer_espera_outro_item_entrar(self):
        """O Planner do item 2 não vê o que fazer até o item 1 entrar: o 2 espera, sem gastar tentativa e sem ciclo."""
        feito_1 = threading.Event()
        self.m.roteiro.append(lambda t, j: {"plan": "Nada a fazer: o item 1 ainda não entrou"}
                              if t["step"] == "plan" and "item 2" in (j.get("title") or "") and not feito_1.is_set() else None)
        solta_1 = threading.Event()
        self.m.roteiro.append(lambda t, j: (lambda: solta_1.wait(30) and None)
                              if t["step"] == "code" and "item 1" in (j.get("title") or "") else None)
        pid = self.m.projeto([{"id": "1", "depende_de": []}, {"id": "2", "depende_de": []}], paralelo=2)
        self.m.ate(lambda: any(t["status"] == "nada_a_fazer" for t in self.m.item(pid, "2")["tentativas"]), msg="o 2 voltar sem nada a fazer")
        # Enquanto o 1 não entra, o 2 não é despachado de novo.
        for _ in range(10):
            self.m.tick()
        self.assertEqual(len(self.jobs_do_item("2")), 1)
        self.assertEqual(self.m.p(pid)["status"], "executando")
        feito_1.set()
        solta_1.set()
        self.m.ate(lambda: self.m.p(pid)["status"] == "concluido", msg="o projeto concluir")
        self.assertEqual(len(self.jobs_do_item("2")), 2)

    def test_nada_a_fazer_no_ultimo_item_para_o_projeto_com_motivo(self):
        """Sem outro item para entrar, o nada a fazer não fica esperando para sempre: o projeto para e diz por quê."""
        self.m.roteiro.append(passo("plan", resultado={"plan": "Nada a fazer: já está feito"}))
        pid = self.m.projeto([{"id": "1"}])
        self.m.ate(lambda: self.m.p(pid)["status"] != "executando", msg="o projeto sair de executando")
        self.assertEqual(self.m.p(pid)["status"], "parado")
        self.assertIn("1", self.m.p(pid)["motivo"])
        self.assertEqual(len(self.jobs_do_item("1")), 1)

    # ------------------------------------------------------------ backlog relido

    def test_depende_de_novo_no_backlog_vale_antes_do_despacho(self):
        pid = self.m.projeto([{"id": "A", "depende_de": []}, {"id": "B", "depende_de": []}])
        # O plano (ou um item que entrou) mudou o backlog na principal: A agora depende de B.
        self.m.backlog = json.dumps({"itens": [{"id": "A", "titulo": "item A", "descricao": "d", "criterio": "c", "depende_de": ["B"]},
                                               {"id": "B", "titulo": "item B", "descricao": "d", "criterio": "c", "depende_de": []}]})
        self.m.ate(lambda: self.m.p(pid)["status"] == "concluido", msg="o projeto concluir")
        jobs = db.q("SELECT ticket->>'item' AS item FROM jobs WHERE ticket->>'fase' = 'execucao' ORDER BY id")
        self.assertEqual([j["item"] for j in jobs], ["B", "A"])

    # ------------------------------------------------------------ retomada

    def test_retomar_com_item_preso_nao_para_de_novo(self):
        """O projeto parou (teto) com um item rodando cujo job morreu depois: a retomada conta o fim dele."""
        solta = threading.Event()
        self.m.roteiro.append(passo("code", vezes=1, resultado=lambda: solta.wait(30) and RuntimeError("o agente caiu")))
        pid = self.m.projeto([{"id": "1"}])
        self.m.ate(lambda: db.one("SELECT 1 FROM tasks WHERE step = 'code' AND status = 'running'"), msg="o Coder começar")
        db.q("UPDATE projetos SET status = 'parado', motivo = 'teto' WHERE id = %s", pid)
        solta.set()
        self.m.ate(lambda: self.jobs_do_item("1")[0]["status"] == "failed", tick=False, msg="o job falhar com o projeto parado")
        self.assertEqual(self.m.item(pid, "1")["status"], "rodando")
        projetos.retomar(pid, projetos.RetomarInput())
        self.assertEqual(self.m.item(pid, "1")["status"], "pendente")
        self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o item entrar depois de retomar")
        self.assertEqual([t["status"] for t in self.m.item(pid, "1")["tentativas"]], ["failed"])

    def test_retomar_job_de_tentativa_anterior_faz_o_item_adotar(self):
        self.m.roteiro.append(passo("code", vezes=1, resultado=RuntimeError("o agente caiu")))
        solta = threading.Event()
        self.m.roteiro.append(lambda t, j: (lambda: solta.wait(30) and None) if t["step"] == "code" and t["key"] == "code" and
                              len(self.jobs_do_item("1")) == 2 and t["job_id"] == self.jobs_do_item("1")[1]["id"] else None)
        pid = self.m.projeto([{"id": "1"}])
        self.m.ate(lambda: len(self.jobs_do_item("1")) == 2, msg="a segunda tentativa começar")
        anterior, atual = [j["id"] for j in self.jobs_do_item("1")]
        api_jobs.retry(anterior)
        i = self.m.item(pid, "1")
        self.assertEqual(i["job_id"], anterior)
        api_jobs.cancel(atual, api_jobs.CancelInput(by="teste"))
        solta.set()
        self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o job adotado entregar")
        self.assertEqual(len(self.jobs_do_item("1")), 2)  # nenhum job novo
        self.assertEqual([t["status"] for t in self.m.item(pid, "1")["tentativas"]], ["substituido"])

    def test_teto_do_projeto_no_meio_do_job_para_e_retoma_o_mesmo_job(self):
        """O teto parou o job (budget_exceeded) antes do Revisor: o projeto para com o motivo, e o Retomar com o teto
        maior continua o mesmo job. Antes, o projeto ficava "executando" para sempre, sem como subir o teto."""
        def gasta(t, j):
            if t["step"] == "code":
                db.q("INSERT INTO agent_runs (job_id, step, agent, cost_usd) VALUES (%s, 'code', 'claude', 150)", t["job_id"])
            return None
        self.m.roteiro.append(gasta)
        pid = self.m.projeto([{"id": "1"}])
        self.m.ate(lambda: self.m.p(pid)["status"] == "parado", msg="o projeto parar pelo teto")
        job = self.m.item(pid, "1")["job_id"]
        self.assertEqual(db.one("SELECT status FROM jobs WHERE id = %s", job)["status"], "budget_exceeded")
        self.assertIn("teto", self.m.p(pid)["motivo"])
        projetos.retomar(pid, projetos.RetomarInput(teto_usd=1000))
        self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o mesmo job entregar")
        self.assertEqual([j["id"] for j in self.jobs_do_item("1")], [job])
        self.assertEqual(self.m.item(pid, "1")["tentativas"], [])

    def test_teto_de_turnos_para_so_o_item(self):
        """Regressão do DW3 (job 313): o fix de um item parou no teto de turnos e o projeto inteiro parou, com os itens
        que não dependiam dele parados juntos. Agora o item fica parado, os outros seguem, e o Retomar do job o devolve.
        O passo roda de novo com teto maior (teto_turnos.RETOMADAS vezes) antes de parar."""
        from app import teto_turnos
        self.m.roteiro.append(passo("code", vezes=1 + teto_turnos.RETOMADAS, resultado=RuntimeError("limite: o agente chegou a 80 turnos")))
        pid = self.m.projeto([{"id": "1", "depende_de": []}, {"id": "2", "depende_de": []}, {"id": "3", "depende_de": ["1"]}])
        self.m.ate(lambda: self.m.item(pid, "2")["status"] == "feito", msg="o item 2 entrar com o 1 parado")
        self.assertEqual((self.m.p(pid)["status"], self.m.item(pid, "1")["status"], self.m.item(pid, "3")["status"]),
                         ("executando", "parado", "pendente"))
        job = self.m.item(pid, "1")["job_id"]
        self.assertEqual(db.one("SELECT status FROM jobs WHERE id = %s", job)["status"], "budget_exceeded")
        for _ in range(3):
            self.m.tick()
        self.assertEqual(self.m.p(pid)["status"], "executando")  # o 3 espera o 1, sem parar o projeto
        budget.resume(job)
        self.m.ate(lambda: self.m.p(pid)["status"] == "concluido", msg="o projeto concluir depois de retomar o job")
        self.assertEqual([j["id"] for j in self.jobs_do_item("1")], [job])

    def test_regressao_rodada_8_teto_de_turnos_roda_de_novo_sem_parar_o_item(self):
        """Benchmark de 07/11 (rodada 8): o code do MiniMax parou no teto de turnos (23 contra 21) e o caso foi barrado.
        Agora o passo roda de novo com teto maior, a partir do que ficou no repositório, e o item entra."""
        from app import teto_turnos
        self.m.roteiro.append(passo("code", vezes=1, resultado=RuntimeError("limite: 23 turnos, acima do teto de 21 por execução")))
        pid = self.m.projeto([{"id": "1"}])
        self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o item entrar sem parar")
        job = self.m.item(pid, "1")["job_id"]
        self.assertEqual(db.one("SELECT status FROM jobs WHERE id = %s", job)["status"], "delivered")
        self.assertTrue(db.one("SELECT 1 FROM tasks WHERE job_id = %s AND key = 'code-t1' AND status = 'done'", job))
        self.assertEqual([r["fator"] for r in teto_turnos.estado()], [teto_turnos.FATOR_SOBE])

    def test_aviso_do_worker_vira_evento_do_job(self):
        # O vvbuilder.json da principal que não abriu (o oráculo e o preparo desligados) aparece nos eventos do job.
        self.m.roteiro.append(lambda t, j: {**h.resposta_padrao(t), "avisos": ["o vvbuilder.json da principal não abriu (x)"]}
                              if t["step"] == "code" else None)
        pid = self.m.projeto([{"id": "1"}])
        self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o item entrar")
        job = self.m.item(pid, "1")["job_id"]
        ev = db.q("SELECT kind, text FROM job_events WHERE job_id = %s AND position('não abriu' IN text) > 0", job)
        self.assertEqual([(e["kind"], e["text"]) for e in ev], [("error", "code: o vvbuilder.json da principal não abriu (x)")])

    # ------------------------------------------------------------ Revisor em paralelo com os gates

    def test_revisor_em_paralelo_com_os_gates_so_confere_o_visual_depois(self):
        pedidos = []

        def gates(t, _j):
            if t["step"] != "gates":
                return None
            pedidos.append(t["payload"].get("revisor"))
            return {"ok": True, "gates": {"test": {"ok": True}},
                    "revisao": {"veredito": "aprovar", "resumo": "ok", "achados": [], "criterio_provado": True, "arvore": "a" * 40}}
        self.m.roteiro.append(gates)
        self.m.roteiro.append(lambda t, j: {"veredito": "aprovar", "resumo": "", "achados": [], "so_visual": True}
                              if t["step"] == "critique" else None)
        pid = self.m.projeto([{"id": "1"}], revisor_paralelo=True)
        self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o item entrar")
        job = self.m.item(pid, "1")["job_id"]
        keys = [k for j, k in self.m.passos if j == job]
        self.assertIn("critique-visual", keys)
        self.assertNotIn("critique", keys)
        self.assertEqual(pedidos[0]["key"], "critique-paralelo")
        self.assertIn("prompt", pedidos[0])
        visual = db.one("SELECT payload FROM tasks WHERE job_id = %s AND key = 'critique-visual'", job)["payload"]
        self.assertTrue(visual["so_visual"])
        revisoes = db.one("SELECT result FROM jobs WHERE id = %s", job)["result"]["revisoes"]
        self.assertEqual((revisoes[0]["paralelo"], revisoes[0]["criterio_provado"]), (True, True))

    def test_gates_reprovados_descartam_a_revisao_e_o_fixer_recebe_os_bloqueantes(self):
        rodada = {"n": 0}

        def gates(t, _j):
            if t["step"] != "gates":
                return None
            rodada["n"] += 1
            if rodada["n"] == 1:
                return {"ok": False, "gates": {"test": {"ok": False, "output": "1 falhou"}},
                        "revisao": {"descartada": "os gates falharam", "achados": [
                            {"gravidade": "bloqueante", "categoria": "defeito", "arquivo": "src/a.py", "texto": "o clone segue o jogador"}]}}
            return {"ok": True, "gates": {"test": {"ok": True}}, "revisao": {"veredito": "aprovar", "resumo": "", "achados": []}}
        self.m.roteiro.append(gates)
        self.m.roteiro.append(lambda t, j: {"veredito": "aprovar", "resumo": "", "achados": [], "so_visual": True}
                              if t["step"] == "critique" else None)
        pid = self.m.projeto([{"id": "1"}], revisor_paralelo=True)
        self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o item entrar")
        job = self.m.item(pid, "1")["job_id"]
        fix = db.one("SELECT payload FROM tasks WHERE job_id = %s AND key = 'fix-1'", job)["payload"]
        self.assertIn("o clone segue o jogador", fix["failures"])
        self.assertIn("não bloqueia esta rodada", fix["failures"])
        keys = [k for j, k in self.m.passos if j == job]
        self.assertEqual(keys.count("critique-visual"), 1)

    def test_worker_antigo_sem_a_revisao_cai_na_de_depois_da_evidencia(self):
        self.m.roteiro.append(lambda t, j: {"veredito": "aprovar", "resumo": "", "achados": []} if t["step"] == "critique" else None)
        pid = self.m.projeto([{"id": "1"}], revisor_paralelo=True)
        self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o item entrar")
        job = self.m.item(pid, "1")["job_id"]
        keys = [k for j, k in self.m.passos if j == job]
        self.assertIn("critique", keys)
        self.assertNotIn("critique-visual", keys)

    # ------------------------------------------------------------ reinício

    def test_orquestrador_atualizado_no_meio_dos_gates(self):
        """A réplica que conduzia o job cai no meio dos gates; a nova adota o job do checkpoint e espera o mesmo passo."""
        solta = threading.Event()
        self.m.roteiro.append(passo("gates", vezes=1, resultado=lambda: solta.wait(30) and None))
        pid = self.m.projeto([{"id": "1"}])
        self.m.ate(lambda: db.one("SELECT 1 FROM tasks WHERE step = 'gates' AND status = 'running'"), msg="os gates começarem")
        job = self.m.item(pid, "1")["job_id"]
        with mock.patch.object(graph.replicas, "lost", return_value=True):
            self.m.ate(lambda: job not in conducao.running, tick=False, msg="o condutor antigo largar o job")
        db.q("UPDATE jobs SET driver = NULL WHERE id = %s", job)
        # O worker também reiniciou: o passo que rodava nele volta para a fila (POST /api/worker/boot).
        api_worker.requeue_worker("falso")
        conducao.adopt(db.q("SELECT id, agent, ticket FROM jobs WHERE id = %s", job))
        solta.set()
        self.m.ate(lambda: self.m.item(pid, "1")["status"] == "feito", msg="o item entrar")
        keys = [k for j, k in self.m.passos if j == job]
        self.assertEqual(keys.count("code"), 1)
        self.assertEqual(keys.count("gates-0"), 2)
        self.assertEqual(len(self.jobs_do_item("1")), 1)


if __name__ == "__main__":
    unittest.main()

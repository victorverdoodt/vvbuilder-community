"""A esteira ao vivo (ao_vivo.esteira): a situação de cada nó, o nó ativo e o caminho, a partir dos passos e do job.
Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import importlib.util
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import ao_vivo

_spec = importlib.util.spec_from_file_location("ao_vivo_tui", Path(__file__).parents[2] / "scripts" / "ao-vivo.py")
tui = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tui)


def task(key, status="done", result=None):
    return {"key": key, "status": status, "result": result, "worker": "w1", "created_at": None, "claimed_at": None, "finished_at": None}


def job(status="running", step=None, score=None, result=None):
    return {"id": 1, "status": status, "current_step": step, "score": score, "max_fixes": 2, "result": result or {}}


def nos(e):
    return {n["id"]: n["status"] for n in e["nos"]}


class Esteira(unittest.TestCase):
    def test_chave_do_passo_vira_no(self):
        self.assertEqual([ao_vivo.no_da_chave(k) for k in ("gates-2", "fix-1", "critique-1-r2", "evidence-1", "docs-production", "analyze", None)],
                         ["gates", "fix", "critique", "evidence", "production", None, None])

    def test_auditoria_rodando_depois_do_revisor(self):
        # DW3, 05/11 (job 421): a critique-7 aprovou e a auditoria-7 rodava, mas o painel deixava a "Auditoria da prova"
        # pendente (auditoria-N não virava nó) e não tinha nó ativo.
        grafo = {"nos": [{"id": "auditoria", "nome": "Auditoria da prova", "tipo": "passo"}]}
        tarefas = [task("plan"), task("code"), task("gates-6"), task("evidence-6"), task("critique-6", result={"veredito": "mudar"}),
                   task("auditoria-6"), task("fix-7"), task("gates-7"), task("evidence-7"), task("critique-7"), task("critique-7-visual"),
                   task("auditoria-7", "running")]
        e = ao_vivo.esteira(job(step="auditoria-7"), tarefas, grafo)
        s = nos(e)
        self.assertEqual((s["critique"], s["auditoria"], e["ativo"]), ("ok", "rodando", "auditoria"))
        self.assertEqual(e["trilha"][-2:], ["critique", "auditoria"])
        aud = next(n for n in e["nos"] if n["id"] == "auditoria")
        self.assertEqual((aud["chave"], aud["rodadas"]), ("auditoria-7", 2))
        # Sem o nó no grafo do job, a chave não desenha nada.
        self.assertNotIn("auditoria", nos(ao_vivo.esteira(job(step="auditoria-7"), tarefas)))

    def test_fixer_conta_o_replanejamento_e_nao_a_continuacao(self):
        # DW3, 05/11 (job 421, max_fixes 11): o fix-5-c2 (continuação depois da cota) não é rodada nova, e o replan-1
        # refaz uma correção além do limite: "12 de 12", não "12 de 11".
        chaves = [f"fix-{i}" for i in range(1, 12)] + ["fix-5-c2", "replan-1", "fix-12"]
        tarefas = [task("plan"), task("code"), *[task(k) for k in chaves], task("gates-12")]
        e = ao_vivo.esteira({**job(step="gates-12"), "max_fixes": 11}, tarefas, {"nos": [{"id": "replan", "nome": "Replanejar"}]})
        self.assertEqual(next(n for n in e["nos"] if n["id"] == "fix")["detalhe"], "12 de 12")

    def test_rodada_externa_tem_um_no_so(self):
        externo = {"ticket": {"kind": "externo"}}
        e = ao_vivo.esteira({**job(step="external"), **externo}, [task("external", "running")])
        self.assertEqual((nos(e), e["ativo"], e["trilha"]), ({"external": "rodando"}, "external", ["external"]))
        e = ao_vivo.esteira({**job(step="external"), **externo}, [])
        self.assertEqual(nos(e), {"external": "fila"})
        e = ao_vivo.esteira({**job("delivered", result={"externo": {"exit_code": 0, "custo_usd": 1.5}}), **externo}, [task("external")])
        self.assertEqual((nos(e), e["ativo"], e["nos"][0]["detalhe"]), ({"external": "ok"}, None, "saiu com 0, US$ 1.50"))
        e = ao_vivo.esteira({**job("failed"), **externo}, [task("external", "failed")])
        self.assertEqual(nos(e), {"external": "falhou"})

    def test_gates_reprovados_e_o_fixer_rodando(self):
        e = ao_vivo.esteira(job(step="fix-1"), [task("plan"), task("code"), task("gates-0", result={"ok": False}), task("fix-1", "running")])
        self.assertEqual(e["ativo"], "fix")
        self.assertEqual(e["trilha"], ["plan", "code", "gates", "fix"])
        s = nos(e)
        self.assertEqual((s["gates"], s["fix"], s["evidence"]), ("falhou", "rodando", "pendente"))

    def test_volta_aos_gates_conta_a_rodada(self):
        e = ao_vivo.esteira(job(step="gates-1"), [task("plan"), task("code"), task("gates-0", result={"ok": False}), task("fix-1"),
                                                  task("gates-1", "queued")])
        self.assertEqual(e["trilha"][-3:], ["gates", "fix", "gates"])
        gates = next(n for n in e["nos"] if n["id"] == "gates")
        self.assertEqual((gates["status"], gates["detalhe"]), ("fila", "rodada 1"))

    def test_aguardando_a_revisao_com_score(self):
        e = ao_vivo.esteira(job("awaiting_approval", "review", 87, {"critique": {"findings": [], "verdict": "aprova"}}),
                            [task("plan"), task("code"), task("gates-0", result={"ok": True}), task("evidence"), task("critique")])
        self.assertEqual(e["ativo"], "review")
        self.assertEqual(e["trilha"][-3:], ["critique", "score", "review"])
        s = nos(e)
        self.assertEqual((s["score"], s["review"], s["deliver"]), ("ok", "aguardando", "pendente"))

    def test_plano_pulado_e_revisor_desligado(self):
        e = ao_vivo.esteira(job(step="gates-0", result={"plan": "", "critique": {"skipped": "off"}}), [task("code"), task("gates-0", "running")])
        s = nos(e)
        self.assertEqual((s["plan"], s["critique"]), ("pulado", "pulado"))

    def test_job_que_falhou_marca_o_passo(self):
        e = ao_vivo.esteira(job("failed", "code"), [task("plan"), task("code", "running")])
        self.assertIsNone(e["ativo"])
        self.assertEqual(nos(e)["code"], "falhou")

    def test_em_producao(self):
        r = {"delivery": {"pr_number": 12}, "release": {"production": {"request": 3}}}
        e = ao_vivo.esteira(job("released", None, 90, r), [task("plan"), task("code"), task("gates-0", result={"ok": True}), task("evidence"),
                                                          task("critique"), task("deliver"), task("release")])
        s = nos(e)
        self.assertTrue(all(v in ("ok",) for k, v in s.items() if k != "fix"))
        self.assertEqual(s["fix"], "pendente")
        self.assertEqual(e["trilha"][-4:], ["review", "deliver", "release", "production"])

    def test_tempo_de_cada_etapa_soma_as_rodadas(self):
        t0 = datetime(2026, 10, 30, 12, tzinfo=timezone.utc)
        m = lambda s: t0 + timedelta(seconds=s)
        def feito(key, a, b, result=None):
            return {**task(key, result=result), "created_at": m(a - 5), "claimed_at": m(a), "finished_at": m(b)}
        tasks = [feito("plan", 0, 40), feito("code", 40, 160), feito("gates-0", 160, 220, {"ok": False}), feito("fix-1", 220, 300),
                 feito("gates-1", 300, 330, {"ok": True}), feito("evidence", 330, 335), feito("critique", 335, 395)]
        e = ao_vivo.esteira(job("awaiting_approval", "review", 90), tasks)
        n = {x["id"]: x for x in e["nos"]}
        self.assertEqual((n["plan"]["duracao_s"], n["gates"]["duracao_s"], n["fix"]["duracao_s"]), (40, 90, 80))
        self.assertIsNone(n["score"]["duracao_s"])
        # A revisão espera desde o fim do Revisor.
        self.assertEqual(n["review"]["inicio"], m(395))


class Terminal(unittest.TestCase):
    """O quadro do scripts/ao-vivo.py: a mesma esteira, em pé, com o laço do Fixer ao lado dos gates."""

    def test_fixer_rodando_ao_lado_dos_gates(self):
        e = ao_vivo.esteira(job(step="fix-1"), [task("plan"), task("code"), task("gates-0", result={"ok": False}), task("fix-1", "running")])
        estado = {"fluxo": {"job": {"id": 7, "title": "Bug", "repo": "r", "agent": "auto", "status": "running"}, **e, "ultima_linha": {"text": "→ Bash npm test"}},
                  "frota": {"workers": ["w1"], "rodando": 1, "fila": 0, "replicas": 1}}
        tela = [re.sub(r"\x1b\[[0-9;]*m", "", x) for x in tui.quadro(estado, [], 0.35, 100)]
        gates = next(x for x in tela if "Gates" in x)
        self.assertIn("Fixer", gates)
        self.assertIn("▶", gates)
        self.assertTrue(any("→ Bash npm test" in x for x in tela))
        self.assertIn("workers [1]", tela[-1])

    def test_sem_job(self):
        tela = tui.quadro(None, [], 0, 80, conectado=False)
        self.assertIn("nenhum job ainda", tela[0])
        self.assertIn("reconectando", tela[0])


if __name__ == "__main__":
    unittest.main()


class Organizacao(unittest.TestCase):
    """O bloco da auto-organização no retrato (ao_vivo.organizacao): gargalo, condutor e autoajuste."""

    def test_monta_o_gargalo_o_condutor_e_o_ciclo(self):
        perfil = {"gargalo": {"tipo": "fila", "passo": "gates", "horas": 5.2, "porque": "gates esperou"}}
        decisao = {"passo": "gates", "regulador": "autoajuste", "status": "agiu", "efeito": None, "acao": {"motivo": "condutância 0.7"}}
        conds = [{"passo": "gates", "regulador": "autoajuste", "media": 0.7, "n": 3}, {"passo": "code", "regulador": "vagas", "media": 0.4, "n": 1}]
        ciclo = {"id": 9, "status": "running", "modo": "observar", "base_run": 30, "decisao": None}
        props = [{"id": 1, "superficie": "plano", "delta": "nunca", "status": "running", "auditoria": {"alvo": "gates:test"}, "resultado": None, "run_id": 31},
                 {"id": 2, "superficie": "max_fixes", "delta": 3, "status": "recusada", "auditoria": {}, "run_id": 32,
                  "resultado": {"motivo": "perdeu acerto em prova", "delta": {"treino": 1, "prova": -1}}}]
        runs = {30: {"status": "running", "feitas": 4, "total": 18}, 31: {"status": "running", "feitas": 2, "total": 18}}
        o = ao_vivo.organizacao(perfil, decisao, conds, ciclo, props, runs, "base")
        self.assertEqual(o["gargalo"]["passo"], "gates")
        self.assertEqual([c["regulador"] for c in o["condutor"]["condutancia"]], ["autoajuste"])
        self.assertEqual(o["autoajuste"]["base"], {"run": 30, "status": "running", "feitas": 4, "total": 18})
        self.assertEqual(o["autoajuste"]["propostas"][0]["rodada"]["feitas"], 2)
        self.assertEqual(o["autoajuste"]["propostas"][1]["delta_acertos"], {"treino": 1, "prova": -1})
        self.assertEqual(o["braco"], "base")

    def test_sem_nada_gravado(self):
        o = ao_vivo.organizacao(None, None, [], None, [], {}, None)
        self.assertEqual((o["gargalo"], o["condutor"], o["autoajuste"]), (None, None, None))

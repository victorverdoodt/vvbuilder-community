"""O autoajuste da esteira (autoajuste.py): a assinatura das falhas, os grupos, a divisão treino e prova, a regra de
aceitação do Self-Harness, a mescla das aceitas e o ciclo com o db trocado por dublês:

    cd orchestrator && python3 -m unittest discover tests
"""

import os
import unittest
from unittest import mock

from fastapi import HTTPException

from app import autoajuste as a


def job(status, hist=None, critique=None, id=1, repo="r", passo=None):
    result = {}
    if hist is not None:
        result["gate_history"] = [{"iteration": i, "ok": all(g.values()), "gates": g} for i, g in enumerate(hist)]
    if critique is not None:
        result["critique"] = critique
    return {"id": id, "title": f"job {id}", "repo": repo, "status": status, "result": result, "passo": passo}


class Assinatura(unittest.TestCase):
    def test_entregue_nao_e_falha(self):
        self.assertIsNone(a.assinatura(job("delivered")))
        self.assertIsNone(a.assinatura(job("cancelled")))

    def test_gate_que_a_correcao_nao_tirou_e_persistente(self):
        j = job("gates_failed", [{"test": False, "lint": True}, {"test": False, "lint": True}], passo="gates-2")
        self.assertEqual(a.assinatura(j), ("gates:test", "persistente", "gates"))

    def test_gate_que_passava_e_quebrou_e_regressao(self):
        j = job("gates_failed", [{"test": False, "lint": True}, {"test": True, "lint": False}])
        self.assertEqual(a.assinatura(j)[:2], ("gates:lint", "regrediu"))

    def test_uma_rodada_so_e_primeira(self):
        self.assertEqual(a.assinatura(job("gates_failed", [{"build": False}]))[:2], ("gates:build", "primeira"))

    def test_recusa_do_revisor_e_da_pessoa(self):
        self.assertEqual(a.assinatura(job("rejected", critique={"verdict": "mudar"}))[0], "revisor")
        self.assertEqual(a.assinatura(job("rejected", critique={"findings": [{"gravidade": "bloqueante"}]}))[0], "revisor")
        self.assertEqual(a.assinatura(job("rejected", critique={"verdict": "ok"}))[0], "humano")
        self.assertEqual(a.assinatura(job("budget_exceeded"))[0], "orcamento")
        self.assertEqual(a.assinatura(job("failed", passo="code"))[0::2], ("passo", "code"))


class Agrupar(unittest.TestCase):
    def test_agrupa_por_assinatura_exata_do_maior_para_o_menor(self):
        jobs = [job("gates_failed", [{"test": False}, {"test": False}], id=i, repo=f"r{i % 2}") for i in range(1, 4)]
        jobs += [job("rejected", critique={"verdict": "mudar"}, id=9), job("delivered", id=10)]
        g = a.agrupar(jobs, exemplos=2)
        self.assertEqual([(x["causa"], x["jobs"]) for x in g], [("gates:test", 3), ("revisor", 1)])
        self.assertEqual(g[0]["repos"], ["r0", "r1"])
        self.assertEqual([e["id"] for e in g[0]["exemplos"]], [3, 2])


CASOS = {f"c{i}": {"nivel": n} for i, n in enumerate(["fácil"] * 3 + ["média"] * 5 + ["difícil"])}


class Divisao(unittest.TestCase):
    def test_um_a_cada_tres_de_cada_nivel_na_prova(self):
        d = a.divisao(CASOS)
        self.assertEqual(len(d["treino"]) + len(d["prova"]), 9)
        self.assertEqual(len(d["prova"]), 3)
        self.assertFalse(set(d["treino"]) & set(d["prova"]))
        self.assertEqual(d, a.divisao(dict(reversed(list(CASOS.items())))))
        self.assertEqual(sum(1 for c in d["prova"] if CASOS[c]["nivel"] == "fácil"), 1)

    def test_contagem_soma_as_repeticoes_e_ignora_erro(self):
        rs = [{"caso": "a", "outcome": "acertou"}, {"caso": "a", "outcome": "acertou"}, {"caso": "b", "outcome": "entrega_errada"},
              {"caso": "b", "outcome": "erro"}, {"caso": "z", "outcome": "acertou"}]
        self.assertEqual(a.contagem(rs, {"treino": ["a"], "prova": ["b"]}),
                         {"treino": {"acertos": 2, "entregas_erradas": 0, "validas": 2}, "prova": {"acertos": 0, "entregas_erradas": 1, "validas": 1}})


def cont(ti, pi, te=0, pe=0, v=6):
    return {"treino": {"acertos": ti, "entregas_erradas": te, "validas": v}, "prova": {"acertos": pi, "entregas_erradas": pe, "validas": v}}


class Aceitar(unittest.TestCase):
    def test_ganha_sem_perder_e_aceita(self):
        self.assertTrue(a.aceitar(cont(3, 2), cont(4, 2))["aceita"])
        self.assertTrue(a.aceitar(cont(3, 2), cont(3, 3))["aceita"])

    def test_trocar_um_grupo_pelo_outro_e_recusado(self):
        r = a.aceitar(cont(3, 2), cont(6, 1))
        self.assertFalse(r["aceita"])
        self.assertIn("prova", r["motivo"])

    def test_empate_e_recusado(self):
        self.assertEqual(a.aceitar(cont(3, 2), cont(3, 2))["motivo"], "não ganhou em nenhum grupo")

    def test_mais_entrega_errada_e_recusado_mesmo_ganhando(self):
        r = a.aceitar(cont(3, 2), cont(5, 3, pe=1))
        self.assertFalse(r["aceita"])
        self.assertIn("entrega errada", r["motivo"])

    def test_rodada_incompleta_nao_decide(self):
        self.assertFalse(a.aceitar(cont(3, 2), cont(4, 2, v=5))["aceita"])


class Mesclar(unittest.TestCase):
    def test_chaves_diferentes_juntas_e_na_mesma_a_de_maior_ganho(self):
        aceitas = [{"superficie": "mecanismos", "delta": {"mapa": False}, "resultado": {"delta": {"treino": 1, "prova": 0}}},
                   {"superficie": "mecanismos", "delta": {"mapa": True, "guarda": False}, "resultado": {"delta": {"treino": 1, "prova": 1}}},
                   {"superficie": "plano", "delta": "nunca", "resultado": {"delta": {"treino": 0, "prova": 1}}}]
        self.assertEqual(a.mesclar(aceitas), {"mecanismos": {"mapa": True, "guarda": False}, "plano": "nunca"})


class Proposta(unittest.TestCase):
    ATUAL = {"mecanismos": {"mapa": True, "guarda": True, "investigacao": False}, "plano": "sempre", "max_fixes": 2}

    def p(self, sup, delta):
        return a.PropostaInput(superficie=sup, delta=delta, alvo="gates:test persistente", efeito="x")

    def test_o_que_nao_muda_nada_e_recusado(self):
        self.assertEqual(a.validar_proposta(self.p("mecanismos", {"mapa": True}), self.ATUAL), "não muda nenhuma superfície")
        self.assertEqual(a.validar_proposta(self.p("plano", "sempre"), self.ATUAL), "não muda nenhuma superfície")
        self.assertEqual(a.validar_proposta(self.p("max_fixes", 2), self.ATUAL), "não muda nenhuma superfície")

    def test_valida_os_valores(self):
        self.assertIn("desconhecido", a.validar_proposta(self.p("mecanismos", {"xyz": True}), self.ATUAL))
        self.assertIsNotNone(a.validar_proposta(self.p("plano", "talvez"), self.ATUAL))
        self.assertIsNotNone(a.validar_proposta(self.p("max_fixes", 9), self.ATUAL))
        self.assertIsNone(a.validar_proposta(self.p("mecanismos", {"mapa": False}), self.ATUAL))
        self.assertIsNone(a.validar_proposta(self.p("max_fixes", 3), self.ATUAL))


class Roteador(unittest.TestCase):
    ATUAL = {"mecanismos": {}, "plano": "sempre", "max_fixes": 2,
             "roteador": {"simples": ["opencode:deepseek/deepseek-flash", "claude-code:claude-haiku-5-5"]}}

    def p(self, delta):
        return a.PropostaInput(superficie="roteador", delta=delta, alvo="x", efeito="y")

    def test_nova_ordem_vale_so_no_auto(self):
        nova = {"simples": ["claude-code:claude-haiku-5-5", "opencode:deepseek/deepseek-flash"]}
        self.assertIsNone(a.validar_proposta(self.p(nova), self.ATUAL, "auto"))
        self.assertIn("auto", a.validar_proposta(self.p(nova), self.ATUAL, "codex"))

    def test_a_mesma_ordem_e_o_candidato_invalido_sao_recusados(self):
        self.assertEqual(a.validar_proposta(self.p(dict(self.ATUAL["roteador"])), self.ATUAL, "auto"), "não muda nenhuma superfície")
        self.assertIn("cli:modelo", a.validar_proposta(self.p({"simples": ["sem-dois-pontos"]}), self.ATUAL, "auto"))
        self.assertIn("niveis", a.validar_proposta(self.p({"enorme": ["codex:x"]}), self.ATUAL, "auto"))

    def test_mescla_por_nivel(self):
        aceitas = [{"superficie": "roteador", "delta": {"simples": ["codex:a"]}, "resultado": {"delta": {"treino": 1, "prova": 0}}},
                   {"superficie": "roteador", "delta": {"media": ["codex:b"]}, "resultado": {"delta": {"treino": 1, "prova": 0}}}]
        self.assertEqual(a.mesclar(aceitas), {"roteador": {"simples": ["codex:a"], "media": ["codex:b"]}})

    def test_sugestao_da_condutancia_sobe_o_escolhido(self):
        niveis = {"simples": ["codex:a", "codex:b", "codex:c"], "media": ["codex:d", "codex:e"]}
        contextos = [{"contexto": "code/simples", "passo": "code", "nivel": "simples", "hoje": "codex:a", "escolheria": "codex:c",
                      "diverge": True, "pelo_prior": False, "bracos": [{"braco": "codex:c", "nota": 0.8, "entrega": 0.9, "custo_usd": 0.1}]},
                     {"contexto": "code/media", "passo": "code", "nivel": "media", "hoje": "codex:d", "escolheria": "codex:e",
                      "diverge": False, "pelo_prior": True, "bracos": []},
                     {"contexto": "plan/simples", "passo": "plan", "nivel": "simples", "hoje": "codex:a", "escolheria": "codex:b",
                      "diverge": True, "pelo_prior": False, "bracos": []}]
        s = a.sugestoes(contextos, niveis)
        self.assertEqual(len(s), 2)
        self.assertEqual(s[0]["delta"], {"simples": ["codex:c", "codex:a", "codex:b"]})
        self.assertIsNone(a.validar_proposta(a.PropostaInput(**s[0]), {"roteador": niveis}, "auto"))
        # Fora do Coder, uma regra só daquele passo e nível, sem mexer no nível dos outros passos.
        self.assertEqual((s[1]["superficie"], s[1]["delta"]), ("regras", [{"nome": "condutancia plan/simples",
                         "quando": {"etapa": ["plan"], "nivel": ["simples"]}, "usar": ["codex:b", "codex:a", "codex:c"]}]))
        with mock.patch.object(a.db, "settings", return_value={}):
            self.assertIsNone(a.validar_proposta(a.PropostaInput(**s[1]), {"regras": []}, "auto"))


class Regras(unittest.TestCase):
    R = {"nome": "fixer forte", "quando": {"etapa": ["fix"], "rodada": 2}, "usar": ["codex:gpt-5"]}

    def p(self, delta):
        return a.PropostaInput(superficie="regras", delta=delta, alvo="x", efeito="y")

    def validar(self, delta, atual=None, agente="auto"):
        with mock.patch.object(a.db, "settings", return_value={}):
            return a.validar_proposta(self.p(delta), {"regras": atual or []}, agente)

    def test_regra_nova_vale_so_no_auto_e_com_nome(self):
        self.assertIsNone(self.validar([self.R]))
        self.assertIn("auto", self.validar([self.R], agente="codex"))
        self.assertIn("nome", self.validar([{"usar": ["codex:gpt-5"]}]))
        self.assertIn("lista", self.validar({"x": 1}))
        self.assertIn("etapa", self.validar([{**self.R, "quando": {"etapa": ["deploy"]}}]))

    def test_a_mesma_regra_nao_muda_nada(self):
        normal = a.regras.validar([self.R])
        self.assertEqual(self.validar([self.R], normal), "não muda nenhuma superfície")
        self.assertIsNone(self.validar([{**self.R, "usar": ["claude-code:claude-opus-5-5"]}], normal))

    def test_com_regras_troca_pelo_nome_e_poe_antes(self):
        hoje = [{"nome": "b", "usar": ["codex:x"]}, {"nome": "fixer forte", "usar": ["codex:y"]}]
        self.assertEqual(a.com_regras(hoje, [self.R]), [self.R, hoje[0]])

    def test_mescla_por_nome_e_aplica_no_painel(self):
        outra = {"nome": "plano barato", "quando": {"etapa": ["plan"]}, "usar": ["codex:mini"]}
        aceitas = [{"superficie": "regras", "delta": [self.R], "resultado": {"delta": {"treino": 1, "prova": 0}}},
                   {"superficie": "regras", "delta": [outra], "resultado": {"delta": {"treino": 0, "prova": 1}}}]
        mudanca = a.mesclar(aceitas)
        self.assertEqual(mudanca, {"regras": {"fixer forte": self.R, "plano barato": outra}})
        hoje = {"roteador": {"niveis": {"simples": ["codex:a"]}, "regras": [{"nome": "fixer forte", "usar": ["codex:velho"]}]}}
        with mock.patch.object(a.db, "settings", return_value=hoje), mock.patch.object(a.db, "q") as q, \
             mock.patch.object(a.db, "j", side_effect=lambda v: v):
            a._aplicar(mudanca)
        gravado = q.call_args.args[2]
        self.assertEqual(gravado, {"niveis": {"simples": ["codex:a"]}, "regras": [self.R, outra]})


class RodadaComRoteador(unittest.TestCase):
    def test_roteador_invalido_e_recusado_antes_do_banco(self):
        from app import benchmark
        with mock.patch.object(benchmark, "db") as db, self.assertRaises(HTTPException) as e:
            benchmark.create(benchmark.RodadaInput(agentes=[{"agent": "auto"}], roteador={"niveis": {"simples": ["x"]}}))
        self.assertEqual(e.exception.status_code, 400)
        db.q.assert_not_called()

    def test_o_roteador_da_rodada_vai_no_ticket(self):
        from app import benchmark
        caso = next(iter(benchmark._load()["casos"]))
        run = {"id": 3, "config": {"plano": "sempre", "mecanismos": {}, "max_fixes": 2, "roteador": {"niveis": {"simples": ["codex:b"]}}}}
        db = mock.Mock()
        db.one.return_value = {"id": 40}
        db.j.side_effect = lambda v: v
        with mock.patch.object(benchmark, "db", db), mock.patch.object(benchmark, "_start", None):
            benchmark._start_result(run, {"id": 1, "caso": caso, "rep": 1, "model": "", "agent": "auto"})
        ticket = db.one.call_args.args[-1]
        self.assertEqual(ticket["roteador"], {"niveis": {"simples": ["codex:b"]}})


class Modo(unittest.TestCase):
    def test_desligado_por_padrao(self):
        with mock.patch.dict(os.environ, {"VVBUILDER_AUTOAJUSTE": ""}):
            self.assertEqual(a.modo(), "0")
        with mock.patch.dict(os.environ, {"VVBUILDER_AUTOAJUSTE": "qualquer"}):
            self.assertEqual(a.modo(), "0")
        with mock.patch.dict(os.environ, {"VVBUILDER_AUTOAJUSTE": "Aplicar"}):
            self.assertEqual(a.modo(), "aplicar")

    def test_desligado_nao_cria_ciclo_nem_roda_o_tick(self):
        body = a.CicloInput(agente={"agent": "simulado"}, teto_usd=5,
                            propostas=[{"superficie": "plano", "delta": "nunca", "alvo": "x", "efeito": "y"}])
        with mock.patch.dict(os.environ, {"VVBUILDER_AUTOAJUSTE": "0"}), mock.patch.object(a, "db") as db:
            with self.assertRaises(HTTPException) as e:
                a.criar(body)
            self.assertEqual(e.exception.status_code, 409)
            a.tick()
            db.q.assert_not_called()


class Ciclo(unittest.TestCase):
    """O fim do ciclo: a base e as propostas terminaram, a regra decide e o modo diz se aplica."""

    def rodar(self, modo_ciclo, resultados):
        ciclo = {"id": 7, "modo": modo_ciclo, "base_run": 10, "config": {"divisao": {"treino": ["a"], "prova": ["b"]}}}
        props = [{"id": 1, "status": "running", "run_id": 11, "superficie": "plano", "delta": "nunca"},
                 {"id": 2, "status": "running", "run_id": 12, "superficie": "max_fixes", "delta": 3}]
        gravados = []

        def q(sql, *args):
            if "FROM autoajuste_propostas" in sql:
                return props
            if "FROM bench_results" in sql:
                return resultados[args[0]]
            gravados.append((sql, args))
            return []

        db = mock.Mock()
        db.q.side_effect = q
        db.one.return_value = {"status": "done"}
        db.j.side_effect = lambda v: v
        db.settings.return_value = {}
        with mock.patch.object(a, "db", db), mock.patch.dict(os.environ, {"VVBUILDER_AUTOAJUSTE": modo_ciclo}):
            a._tick_ciclo(ciclo)
        return gravados

    BASE = [{"caso": "a", "outcome": "acertou"}, {"caso": "a", "outcome": "nao_corrigiu"}, {"caso": "b", "outcome": "acertou"}]
    MELHOR = [{"caso": "a", "outcome": "acertou"}, {"caso": "a", "outcome": "acertou"}, {"caso": "b", "outcome": "acertou"}]
    PIOR_NA_PROVA = [{"caso": "a", "outcome": "acertou"}, {"caso": "a", "outcome": "acertou"}, {"caso": "b", "outcome": "nao_corrigiu"}]

    def test_observar_decide_e_nao_mexe_nas_regras(self):
        g = self.rodar("observar", {10: self.BASE, 11: self.MELHOR, 12: self.PIOR_NA_PROVA})
        status = {args[2]: args[0] for sql, args in g if "UPDATE autoajuste_propostas" in sql}
        self.assertEqual(status, {1: "aceita", 2: "recusada"})
        self.assertFalse(any("INSERT INTO settings" in sql for sql, _ in g))
        fim = next(args for sql, args in g if "UPDATE autoajuste_ciclos" in sql)
        self.assertEqual(fim[0]["mudanca"], {"plano": "nunca"})
        self.assertFalse(fim[0]["aplicada"])

    def test_aplicar_grava_so_a_aceita(self):
        g = self.rodar("aplicar", {10: self.BASE, 11: self.MELHOR, 12: self.PIOR_NA_PROVA})
        settings = [args for sql, args in g if "INSERT INTO settings" in sql]
        self.assertEqual(settings, [("plan_step", "nunca")])


if __name__ == "__main__":
    unittest.main()


class RegraMedida(unittest.TestCase):
    def test_a_regra_com_nome_vira_contexto_e_proposta(self):
        from app import condutancia as c
        regra = {"nome": "fixer", "quando": {"etapa": ["fix"]}, "usar": ["codex:a 2", "codex:b"]}
        rota = {"nivel": "regra", "regra": "fixer", "agent": "codex", "model": "b"}
        self.assertEqual(c.nivel_da_rota(rota), "regra:fixer")
        self.assertEqual(c.nivel_da_rota({"nivel": "media"}), "media")
        self.assertEqual(c.regras_medidas([regra, {"nome": "g", "usar": ["grupo:x"]}, {"usar": ["codex:a"]}]), {"fixer": ["codex:a", "codex:b"]})
        obs = [{"origem": "roteado", "passo": "fix", "braco": "codex:b", "nivel": "regra:fixer", "r": 1.0, "peso": 1.0,
                "custo": None, "em": 1000.0} for _ in range(8)]
        ctx = [x for x in c.condutancia(obs, {"simples": ["codex:a"]}, agora=1000.0, regras_=[regra]) if x.get("regra")]
        self.assertEqual((ctx[0]["contexto"], ctx[0]["escolheria"], ctx[0]["diverge"]), ("fix/regra:fixer", "codex:b", True))
        s = a.sugestoes(ctx, {"simples": ["codex:a"]}, [regra])
        self.assertEqual(s[0]["delta"], [{**regra, "usar": ["codex:b", "codex:a 2"]}])

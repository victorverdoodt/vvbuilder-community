"""O roteador do agente "auto" (roteador.py): o nível de cada passo, a escalada da correção, o fallback entre candidatos
e o que a esteira manda ao worker. Sem banco (o db é trocado por dublês):

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest
from unittest import mock

import yaml

from app import esteira, graph, roteador

JOB = {"id": 7, "title": "t", "issue": "i", "repo": "loja", "agent": "auto"}


def caps(*ids, keys=None):
    out = {}
    for i in ids:
        out[i] = {"id": i, "installed": True, "configured": True}
        if i == "opencode" and keys is not None:
            out[i]["keys"] = keys
    return out


class Classificar(unittest.TestCase):
    def nivel(self, issue="", plano=None, ticket=None, title="t"):
        return roteador.classificar({"title": title, "issue": issue}, plano, ticket)

    def test_planner_decide(self):
        self.assertEqual(self.nivel(plano="1. mudar x\n\nComplexidade: simples"), ("simples", "o Planner classificou"))
        self.assertEqual(self.nivel(plano="Complexidade: **média**")[0], "media")
        self.assertEqual(self.nivel(plano="complexidade: complexa")[0], "complexa")

    def test_a_ultima_linha_do_plano_vale(self):
        self.assertEqual(self.nivel(plano="Complexidade: simples ... revendo ... Complexidade: complexa")[0], "complexa")

    def test_etiqueta_e_marcador_passam_por_cima_do_plano(self):
        self.assertEqual(self.nivel(plano="Complexidade: simples", ticket={"labels": ["bug", "vvbuilder:complexa"]}),
                         ("complexa", "etiqueta vvbuilder:complexa"))
        self.assertEqual(self.nivel(issue="Trocar o texto. vvbuilder:media", plano="Complexidade: simples")[0], "media")

    def test_conflito_de_merge_e_complexa(self):
        self.assertEqual(self.nivel(plano="Complexidade: simples", ticket={"kind": "merge_conflict"})[0], "complexa")

    def test_sem_plano_le_a_issue(self):
        self.assertEqual(self.nivel("Corrigir o erro de digitação no rótulo do botão Salvar")[0], "simples")
        self.assertEqual(self.nivel("Relato de segurança: o pedido sai sem o token")[0], "complexa")
        self.assertEqual(self.nivel("x" * 5000)[0], "complexa")
        self.assertEqual(self.nivel("O total do carrinho vem com centavos errados")[0], "media")

    def test_issue_longa_nao_e_simples_so_por_falar_em_texto(self):
        self.assertEqual(self.nivel("Mudar o texto da tela. " + "detalhe " * 200)[0], "media")


class Escalada(unittest.TestCase):
    def test_simples_sobe_ja_na_primeira_correcao(self):
        self.assertEqual(roteador.nivel_do_fix("simples", 1)[0], "media")
        self.assertEqual(roteador.nivel_do_fix("simples", 2)[0], "complexa")

    def test_media_fica_na_primeira_e_sobe_depois(self):
        self.assertEqual(roteador.nivel_do_fix("media", 1)[0], "media")
        self.assertEqual(roteador.nivel_do_fix("media", 2)[0], "complexa")
        self.assertEqual(roteador.nivel_do_fix("media", 3)[0], "maxima")
        self.assertEqual(roteador.nivel_do_fix("complexa", 5)[0], "maxima")

    def test_teto(self):
        self.assertEqual(roteador.nivel_do_fix("media", 4, teto="complexa")[0], "complexa")


class Escolher(unittest.TestCase):
    def escolher(self, nivel, prontos, settings=None, **kw):
        with mock.patch.object(roteador.db, "settings", return_value={"roteador": settings}), \
             mock.patch.object(esteira, "perfil", return_value=None):
            return roteador.escolher({"id": 7, "repo": "loja"}, nivel, "m", caps=prontos, **{"sem": set(), **kw})

    def test_primeiro_candidato_pronto_do_nivel(self):
        r = self.escolher("simples", caps("opencode", "claude-code", keys=["DEEPSEEK_API_KEY"]))
        self.assertEqual((r["agent"], r["model"], r["nivel"]), ("opencode", "deepseek/deepseek-flash", "simples"))
        r = self.escolher("complexa", caps("opencode", "claude-code"))
        self.assertEqual((r["agent"], r["model"]), ("claude-code", "claude-opus-5-5"))

    def test_opencode_sem_a_chave_do_provedor_fica_de_fora(self):
        r = self.escolher("simples", caps("opencode", "claude-code", keys=["ANTHROPIC_API_KEY"]))
        self.assertEqual((r["agent"], r["model"]), ("claude-code", "claude-haiku-5-5"))

    def test_claude_pelo_opencode_so_com_a_chave_da_api(self):
        # A Anthropic proíbe a assinatura em ferramenta de terceiros: o login do OpenCode não vale para anthropic/...
        claude = {"niveis": {"simples": ["opencode:anthropic/claude-haiku-5-5", "claude-code:claude-haiku-5-5"]}}
        prontos = caps("opencode", "claude-code", keys=[])
        prontos["opencode"]["login"] = True
        r = self.escolher("simples", prontos, claude)
        self.assertEqual((r["agent"], r["model"]), ("claude-code", "claude-haiku-5-5"))
        r = self.escolher("simples", caps("opencode", "claude-code", keys=["ANTHROPIC_API_KEY"]), claude)
        self.assertEqual((r["agent"], r["model"]), ("opencode", "anthropic/claude-haiku-5-5"))

    def test_assinatura_do_opencode_vale_para_opencode_go(self):
        go = {"niveis": {"simples": ["opencode:opencode-go/kimi-k3", "claude-code:claude-haiku-5-5"]}}
        r = self.escolher("simples", caps("opencode", "claude-code", keys=["OPENCODE_API_KEY"]), go)
        self.assertEqual((r["agent"], r["model"]), ("opencode", "opencode-go/kimi-k3"))
        r = self.escolher("simples", caps("opencode", "claude-code", keys=["DEEPSEEK_API_KEY"]), go)
        self.assertEqual((r["agent"], r["model"]), ("claude-code", "claude-haiku-5-5"))
        # No padrão, o DeepSeek do Go vem antes do DeepSeek pela chave direta.
        r = self.escolher("simples", caps("opencode", "claude-code", keys=["OPENCODE_API_KEY", "DEEPSEEK_API_KEY"]))
        self.assertEqual((r["agent"], r["model"]), ("opencode", "opencode-go/deepseek-v4.1-flash"))

    def test_provedor_sem_cota_vai_para_o_fim(self):
        # O Go com a cota semanal esgotada (o /api/espera mostra): o simples vai direto para o DeepSeek pela chave.
        prontos = caps("opencode", "claude-code", keys=["OPENCODE_API_KEY", "DEEPSEEK_API_KEY"])
        r = self.escolher("simples", prontos, sem={"opencode-go"})
        self.assertEqual((r["agent"], r["model"]), ("opencode", "deepseek/deepseek-flash"))
        self.assertIn("cota esgotada em opencode-go", r["motivo"])
        r = self.escolher("media", prontos, outra_cli="claude-code", sem={"opencode-go"})
        self.assertEqual(r["model"], "deepseek/deepseek-v4-pro")
        # Sem outro candidato pronto, o esgotado ainda vale (o worker tem a reserva).
        r = self.escolher("simples", caps("opencode", keys=["OPENCODE_API_KEY"]), sem={"opencode-go"})
        self.assertEqual(r["model"], "opencode-go/deepseek-v4.1-flash")

    def test_sem_cota_le_as_cotas_ativas(self):
        with mock.patch.object(roteador.cotas, "ativas", return_value=[{"provedor": "opencode-go"}]):
            self.assertEqual(roteador.sem_cota(), {"opencode-go"})
        with mock.patch.object(roteador.cotas, "ativas", side_effect=RuntimeError("banco")):
            self.assertEqual(roteador.sem_cota(), set())

    def test_sem_nada_no_nivel_sobe_e_depois_desce(self):
        so_deepseek = {"niveis": {"simples": ["opencode:deepseek/deepseek-flash"], "media": ["codex:gpt-5"], "complexa": ["gemini:x"],
                                  "maxima": ["gemini:y"]}}
        r = self.escolher("media", caps("gemini"), so_deepseek)
        self.assertEqual((r["agent"], r["model"], r["nivel"]), ("gemini", "x", "complexa"))
        self.assertIn("nada pronto em media", r["motivo"])
        r = self.escolher("media", caps("opencode", keys=["DEEPSEEK_API_KEY"]), so_deepseek)
        self.assertEqual(r["nivel"], "simples")

    def test_teto_limita_o_nivel(self):
        r = self.escolher("maxima", caps("claude-code"), {"teto": "complexa"})
        self.assertEqual((r["model"], r["nivel"]), ("claude-opus-5-5", "complexa"))

    def test_evitar_o_que_ja_falhou(self):
        r = self.escolher("simples", caps("opencode", "claude-code", keys=["DEEPSEEK_API_KEY"]), evitar={("opencode", "deepseek/deepseek-flash")})
        self.assertEqual(r["model"], "claude-haiku-5-5")

    def test_conta_recusada_tira_todos_os_modelos_dela(self):
        prontos = caps("opencode", "claude-code", keys=["DEEPSEEK_API_KEY"])
        r = self.escolher("simples", prontos, recusados={("claude-code", "claude-sonnet-5-5")},
                          settings={"niveis": {"simples": ["claude-code:claude-haiku-5-5", "opencode:deepseek/deepseek-flash"]}})
        self.assertEqual(r["agent"], "opencode")
        # No OpenCode, a conta é a do provedor: DeepSeek sem crédito não tira o OpenCode com outro provedor.
        r = self.escolher("simples", caps("opencode", keys=["DEEPSEEK_API_KEY", "ANTHROPIC_API_KEY"]), recusados={("opencode", "deepseek/deepseek-flash")},
                          settings={"niveis": {"simples": ["opencode:deepseek/deepseek-v4-pro", "opencode:anthropic/claude-haiku-5-5"]}})
        self.assertEqual(r["model"], "anthropic/claude-haiku-5-5")

    def test_modelo_que_o_opencode_do_worker_nao_conhece_fica_de_fora(self):
        # Regressão do job #180: o roteador mandava deepseek/deepseek-reasoner, que o OpenCode do worker não tem, e o
        # Revisor caía em 4 s com "Unexpected server error".
        prontos = caps("opencode", "claude-code", keys=["DEEPSEEK_API_KEY"])
        prontos["opencode"]["models"] = ["deepseek/deepseek-flash", "deepseek/deepseek-v4-pro"]
        velhos = {"niveis": {"simples": ["opencode:deepseek/deepseek-chat", "claude-code:claude-haiku-5-5"],
                             "media": ["opencode:deepseek/deepseek-reasoner", "claude-code:claude-sonnet-5-5"]}}
        self.assertEqual(self.escolher("simples", prontos, velhos)["model"], "claude-haiku-5-5")
        self.assertEqual(self.escolher("media", prontos, velhos)["model"], "claude-sonnet-5-5")
        # Os nomes padrão estão na lista do worker.
        self.assertEqual(self.escolher("simples", prontos)["model"], "deepseek/deepseek-flash")
        self.assertEqual(self.escolher("media", prontos, outra_cli="claude-code")["model"], "deepseek/deepseek-v4-pro")

    def test_modelo_recusado_tira_so_ele_e_nao_a_conta(self):
        prontos = caps("opencode", "claude-code", keys=["DEEPSEEK_API_KEY"])
        cfg = {"niveis": {"simples": ["opencode:deepseek/deepseek-flash", "opencode:deepseek/deepseek-v4-pro", "claude-code:claude-haiku-5-5"]}}
        r = self.escolher("simples", prontos, cfg, recusados={("opencode", "deepseek/deepseek-flash", "modelo")})
        self.assertEqual(r["model"], "deepseek/deepseek-v4-pro")
        r = self.escolher("simples", prontos, cfg, recusados={("opencode", "deepseek/deepseek-flash")})
        self.assertEqual(r["model"], "claude-haiku-5-5")

    def test_revisor_prefere_outra_cli(self):
        prontos = caps("opencode", "claude-code", keys=["DEEPSEEK_API_KEY"])
        r = self.escolher("media", prontos, outra_cli="claude-code", evitar={("claude-code", "claude-sonnet-5-5")})
        self.assertEqual((r["agent"], r["model"]), ("opencode", "deepseek/deepseek-v4-pro"))
        r = self.escolher("media", caps("claude-code"), outra_cli="claude-code", evitar={("claude-code", "claude-sonnet-5-5")})
        self.assertEqual(r["agent"], "claude-code")
        self.assertNotEqual(r["model"], "claude-sonnet-5-5")

    def test_coder_medio_comeca_no_deepseek(self):
        r = self.escolher("media", caps("opencode", "claude-code", keys=["OPENCODE_API_KEY", "DEEPSEEK_API_KEY"]))
        self.assertEqual((r["agent"], r["model"]), ("opencode", "opencode-go/deepseek-v4-pro"))

    def test_revisor_comeca_no_sonnet_e_cai_no_deepseek_pro(self):
        prontos = caps("opencode", "claude-code", keys=["DEEPSEEK_API_KEY"])
        coder = {"evitar": {("opencode", "deepseek/deepseek-flash")}, "outra_cli": "opencode", "revisor": True}
        r = self.escolher("media", prontos, **coder)
        self.assertEqual((r["agent"], r["model"], r["nivel"]), ("claude-code", "claude-sonnet-5-5", "revisor"))
        self.assertIn("candidato do Revisor", r["motivo"])
        # Sem saldo na conta do Claude, o fallback é o DeepSeek v4-pro.
        r = self.escolher("media", prontos, recusados={("claude-code", "claude-sonnet-5-5")}, **coder)
        self.assertEqual((r["agent"], r["model"]), ("opencode", "deepseek/deepseek-v4-pro"))
        # A lista do Revisor vem da configuração quando existe.
        r = self.escolher("media", prontos, {"revisor": ["opencode:deepseek/deepseek-v4-pro"]}, revisor=True)
        self.assertEqual(r["nivel"], "revisor")
        self.assertEqual(r["model"], "deepseek/deepseek-v4-pro")

    def test_nada_pronto(self):
        with self.assertRaises(roteador.SemCandidato):
            self.escolher("media", caps("simulado"))

    def test_esteira_com_cli_auto_troca_os_niveis(self):
        perfil = {"nome": "barato", "cli": "auto", "roteador": {"niveis": {"media": ["opencode:deepseek/deepseek-flash"]}}}
        with mock.patch.object(roteador.db, "settings", return_value={"roteador": {"niveis": {"media": ["codex:gpt-5"]}}}), \
             mock.patch.object(esteira, "perfil", return_value=perfil):
            r = roteador.escolher({"id": 7, "repo": "loja"}, "media", "m", caps=caps("opencode", "codex", keys=["DEEPSEEK_API_KEY"]))
        self.assertEqual(r["agent"], "opencode")


class Validar(unittest.TestCase):
    def test_aceita_e_normaliza(self):
        self.assertEqual(roteador.validar({"niveis": {"simples": [" opencode:deepseek/deepseek-flash "]}, "teto": "complexa"}),
                         {"niveis": {"simples": ["opencode:deepseek/deepseek-flash"]}, "teto": "complexa"})
        self.assertEqual(roteador.validar({"niveis": {"media": ["simulado"]}}), {"niveis": {"media": ["simulado"]}})
        self.assertEqual(roteador.validar({"revisor": [" claude-code:claude-sonnet-5-5 ", "opencode:deepseek/deepseek-v4-pro"]}),
                         {"revisor": ["claude-code:claude-sonnet-5-5", "opencode:deepseek/deepseek-v4-pro"]})
        self.assertEqual(roteador.validar({"revisor": []}), {"revisor": []})

    def test_recusa(self):
        for cfg in ({"niveis": {"facil": ["claude-code"]}}, {"niveis": {"media": []}}, {"niveis": {"media": ["cursor:x"]}},
                    {"teto": "infinito"}, {"modelo": "x"}, "auto", {"revisor": ["cursor:x"]}, {"revisor": "claude-code"}):
            with self.assertRaises(ValueError, msg=cfg):
                roteador.validar(cfg)


class Dispatch(unittest.TestCase):
    """graph.dispatch com o agente auto: o payload leva a CLI e o modelo da rota, e a recusa do provedor tenta o próximo."""

    def run_dispatch(self, falhas: dict, extra=None, step="code", nivel=("simples", "o Planner classificou"), result=None):
        sent, registradas, self.recusados = [], [], []
        prontos = caps("opencode", "claude-code", keys=["DEEPSEEK_API_KEY"])

        def _dispatch(job, key, step, extra, timeout_s, rota=None):
            sent.append((key, rota, extra))
            if key in falhas:
                raise graph.StepFailed(f"{key}: {falhas[key]}")
            return {"summary": "ok"}

        with mock.patch.object(graph, "_dispatch", side_effect=_dispatch), \
             mock.patch.object(graph.db, "one", side_effect=lambda sql, *a: {"result": result or {}} if "SELECT result" in sql else None), \
             mock.patch.object(graph.db, "event"), \
             mock.patch.object(roteador.db, "settings", return_value={}), \
             mock.patch.object(roteador, "prontos", return_value=prontos), \
             mock.patch.object(roteador, "registrar", side_effect=lambda j, k, r: registradas.append((k, r))), \
             mock.patch.object(roteador, "recusar", side_effect=lambda j, r, e=None: self.recusados.append(r) or (r["agent"], r.get("model"), *(("modelo",) if roteador.recusa_do_modelo(e) else ()))), \
             mock.patch.object(esteira, "perfil", return_value=None):
            out = graph.dispatch(JOB, "code" if step == "code" else "fix-1", step, extra or {}, nivel=nivel)
        return out, sent, registradas

    def test_rota_vai_no_resultado(self):
        out, sent, registradas = self.run_dispatch({})
        self.assertEqual(out["rota"]["model"], "deepseek/deepseek-flash")
        self.assertEqual([k for k, _ in registradas], ["code"])

    def test_cota_acabou_vai_para_o_proximo_candidato(self):
        out, sent, registradas = self.run_dispatch({"code": "provedor: opencode recusou: a cota acabou"})
        self.assertEqual([k for k, *_ in sent], ["code", "code-r2"])
        self.assertEqual(out["rota"]["model"], "claude-haiku-5-5")
        self.assertEqual([r["model"] for _, r in registradas], ["deepseek/deepseek-flash", "claude-haiku-5-5"])
        self.assertEqual([r["model"] for r in self.recusados], ["deepseek/deepseek-flash"])

    def test_modelo_que_nao_existe_vai_para_o_proximo_candidato(self):
        out, sent, registradas = self.run_dispatch(
            {"code": "provedor: opencode (deepseek/deepseek-flash) recusou o modelo: Unexpected server error"})
        self.assertEqual(out["rota"]["model"], "claude-haiku-5-5")
        self.assertEqual([r["model"] for r in self.recusados], ["deepseek/deepseek-flash"])

    def test_recusado_antes_no_job_nao_volta(self):
        out, sent, _ = self.run_dispatch({}, result={"recusados": [["opencode", "deepseek/deepseek-flash"]]})
        self.assertEqual([k for k, *_ in sent], ["code"])
        self.assertEqual(out["rota"]["model"], "claude-haiku-5-5")

    def test_outra_falha_nao_troca_de_modelo(self):
        with self.assertRaises(graph.StepFailed):
            self.run_dispatch({"code": "O agente saiu com 1"})

    def test_sessao_de_outra_cli_nao_continua(self):
        _, sent, _ = self.run_dispatch({}, {"resume": "s-1", "resume_agent": "claude-code"}, step="fix")
        self.assertIsNone(sent[0][2]["resume"])
        self.assertNotIn("resume_agent", sent[0][2])
        _, sent, _ = self.run_dispatch({}, {"resume": "s-1", "resume_agent": "opencode"}, step="fix")
        self.assertEqual(sent[0][2]["resume"], "s-1")

    def test_agente_fixo_nao_passa_pelo_roteador(self):
        with mock.patch("app.esteira.regras", return_value={}), mock.patch.object(graph, "_dispatch", return_value={"x": 1}) as d:
            self.assertEqual(graph.dispatch({**JOB, "agent": "claude-code"}, "code", "code", {}), {"x": 1})
        self.assertEqual(d.call_args.args[:3], ({**JOB, "agent": "claude-code"}, "code", "code"))

    def test_payload_leva_cli_e_modelo_da_rota(self):
        rows = []
        def one(sql, *a):
            if "FROM tasks" in sql:
                return {"status": "done", "result": {"ok": 1}, "error": None} if "status" in sql else None
            return {"status": "running", "ticket": {}}

        with mock.patch.object(graph.db, "one", side_effect=one), \
             mock.patch.object(graph.db, "q", side_effect=lambda sql, *a: rows.append((sql, a))), \
             mock.patch.object(graph.db, "set_job"), mock.patch.object(graph.db, "job_rodando", return_value=True), mock.patch.object(graph.db, "event"), \
             mock.patch.object(graph.esteira, "aplicar_perfil", return_value=({}, {})), \
             mock.patch.object(graph.budget, "check", return_value={}), \
             mock.patch.object(graph.memory, "block", return_value=""), \
             mock.patch.object(graph.mecanismos.esteira, "regras", return_value={"mecanismos": {"mapa": False, "outro": False}}), \
             mock.patch.object(graph.replicas, "task_waiter") as w, mock.patch.object(graph.replicas, "lost", return_value=False):
            w.return_value.__enter__.return_value = mock.Mock()
            graph._dispatch(JOB, "code", "code", {}, 5, {"agent": "opencode", "model": "deepseek/deepseek-flash"})
        payload = next(a[3].obj for sql, a in rows if "INSERT INTO tasks" in sql)
        self.assertEqual((payload["job"]["agent"], payload["job"]["model"]), ("opencode", "deepseek/deepseek-flash"))
        # A chave de cada mecanismo vai no passo: o que as regras desligam, o resto ligado; nome desconhecido não entra.
        self.assertEqual(payload["mecanismos"], {"ferramentas": True, "mapa": False, "fatos": True, "guarda": True, "similares": True, "investigacao": False, "codigo": False, "verificar": False, "contexto": False, "navegador": False, "compactar": True, "cobertura": False, "filtro_saida": False, "ferramentas_evidencia": False, "indice": False, "mcp_enxuto": False, "web": False, "fix_delta": True, "enxuto_ponte": True, "midia": False, "audio": False, "sob_demanda": True, "passagem_literal": False, "canal": False, "canal_espera": True, "gate_stop": False, "guarda_gancho": False, "sistema_coder": True})
        # A rota leva para o OpenCode: o prompt próprio do Coder é só do Claude Code.
        self.assertNotIn("sistema", payload)


class Nos(unittest.TestCase):
    def test_code_classifica_pelo_plano_e_guarda_o_nivel(self):
        seen = {}

        def dispatch(job, key, step, extra, nivel=None):
            seen["nivel"] = nivel
            return {"summary": "s", "session": "s-1", "rota": {"agent": "opencode", "model": "m", "nivel": "simples"}}

        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph.db, "one", return_value={"ticket": {}}), \
             mock.patch.object(graph.db, "merge_result"), mock.patch.object(graph, "dispatch", side_effect=dispatch):
            out = graph.code({"job_id": 7, "plan": "p\nComplexidade: simples"})
        self.assertEqual(seen["nivel"], ("simples", "o Planner classificou"))
        self.assertEqual((out["nivel"], out["session_agent"]), ("simples", "opencode"))

    @mock.patch.object(graph.db, "one", new=lambda *args: None)
    def test_fix_sobe_de_nivel_e_manda_a_cli_da_sessao(self):
        seen = {}

        def dispatch(job, key, step, extra, nivel=None):
            seen.update(extra, nivel=nivel)
            return {"summary": "s", "rota": {"agent": "claude-code", "model": "claude-sonnet-5-5", "nivel": "media"}}

        state = {"job_id": 7, "plan": "p", "fixes": 0, "nivel": "simples", "session": "s-1", "session_agent": "opencode",
                 "gates": {"ok": False, "gates": {"tests": {"ok": False, "output": "x"}}}, "attempts": []}
        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph, "dispatch", side_effect=dispatch), \
             mock.patch.object(roteador, "config", return_value={"teto": "maxima"}):
            out = graph.fix(state)
        self.assertEqual(seen["nivel"][0], "media")
        self.assertEqual(seen["resume_agent"], "opencode")
        # Trocou de CLI: a sessão do OpenCode não serve para o Claude Code.
        self.assertEqual((out["session"], out["session_agent"]), ("", "claude-code"))

    def test_revisor_visual_do_projeto(self):
        with mock.patch.object(esteira, "regras", return_value={"visual": {"critique": {"agente": "codex"}}}), mock.patch.object(graph.db, "one", return_value={"ticket": {"kind": "projeto"}}):
            self.assertEqual(graph.reviewer_for(JOB), {"agent": "codex", "same": False})

    def test_revisor_do_auto_usa_outra_cli(self):
        with mock.patch.object(graph.esteira, "regras", return_value={"reviewer_agent": "auto"}), \
             mock.patch.object(roteador, "ultima", return_value={"agent": "claude-code", "model": "claude-sonnet-5-5"}), \
             mock.patch.object(roteador, "prontos", return_value=caps("opencode", "claude-code", keys=["DEEPSEEK_API_KEY"])), \
             mock.patch.object(roteador.db, "settings", return_value={}), mock.patch.object(esteira, "perfil", return_value=None), \
             mock.patch.object(graph.db, "one", return_value={"result": {}}), mock.patch.object(roteador, "registrar"):
            who = graph.reviewer_for(JOB)
        self.assertEqual((who["agent"], who["same"]), ("opencode", False))


class GatesPeloAmbiente(unittest.TestCase):
    @mock.patch.object(graph.db, "one", new=lambda *args: None)
    def test_falha_de_infraestrutura_para_o_job_sem_fixer(self):
        # Regressão do job #184: EROFS no worker virava gates_failed depois de duas correções inúteis.
        erro = graph.StepFailed("gates-0: infraestrutura: o gate falhou por causa do ambiente do worker (tests: EROFS)")
        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph, "dispatch", side_effect=erro), \
             mock.patch.object(graph.db, "event") as ev, mock.patch.object(graph.db, "merge_result") as mr:
            with self.assertRaises(graph.StepFailed):
                graph.gates({"job_id": 7, "fixes": 0})
        self.assertIn("infraestrutura do worker", ev.call_args.args[2])
        mr.assert_not_called()


class RevisorRecusado(unittest.TestCase):
    @mock.patch.object(graph.db, "one", new=lambda *args: None)
    def test_provedor_do_revisor_recusa_e_o_roteador_escolhe_outro(self):
        whos = iter([{"agent": "claude-code", "model": "claude-haiku-5-5", "same": False}, {"agent": "opencode", "model": "x", "same": False}])
        sent, recusados = [], []

        def dispatch(job, key, step, extra):
            sent.append((key, extra["reviewer"]["agent"]))
            if key == "critique":
                raise graph.StepFailed("critique: provedor: claude-code (claude-haiku-5-5) recusou: a cota acabou")
            return {"veredito": "aprova", "achados": []}

        with mock.patch.object(graph, "job_of", return_value=JOB), mock.patch.object(graph, "reviewer_for", side_effect=lambda j: next(whos)), \
             mock.patch.object(graph, "dispatch", side_effect=dispatch), mock.patch.object(graph.db, "event"), \
             mock.patch.object(graph.db, "merge_result"), mock.patch.object(graph.memory, "critique"), \
             mock.patch.object(graph, "revisor_passadas", return_value=2), \
             mock.patch.object(roteador, "recusar", side_effect=lambda j, w, e=None: recusados.append(w["agent"])):
            out = graph.critique({"job_id": 7, "plan": "p"})
        self.assertEqual(sent, [("critique", "claude-code"), ("critique-r2", "opencode")])
        self.assertEqual(recusados, ["claude-code"])
        self.assertEqual(out["critique"]["agent"], "opencode")


class Recusa(unittest.TestCase):
    def test_modelo_ou_conta(self):
        self.assertTrue(roteador.recusa_do_modelo("provedor: opencode (deepseek/x) recusou o modelo: Model not found"))
        self.assertFalse(roteador.recusa_do_modelo("provedor: opencode (deepseek/x) recusou: a cota acabou"))
        self.assertFalse(roteador.recusa_do_modelo("recusou o modelo"))
        with mock.patch.object(roteador.db, "q") as q:
            self.assertEqual(roteador.recusar(7, {"agent": "opencode", "model": "deepseek/x"}, "provedor: opencode (deepseek/x) recusou o modelo: y"),
                             ("opencode", "deepseek/x", "modelo"))
            self.assertEqual(roteador.recusar(7, {"agent": "opencode", "model": "deepseek/x"}, "provedor: a cota acabou"), ("opencode", "deepseek/x"))
        self.assertEqual(roteador.recusados({"recusados": [["opencode", "a/b", "modelo"], ["codex", None]]}),
                         {("opencode", "a/b", "modelo"), ("codex", None)})


class Esteira(unittest.TestCase):
    DOC = {"versao": 1, "agentes": {"economico": {"cli": "auto", "niveis": {"simples": ["opencode:deepseek/deepseek-flash"]}, "teto": "complexa"}},
           "repositorios": [{"repo": "acme/loja", "vvpost": {"projeto": "loja"}, "etapas": [{"desenvolver": {"agente": "economico"}}]}]}

    def test_agente_auto_com_niveis(self):
        spec = esteira.validar(self.DOC)
        p = spec["agentes"]["economico"]
        self.assertEqual(p["roteador"], {"niveis": {"simples": ["opencode:deepseek/deepseek-flash"]}, "teto": "complexa"})
        campos = esteira.campos(spec["repositorios"][0])
        self.assertEqual(campos["esteira"]["regras"]["default_agent"], "auto")
        self.assertEqual(campos["esteira"]["agentes"]["desenvolver"]["roteador"]["teto"], "complexa")

    def test_cli_auto_direto_na_etapa(self):
        doc = {**self.DOC, "agentes": None, "repositorios": [{**self.DOC["repositorios"][0], "etapas": [{"desenvolver": {"agente": "auto"}}]}]}
        spec = esteira.validar(doc)
        self.assertEqual(esteira.campos(spec["repositorios"][0])["esteira"]["regras"]["default_agent"], "auto")

    def test_recusa_modelo_com_auto_e_niveis_sem_auto(self):
        for a in ({"cli": "auto", "modelo": "claude-opus-5-5"}, {"cli": "claude-code", "niveis": {"media": ["codex"]}},
                  {"cli": "auto", "niveis": {"media": ["cursor:x"]}}):
            with self.assertRaises(esteira.Invalido, msg=a):
                esteira.validar_agentes({"x": a})

    def test_arquivo_exportado_le_de_volta_os_niveis(self):
        agentes = esteira.validar_agentes(self.DOC["agentes"])
        with mock.patch.object(esteira, "explicar", return_value={"sequencia": "só o PR", "etapas": []}):
            texto = esteira.para_yaml({"cliente": None, "nome": None, "agentes": agentes, "telemetria": None, "repositorios": []})
        lido = yaml.safe_load(texto)
        self.assertEqual(esteira.validar_agentes(lido["agentes"]), agentes)


if __name__ == "__main__":
    unittest.main()


class RoteadorDaRodada(unittest.TestCase):
    """O braço do autoajuste que testa outra ordem: o "roteador" do ticket do benchmark vale por cima das regras, só no
    job do benchmark."""

    def config(self, repo, ticket):
        with mock.patch.object(roteador.db, "settings", return_value={"roteador": {"niveis": {"simples": ["codex:a"]}}}), \
                mock.patch.object(esteira, "perfil", return_value=None), \
                mock.patch.object(roteador.db, "one", return_value={"ticket": ticket}) as one:
            return roteador.config(repo, 7), one

    def test_ticket_do_benchmark_vale_por_cima(self):
        cfg, _ = self.config("bench-x", {"kind": "benchmark", "roteador": {"niveis": {"simples": ["codex:b", "codex:a"]}}})
        self.assertEqual(cfg["niveis"]["simples"], ["codex:b", "codex:a"])

    def test_fora_do_benchmark_nao_le_o_ticket(self):
        cfg, one = self.config("loja", {"kind": "benchmark", "roteador": {"niveis": {"simples": ["codex:b"]}}})
        self.assertEqual(cfg["niveis"]["simples"], ["codex:a"])
        one.assert_not_called()
        cfg, _ = self.config("bench-x", {"kind": "projeto", "roteador": {"niveis": {"simples": ["codex:b"]}}})
        self.assertEqual(cfg["niveis"]["simples"], ["codex:a"])

"""As regras de escolha de modelo (regras.py): a lista única de quando, usar e como, por cima dos níveis do roteador.
Sem banco (o db é trocado por dublês):

    cd orchestrator && python3 -m unittest tests.test_regras
"""

import unittest
from unittest import mock

from fastapi.testclient import TestClient

from app import esteira, regras, roteador

JOB = {"id": 7, "repo": "loja"}


def caps(*ids):
    return {i: {"id": i, "installed": True, "configured": True} for i in ids}


def escolher(cfg, etapa="code", prontos=None, nivel="media", job=None, **kw):
    cfg = roteador.validar(cfg)
    with mock.patch.object(roteador.db, "settings", return_value={"roteador": cfg}), \
         mock.patch.object(esteira, "perfil", return_value=None):
        return roteador.escolher(job or JOB, nivel, "m", caps=prontos or caps("claude-code", "codex", "opencode"),
                                 sem=set(), etapa=etapa, leituras=[], **kw)


class Validar(unittest.TestCase):
    def test_normaliza_e_guarda_so_o_que_nao_e_padrao(self):
        r = roteador.validar({"grupos": {"fortes": ["claude-code:claude-opus-5-5"]},
                              "regras": [{"nome": "x", "quando": {"etapa": "fix", "rodada": 2}, "usar": ["grupo:fortes", "dificuldade"],
                                          "como": "ordem", "senao": "seguir"}]})
        self.assertEqual(r["regras"], [{"nome": "x", "quando": {"etapa": ["fix"], "rodada": 2}, "usar": ["grupo:fortes", "dificuldade"]}])

    def test_recusa_com_o_lugar_do_erro(self):
        casos = [
            ({"regras": [{"usar": ["sem-dois-pontos"]}]}, "regras[0].usar"),
            ({"regras": [{"quando": {"etapa": "deploy"}, "usar": ["codex:gpt-5"]}]}, "quando.etapa"),
            ({"regras": [{"quando": {"cor": "azul"}, "usar": ["codex:gpt-5"]}]}, "quando: um objeto"),
            ({"regras": [{"usar": ["grupo:nao-existe"]}]}, "grupo 'nao-existe'"),
            ({"regras": [{"usar": ["codex:gpt-5"], "como": "sorte"}]}, "como"),
            ({"regras": [{"quando": {"etapa": "code"}}]}, "usar ou de nunca"),
            ({"regras": [{"nunca": ["claude-code"]}]}, "nunca"),
            ({"regras": [{"usar": ["codex:gpt-5"], "evitar": ["o-chefe"]}]}, "evitar"),
        ]
        for cfg, trecho in casos:
            with self.subTest(trecho=trecho), self.assertRaises(ValueError) as e:
                roteador.validar(cfg)
            self.assertIn(trecho, str(e.exception))


class Casar(unittest.TestCase):
    def test_a_primeira_que_casa_escolhe(self):
        r = escolher({"regras": [{"nome": "plano", "quando": {"etapa": "plan"}, "usar": ["codex:gpt-5"]},
                                 {"nome": "codigo", "quando": {"etapa": "code"}, "usar": ["codex:gpt-5-mini"]},
                                 {"nome": "resto", "usar": ["claude-code:claude-haiku-5-5"]}]})
        self.assertEqual((r["agent"], r["model"], r["nivel"], r["regra"]), ("codex", "gpt-5-mini", "regra", "codigo"))
        self.assertEqual(r["motivo"], "regra codigo")

    def test_sem_regra_que_case_seguem_os_niveis(self):
        r = escolher({"regras": [{"quando": {"etapa": "plan"}, "usar": ["codex:gpt-5"]}]}, nivel="complexa")
        self.assertEqual((r["agent"], r["model"], r["nivel"]), ("claude-code", "claude-opus-5-5", "complexa"))
        self.assertNotIn("regra", r)

    def test_nivel_e_rodada_do_fixer(self):
        cfg = {"regras": [{"nome": "forte", "quando": {"etapa": "fix", "rodada": 2}, "usar": ["claude-code:claude-opus-5-5"]}]}
        self.assertEqual(escolher(cfg, "fix", chave="fix-1")["nivel"], "media")
        self.assertEqual(escolher(cfg, "fix", chave="fix-2-r2")["model"], "claude-opus-5-5")
        cfg = {"regras": [{"quando": {"nivel": ["simples"]}, "usar": ["codex:gpt-5-mini"]}]}
        self.assertEqual(escolher(cfg, nivel="simples")["model"], "gpt-5-mini")
        self.assertNotEqual(escolher(cfg, nivel="media")["model"], "gpt-5-mini")

    def test_ticket_e_cliente_vem_do_banco_so_quando_alguma_regra_usa(self):
        cfg = {"regras": [{"quando": {"etiqueta": "urgente", "cliente": "acme"}, "usar": ["codex:gpt-5"]}]}
        with mock.patch.object(regras, "do_banco", return_value=({"labels": ["Urgente"]}, "acme")) as banco:
            self.assertEqual(escolher(cfg)["model"], "gpt-5")
            banco.assert_called_once()
        with mock.patch.object(regras, "do_banco") as banco:
            escolher({"regras": [{"quando": {"etapa": "code"}, "usar": ["codex:gpt-5"]}]})
            banco.assert_not_called()

    def test_nada_pronto_na_regra_cai_nos_niveis_ou_para(self):
        r = escolher({"regras": [{"nome": "g", "usar": ["gemini:x"]}]}, nivel="complexa")
        self.assertEqual((r["agent"], r["nivel"]), ("claude-code", "complexa"))
        self.assertIn("nada pronto em regra g", r["motivo"])
        with self.assertRaises(roteador.SemCandidato):
            escolher({"regras": [{"usar": ["gemini:x"], "senao": "parar"}]})


class Nunca(unittest.TestCase):
    def test_nunca_tira_de_tudo_o_que_vem_depois_inclusive_dos_niveis(self):
        cfg = {"regras": [{"quando": {"repo": "loja"}, "nunca": ["claude-code:*"]}]}
        r = escolher(cfg, nivel="complexa")  # o complexa só tem Opus: sobe para maxima (Claude), então desce
        self.assertNotEqual(r["agent"], "claude-code")
        outro = escolher(cfg, nivel="complexa", job={"id": 8, "repo": "outro"})
        self.assertEqual(outro["agent"], "claude-code")

    def test_padrao_no_modelo(self):
        self.assertTrue(regras.proibido("claude-code", "claude-opus-5-5", ["*:claude-opus-*"]))
        self.assertFalse(regras.proibido("claude-code", "claude-sonnet-5-5", ["*:claude-opus-*"]))
        self.assertTrue(regras.proibido("opencode", "deepseek/deepseek-flash", ["opencode:deepseek/*"]))


class Como(unittest.TestCase):
    LISTA = [("codex:a", 1.0), ("codex:b", 1.0), ("codex:c", 1.0)]

    def test_rodizio_comeca_em_outro_candidato_por_job_e_e_estavel(self):
        inicios = {regras.ordenar(self.LISTA, "rodizio", {"job": j, "etapa": "code", "rodada": 0})[0][0] for j in range(30)}
        self.assertEqual(inicios, {"codex:a", "codex:b", "codex:c"})
        ctx = {"job": 5, "etapa": "code", "rodada": 0}
        self.assertEqual(regras.ordenar(self.LISTA, "rodizio", ctx), regras.ordenar(self.LISTA, "rodizio", ctx))

    def test_peso_segue_as_porcentagens(self):
        lista = [("codex:a", 80.0), ("codex:b", 20.0)]
        primeiros = [regras.ordenar(lista, "peso", {"job": j, "etapa": "code", "rodada": 0})[0][0] for j in range(400)]
        frac = primeiros.count("codex:a") / len(primeiros)
        self.assertTrue(0.7 < frac < 0.9, frac)
        self.assertEqual(sorted(regras.ordenar(lista, "peso", {"job": 1})[0]), ["codex:a", "codex:b"])

    def test_peso_no_texto_do_alvo_e_grupos_sem_repetir(self):
        regra = {"usar": ["codex:a 70", "grupo:g", "dificuldade"]}
        alvos, niveis = regras.alvos(regra, {"g": ["codex:a", "codex:b"]})
        self.assertEqual(alvos, [("codex:a", 70.0), ("codex:b", 1.0)])
        self.assertTrue(niveis)


class Evitar(unittest.TestCase):
    def test_mesma_cli_do_coder_vai_para_o_fim(self):
        cfg = {"regras": [{"quando": {"etapa": "critique"}, "usar": ["claude-code:claude-sonnet-5-5", "codex:gpt-5"],
                           "evitar": ["mesma-cli-do-coder"]}]}
        with mock.patch.object(roteador, "ultima", return_value={"agent": "claude-code", "model": "claude-opus-5-5"}):
            self.assertEqual(escolher(cfg, "critique")["agent"], "codex")
            self.assertEqual(escolher(cfg, "critique", prontos=caps("claude-code"))["agent"], "claude-code")

    def test_sem_evitar_a_lista_da_regra_nao_prefere_outra_cli(self):
        cfg = {"regras": [{"quando": {"etapa": "critique"}, "usar": ["claude-code:claude-sonnet-5-5"]}]}
        r = escolher(cfg, "critique", outra_cli="claude-code", revisor=True)
        self.assertEqual(r["agent"], "claude-code")


class Antigo(unittest.TestCase):
    def test_etapas_viram_regras_no_fim_e_a_rota_nao_muda(self):
        cfg = roteador.validar({"etapas": {"plan": {"modo": "fixo", "candidatos": ["codex:gpt-5"]}}})
        self.assertEqual(regras.do_antigo(cfg["etapas"]),
                         [{"nome": "etapas.plan", "quando": {"etapa": ["plan"]}, "usar": ["codex:gpt-5"], "_etapa": "fixo"}])
        r = escolher({"etapas": {"plan": {"modo": "fixo", "candidatos": ["codex:gpt-5"]}}}, "plan")
        self.assertEqual((r["nivel"], r["modo"], r["motivo"]), ("etapa", "fixo", "etapa plan, modo fixo"))

    def test_regra_nova_vem_antes_das_etapas(self):
        r = escolher({"etapas": {"plan": "codex:gpt-5"}, "regras": [{"quando": {"etapa": "plan"}, "usar": ["codex:gpt-5-mini"]}]}, "plan")
        self.assertEqual(r["model"], "gpt-5-mini")


class Simular(unittest.TestCase):
    def test_diz_a_regra_e_o_motivo_de_cada_uma(self):
        from app.main import app
        cfg = roteador.validar({"regras": [{"nome": "plano", "quando": {"etapa": "plan"}, "usar": ["codex:gpt-5"]},
                                           {"nome": "codigo", "quando": {"etapa": "code"}, "usar": ["codex:gpt-5-mini"]}]})
        with mock.patch.object(roteador.db, "settings", return_value={"roteador": cfg}), \
             mock.patch.object(esteira, "perfil", return_value=None), \
             mock.patch.object(roteador, "prontos", return_value=caps("codex")), \
             mock.patch.object(roteador, "sem_cota", return_value=set()), \
             mock.patch.object(roteador, "_perto", return_value={}):
            c = TestClient(app)
            r = c.post("/api/regras/simular", json={"repo": "loja", "etapa": "code"}).json()
            self.assertEqual(r["rota"]["model"], "gpt-5-mini")
            self.assertEqual([(x["regra"], x["casou"]) for x in r["regras"]], [("plano", False), ("codigo", True)])
            r = c.post("/api/regras/simular", json={"etapa": "code", "regras": [{"nome": "teste", "usar": ["codex:o9"]}]}).json()
            self.assertEqual((r["rota"]["model"], r["regras"][0]["regra"]), ("o9", "teste"))
            self.assertEqual(c.post("/api/regras/simular", json={"etapa": "deploy"}).status_code, 422)


class Esteira(unittest.TestCase):
    def test_agente_auto_aceita_regras_e_grupos_e_os_outros_recusam(self):
        from app import esteira_validacao
        a = esteira_validacao.validar_agentes({"livre": {"cli": "auto", "grupos": {"g": ["codex:gpt-5"]},
                                                         "regras": [{"quando": {"etapa": "code"}, "usar": ["grupo:g"]}]}})
        self.assertEqual(a["livre"]["roteador"]["regras"], [{"quando": {"etapa": ["code"]}, "usar": ["grupo:g"]}])
        with self.assertRaises(esteira.Invalido):
            esteira_validacao.validar_agentes({"x": {"cli": "codex", "regras": [{"usar": ["codex:gpt-5"]}]}})
        with self.assertRaises(esteira.Invalido):
            esteira_validacao.validar_agentes({"x": {"cli": "auto", "regras": [{"usar": ["nada"]}]}})

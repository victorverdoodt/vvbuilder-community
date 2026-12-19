"""As regras de ferramentas por etapa e o papel no relay (relay_regras.py): funções puras, sem banco.

    cd orchestrator && python3 -m unittest tests.test_relay_regras
"""

import unittest

from app import relay_regras as rr

EXEMPLO = {
    "todos": {"bloquear": ["install_plugins", "app_settings"]},
    "plan": {"permitir": ["leitura", "vvbuilder_pipeline_*"]},
    "spec": {"permitir": ["contrato", "docs"]},
    "code": {"permitir": ["*"], "bloquear": ["plugin:vvpost-prototipos/*"]},
    "critique": {"permitir": ["leitura", "execute_flow", "execute_dry_run"]},
}


class Validacao(unittest.TestCase):
    def test_o_exemplo_do_contrato_vale(self):
        self.assertEqual(rr.validar(EXEMPLO), EXEMPLO)

    def test_todos_os_formatos_de_padrao(self):
        ok = ["*", "vvbuilder_*", "*_docs*", "get_source", "leitura", "contrato", "docs", "plugin:vvpost-vvbuilder/*",
              "plugin:vvpost-vvbuilder/pegar-tarefa", "relay:*", "relay:mcp_chamar", "relay:escrever"]
        self.assertEqual(rr.validar({"todos": {"permitir": ok}})["todos"]["permitir"], ok)

    def test_repetido_sai(self):
        self.assertEqual(rr.validar({"fix": {"bloquear": ["a", "a", "b"]}}), {"fix": {"bloquear": ["a", "b"]}})

    def test_chave_desconhecida_diz_as_que_valem(self):
        with self.assertRaises(rr.Invalido) as e:
            rr.validar({"deploy": {"permitir": ["*"]}})
        for chave in rr.CHAVES:
            self.assertIn(chave, str(e.exception))

    def test_formatos_invalidos(self):
        for v in ([], {}, "x", {"plan": []}, {"plan": {"usar": ["*"]}}, {"plan": {"permitir": "leitura"}},
                  {"plan": {"permitir": ["Get_Source"]}}, {"plan": {"permitir": ["relay:apagar"]}},
                  {"plan": {"permitir": ["plugin:Vvpost/*"]}}, {"plan": {"permitir": ["plugin:x"]}},
                  {"plan": {"permitir": ["a.b"]}}, {"plan": {"permitir": [""]}}, {"plan": {"permitir": [3]}},
                  {"plan": {"permitir": ["a" * 121]}}, {"plan": {"permitir": ["a"] * 101}}):
            with self.subTest(v=v), self.assertRaises(rr.Invalido):
                rr.validar(v)


class RegraEfetiva(unittest.TestCase):
    def test_sem_regra(self):
        self.assertIsNone(rr.regra_efetiva(None, "code"))
        self.assertIsNone(rr.regra_efetiva({}, "code"))
        self.assertIsNone(rr.regra_efetiva({"plan": {"permitir": ["leitura"]}}, "code"))

    def test_permitir_do_passo_e_bloquear_unido(self):
        self.assertEqual(rr.regra_efetiva(EXEMPLO, "plan"), {"permitir": ["leitura", "vvbuilder_pipeline_*"],
                                                            "bloquear": ["install_plugins", "app_settings"]})
        self.assertEqual(rr.regra_efetiva(EXEMPLO, "code")["bloquear"], ["install_plugins", "app_settings", "plugin:vvpost-prototipos/*"])

    def test_sem_permitir_no_passo_cai_no_todos_depois_none(self):
        self.assertEqual(rr.regra_efetiva(EXEMPLO, "fix"), {"permitir": None, "bloquear": ["install_plugins", "app_settings"]})
        f = {"todos": {"permitir": ["leitura"]}, "fix": {"bloquear": ["x"]}}
        self.assertEqual(rr.regra_efetiva(f, "fix"), {"permitir": ["leitura"], "bloquear": ["x"]})

    def test_spec_cai_em_code_depois_em_todos(self):
        self.assertEqual(rr.regra_efetiva(EXEMPLO, "spec")["permitir"], ["contrato", "docs"])
        sem_spec = {k: v for k, v in EXEMPLO.items() if k != "spec"}
        self.assertEqual(rr.regra_efetiva(sem_spec, "spec"), rr.regra_efetiva(sem_spec, "code"))
        self.assertEqual(rr.regra_efetiva({"todos": {"permitir": ["docs"]}}, "spec"), {"permitir": ["docs"], "bloquear": []})

    def test_etapa_pela_chave(self):
        for key, step, e in (("spec", "code", "spec"), ("spec-r2", "code", "spec"), ("fix-3", "fix", "fix"), ("critique-1", "critique", "critique"),
                             ("turno-4", "conversa", "conversa"), ("gates-1", "gates", "critique"), ("plan-criterio", "plan", "plan"),
                             ("discover", "plan", "plan"), ("deliver", "deliver", None), (None, None, None)):
            self.assertEqual(rr.etapa(key, step), e, key)


class Casamento(unittest.TestCase):
    def test_padroes(self):
        self.assertTrue(rr.casa("*", "qualquer"))
        self.assertTrue(rr.casa("vvbuilder_*", "vvbuilder_pipeline_status"))
        self.assertTrue(rr.casa("*_docs*", "export_docs"))
        self.assertTrue(rr.casa("*_docs*", "get_docs_project"))
        self.assertFalse(rr.casa("vvbuilder_*", "get_source"))
        self.assertTrue(rr.casa("leitura", "get_source"))
        self.assertFalse(rr.casa("leitura", "execute_flow"))
        self.assertTrue(rr.casa("contrato", "execute_flow"))
        self.assertFalse(rr.casa("relay:*", "get_source"))

    def test_plugin_pelo_prefixo_do_vvpost(self):
        self.assertEqual(rr.namespace_do_plugin("vvpost-vvbuilder"), "vvbuilder")
        self.assertTrue(rr.casa("plugin:vvpost-vvbuilder/*", "vvbuilder_claim_task"))
        self.assertTrue(rr.casa("plugin:vvpost-vvbuilder/pegar-tarefa", "vvbuilder_claim_task"))
        self.assertFalse(rr.casa("plugin:vvpost-vvbuilder/pegar-tarefa", "vvbuilder_submit_task"))
        self.assertTrue(rr.casa("plugin:vvpost-prototipos/*", "prototipos_abrir"))
        self.assertFalse(rr.casa("plugin:vvpost-prototipos/*", "vvbuilder_submit_task"))

    def test_bloquear_vence_e_permitir_so_de_relay_nao_restringe(self):
        regra = rr.regra_efetiva(EXEMPLO, "code")
        self.assertTrue(rr.ferramenta_permitida("edit_project", regra))
        self.assertFalse(rr.ferramenta_permitida("install_plugins", regra))
        self.assertFalse(rr.ferramenta_permitida("prototipos_abrir", regra))
        plan = rr.regra_efetiva(EXEMPLO, "plan")
        self.assertTrue(rr.ferramenta_permitida("vvbuilder_pipeline_status", plan))
        self.assertFalse(rr.ferramenta_permitida("execute_flow", plan))
        self.assertTrue(rr.ferramenta_permitida("execute_flow", {"permitir": ["relay:ler"], "bloquear": []}))
        self.assertTrue(rr.ferramenta_permitida("o_que_for", None))

    def test_listagem_filtrada(self):
        texto = "## vvpost\n- get_source: lê\n- execute_flow: roda\n- install_plugins: instala\n## canal\n- perguntar: pergunta"
        saida = rr.filtrar_listagem(texto, rr.regra_efetiva(EXEMPLO, "critique"))
        self.assertIn("- get_source: lê", saida)
        self.assertIn("- execute_flow: roda", saida)
        self.assertNotIn("install_plugins", saida)
        self.assertNotIn("perguntar", saida)
        self.assertIn("## canal", saida)
        self.assertIn("2 ferramenta(s) fora das regras", saida)
        self.assertEqual(rr.filtrar_listagem(texto, None), texto)


KITS = [{"ferramenta": "vv-blender", "plugin": "vvpost-ferramenta-blender", "uso": "render e script"},
        {"ferramenta": "blender", "plugin": "vvpost-ferramenta-blender", "uso": "o binário"},
        {"ferramenta": "ffmpeg", "plugin": "vvpost-ferramenta-midia", "uso": "converte"},
        {"ferramenta": "sem-plugin", "plugin": None, "uso": "de uma pasta escolhida"}]


class Kits(unittest.TestCase):
    """As ferramentas de kit (os plugins de ferramenta no worker) pela regra da esteira, pelo plugin que as traz."""

    def test_o_plugin_libera_e_bloqueia_as_ferramentas_dele(self):
        so_blender = {"permitir": ["plugin:vvpost-ferramenta-blender/*"], "bloquear": []}
        self.assertTrue(rr.kit_permitido("vv-blender", "vvpost-ferramenta-blender", so_blender))
        self.assertTrue(rr.kit_permitido("blender", "vvpost-ferramenta-blender", so_blender))
        self.assertFalse(rr.kit_permitido("ffmpeg", "vvpost-ferramenta-midia", so_blender))
        self.assertFalse(rr.kit_permitido("sem-plugin", None, so_blender))
        # Um executável só, pelo nome (com - ou _); bloquear vence; * vale para todas.
        um = {"permitir": ["plugin:vvpost-ferramenta-blender/vv_blender"], "bloquear": []}
        self.assertTrue(rr.kit_permitido("vv-blender", "vvpost-ferramenta-blender", um))
        self.assertFalse(rr.kit_permitido("blender", "vvpost-ferramenta-blender", um))
        tudo_menos = {"permitir": ["*"], "bloquear": ["plugin:vvpost-ferramenta-midia/*"]}
        self.assertFalse(rr.kit_permitido("ffmpeg", "vvpost-ferramenta-midia", tudo_menos))
        self.assertTrue(rr.kit_permitido("sem-plugin", None, tudo_menos))
        self.assertFalse(rr.kit_permitido("vv-blender", "vvpost-ferramenta-blender", {"permitir": ["*"], "bloquear": ["*"]}))

    def test_so_liberado_entra_nome_de_ferramenta_e_perfil_nao_casam_com_kit(self):
        # O Victor, 18/12: plugin só opera "desde que esteja liberado na esteira". Sem regra, nada de kit.
        self.assertFalse(rr.kit_permitido("vv-blender", "vvpost-ferramenta-blender", {"permitir": ["leitura", "vvbuilder_*"], "bloquear": []}))
        self.assertFalse(rr.kit_permitido("vv-blender", "vvpost-ferramenta-blender", {"permitir": ["relay:mcp_chamar"], "bloquear": []}))
        self.assertFalse(rr.kit_permitido("vv-blender", "vvpost-ferramenta-blender", {"bloquear": ["install_plugins"]}))
        self.assertFalse(rr.kit_permitido("vv-blender", "vvpost-ferramenta-blender", None))
        self.assertFalse(rr.kit_servidor_permitido(None, KITS))
        self.assertFalse(rr.kit_servidor_permitido(None, None))
        self.assertFalse(rr.kit_servidor_permitido({"permitir": ["*"], "bloquear": ["executar"]}, None))
        self.assertTrue(rr.kit_servidor_permitido({"permitir": ["plugin:vvpost-ferramenta-blender/*"]}, None))
        # Sem regra, a listagem do kit perde executar e ferramentas, e o resto fica.
        saida = rr.filtrar_listagem("## kit\n- executar: roda\n- ferramentas: lista\n## vvpost\n- get_source: lê", None, KITS)
        self.assertNotIn("executar", saida)
        self.assertIn("- get_source: lê", saida)

    def test_a_etapa_lista_as_ferramentas_de_kit_que_pode_usar(self):
        regra = {"permitir": ["plugin:vvpost-ferramenta-blender/*", "leitura"], "bloquear": []}
        kits = rr.da_etapa("code", regra, KITS)["acoes"]["ferramentas_do_passo"]["kits"]
        self.assertEqual([k["ferramenta"] for k in kits], ["vv-blender", "blender"])
        self.assertEqual(kits[0]["plugin"], "vvpost-ferramenta-blender")
        self.assertNotIn("kits", rr.da_etapa("code", regra)["acoes"]["ferramentas_do_passo"])  # worker sem a lista
        self.assertEqual(rr.da_etapa("code", None, KITS)["acoes"]["ferramentas_do_passo"]["kits"], [])
        self.assertEqual(len(rr.da_etapa("code", {"permitir": ["*"]}, KITS)["acoes"]["ferramentas_do_passo"]["kits"]), 4)

    def test_o_servidor_kit_aparece_com_alguma_ferramenta_liberada(self):
        self.assertTrue(rr.kit_servidor_permitido({"permitir": ["plugin:vvpost-ferramenta-blender/*"]}, KITS))
        self.assertFalse(rr.kit_servidor_permitido({"permitir": ["plugin:vvpost-ferramenta-aero/*"]}, KITS))
        self.assertFalse(rr.kit_servidor_permitido({"permitir": ["plugin:vvpost-ferramenta-blender/*"]}, []))
        # Sem a lista (um worker mais antigo), vale o nome executar, como antes.
        self.assertFalse(rr.kit_servidor_permitido({"permitir": ["leitura"]}, None))
        self.assertTrue(rr.kit_servidor_permitido({"permitir": ["*"]}, None))

    def test_listagem_do_kit_pelo_plugin(self):
        texto = "## kit\n- executar: roda\n- ferramentas: lista\n## vvpost\n- get_source: lê\n- execute_flow: roda"
        regra = {"permitir": ["plugin:vvpost-ferramenta-blender/*", "leitura"], "bloquear": []}
        saida = rr.filtrar_listagem(texto, regra, KITS)
        self.assertIn("- executar: roda", saida)
        self.assertIn("- get_source: lê", saida)
        self.assertNotIn("execute_flow", saida)
        saida = rr.filtrar_listagem(texto, {"permitir": ["leitura"], "bloquear": []}, KITS)
        self.assertNotIn("- executar", saida)
        self.assertIn("3 ferramenta(s) fora das regras", saida)


class Papel(unittest.TestCase):
    def test_nomes(self):
        for e, p in (("plan", "Planner"), ("spec", "Especificador"), ("code", "Coder"), ("fix", "Fixer"), ("critique", "Revisor"),
                     ("analyze", "Analista"), ("conversa", "Conversa"), (None, "Agente"), ("deliver", "Agente")):
            self.assertEqual(rr.papel(e), p)

    def test_documentacao_no_vvpost(self):
        for etapa in ('plan', 'spec', 'code'):
            self.assertIn('write_docs_page', rr.instrucoes(etapa))
            self.assertIn('Git do worker', rr.instrucoes(etapa))

    def test_instrucoes_curtas_e_resultado_no_entregar(self):
        for e in (*rr.CHAVES, None):
            self.assertLessEqual(len(rr.instrucoes(e)), rr.INSTRUCOES_MAX)
        for e in ("critique", "analyze"):
            self.assertIn("`resultado`", rr.instrucoes(e))
            self.assertEqual(rr.formato_entrega(e), {"resultado": "json"})
        self.assertEqual(rr.formato_entrega("code"), {})

    def test_quem_so_le_nao_escreve(self):
        for e in ("plan", "analyze", "critique"):
            tipos = rr.tipos_relay(e, None)
            self.assertNotIn("escrever", tipos)
            self.assertNotIn("trocar", tipos)
            self.assertIn("ler", tipos)
        for e in ("code", "fix", "spec", "conversa", None):
            self.assertEqual(rr.tipos_relay(e, None), list(rr.TIPOS))

    def test_itens_relay_mandam_e_bloquear_vence(self):
        self.assertEqual(rr.tipos_relay("plan", {"permitir": ["relay:ler", "relay:escrever", "leitura"], "bloquear": []}), ["ler", "escrever"])
        self.assertEqual(rr.tipos_relay("plan", {"permitir": ["relay:*"], "bloquear": ["relay:rodar"]}),
                         [t for t in rr.TIPOS if t != "rodar"])
        self.assertEqual(rr.tipos_relay("code", {"permitir": None, "bloquear": ["relay:mcp_chamar"]}),
                         [t for t in rr.TIPOS if t != "mcp_chamar"])
        self.assertEqual(rr.tipos_relay("code", {"permitir": None, "bloquear": ["relay:*"]}), [])
        # Só ferramentas em permitir: os tipos ficam no padrão do papel.
        self.assertEqual(rr.tipos_relay("code", {"permitir": ["leitura"], "bloquear": []}), list(rr.TIPOS))

    def test_da_etapa(self):
        d = rr.da_etapa("critique", rr.regra_efetiva(EXEMPLO, "critique"))
        self.assertEqual(d["papel"], "Revisor")
        self.assertEqual(d["acoes"]["ferramentas_do_passo"], {"permitir": ["leitura", "execute_flow", "execute_dry_run"],
                                                              "bloquear": ["install_plugins", "app_settings"]})
        self.assertEqual(rr.da_etapa("code", None)["acoes"]["ferramentas_do_passo"], {"permitir": None, "bloquear": []})


if __name__ == "__main__":
    unittest.main()

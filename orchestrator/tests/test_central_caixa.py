"""A caixa da central (plano chat central, fatia 5): o que as frentes mandam para a central pelo canal."""
import unittest
from unittest import mock

from app import canal, central_caixa


class Caixa(unittest.TestCase):
    def test_traz_as_novas_e_as_perguntas_abertas_para_a_central(self):
        with mock.patch.object(central_caixa, "avisar_estados"), mock.patch.object(central_caixa.db, "q", return_value=[{"id": 9}]) as q:
            self.assertEqual(central_caixa.get_caixa(desde=4), [{"id": 9}])
        sql, desde, limite = q.call_args.args
        self.assertIn("m.para = 'central'", sql)
        self.assertIn("m.estado = 'aberta'", sql)
        self.assertEqual((desde, limite), (4, central_caixa.LIMITE))

    def test_estado_novo_da_frente_da_central_vira_aviso_uma_vez(self):
        linhas = [{"id": 12, "title": "API de reservas", "status": "gates_failed", "current_step": "gates", "chave": "estado:gates_failed:0:gates"}]
        with mock.patch.object(central_caixa.db, "q", side_effect=[linhas, None]) as q, \
                mock.patch.object(central_caixa, "avisar_paradas", return_value=0):
            self.assertEqual(central_caixa.avisar_estados(), 1)
        select, insert = q.call_args_list
        self.assertIn("j.origem = %s", select.args[0])
        self.assertIn("NOT EXISTS", select.args[0])
        # Regressão do terceiro aceite: depois de pedir mudança, a frente volta a esperar aprovação no mesmo passo e com
        # as mesmas tentativas; a contagem de tarefas muda a chave e o aviso sai de novo.
        self.assertIn("count(*) FROM tasks t WHERE t.job_id = j.id", select.args[0])
        self.assertEqual(select.args[1], "central")
        self.assertIn("paused", select.args[2])
        job, passo, texto, chave = insert.args[1:]
        self.assertEqual((job, passo, chave), (12, "gates", "estado:gates_failed:0:gates"))
        self.assertTrue(texto.startswith("#12 API de reservas: parou com gates falhando no passo gates."))
        self.assertIn("vvbuilder_job { id: 12, eventos: true }", texto)

    def test_fim_da_frente_vem_com_o_resumo(self):
        """C4: a frente que terminou avisa sozinha, com o score e a entrega, e a central não precisa consultar."""
        texto = central_caixa.aviso({"id": 7, "title": "Agenda", "status": "delivered", "score": 92, "pr_url": None,
                                     "branch": "vvbuilder/job-7"})
        self.assertEqual(texto, "#7 Agenda: terminou e entregou (score 92, vvbuilder/job-7). Junte a entrega quando ela chegar "
                                "(vvbuilder/principal) e siga o plano")
        self.assertIn("delivered", central_caixa.AVISOS)
        self.assertIn("cancelled", central_caixa.AVISOS)

    def test_falha_vem_com_a_classe_e_o_ultimo_erro(self):
        r = {"id": 8, "title": "Salas", "status": "failed", "current_step": "code", "erro": "worker  caiu\n no meio"}
        self.assertTrue(central_caixa.aviso(r).endswith("Classe da falha: esteira. Último erro: worker caiu no meio"))
        infra = central_caixa.aviso({**r, "falha_infra": "docker fora"})
        self.assertIn("Classe da falha: infraestrutura. Último erro: docker fora", infra)
        teto = central_caixa.aviso({"id": 9, "title": "x", "status": "budget_exceeded"})
        self.assertTrue(teto.endswith("Classe da falha: teto"))

    def test_frente_parada_ganha_conferencias_com_espera_dobrada(self):
        """C4: 30 min, mais 1 h, mais 2 h sem evento; no máximo três, e cada degrau uma vez só."""
        def rodar(minutos, ja=False):
            linhas = [{"id": 5, "title": "API", "current_step": "code", "ultimo": 77, "minutos": minutos}]
            with mock.patch.object(central_caixa.db, "q", side_effect=[linhas, None]) as q, \
                    mock.patch.object(central_caixa.db, "one", return_value={"?column?": 1} if ja else None):
                n = central_caixa.avisar_paradas()
            return n, q.call_args_list

        n, chamadas = rodar(20)
        self.assertEqual((n, len(chamadas)), (0, 1))
        self.assertIn("j.origem = %s", chamadas[0].args[0])
        self.assertEqual(chamadas[0].args[2], ["running", "queued"])
        n, chamadas = rodar(45)
        self.assertEqual(n, 1)
        job, passo, texto, chave = chamadas[1].args[1:]
        self.assertEqual((job, passo, chave), (5, "code", "parada:77:1"))
        self.assertIn("conferência 1 de 3", texto)
        self.assertIn("não consulte de novo", texto)
        n, chamadas = rodar(100)
        self.assertEqual(chamadas[1].args[4], "parada:77:2")
        n, chamadas = rodar(600)
        self.assertEqual(chamadas[1].args[4], "parada:77:3")
        self.assertIn("última conferência automática", chamadas[1].args[3])
        # O degrau já avisado não sai de novo.
        n, chamadas = rodar(600, ja=True)
        self.assertEqual((n, len(chamadas)), (0, 1))

    def test_a_caixa_avisa_os_estados_antes_de_ler(self):
        with mock.patch.object(central_caixa, "avisar_estados") as avisar, mock.patch.object(central_caixa.db, "q", return_value=[]):
            central_caixa.get_caixa(desde=0)
        avisar.assert_called_once()

    def test_resposta_da_central_sai_como_central_e_a_da_pessoa_como_pessoa(self):
        for por, de in (("central", "central"), ("central:vvpost", "central"), ("vvpost", "pessoa:vvpost"), ("", "pessoa")):
            with mock.patch.object(canal, "escrever", return_value={"id": 7}), mock.patch.object(canal.db, "q") as q, \
                    mock.patch.object(canal, "nota_da_pessoa"):
                canal.pessoa_postar(3, canal.PessoaInput(texto="use Postgres", responde_a=5, por=por))
            self.assertEqual(q.call_args.args[1:], (de, 7), por)


class EntreFrentes(unittest.TestCase):
    """Uma frente fala com outra pelo número (job:<n>): a cópia vai ao canal de lá e a resposta volta à origem."""

    def test_pergunta_para_outra_frente_vira_copia_aberta_la(self):
        with mock.patch.object(canal.db, "one", return_value={"?column?": 1}), mock.patch.object(canal, "postar") as postar:
            canal.entre_frentes(12, 45, canal.MensagemInput(passo="code", texto="qual o nome da tabela?", para="job:13", tipo="pergunta"), "pergunta", None)
        args, kw = postar.call_args
        self.assertEqual(args[:5], (13, None, "job:12:coder", "pergunta", "qual o nome da tabela?"))
        self.assertEqual((kw["estado"], kw["espelho"]), ("aberta", "job:12:45"))

    def test_nao_copia_para_si_nem_para_frente_que_nao_existe(self):
        with mock.patch.object(canal.db, "one", return_value=None), mock.patch.object(canal, "postar") as postar:
            canal.entre_frentes(12, 45, canal.MensagemInput(texto="x", para="job:12"), "texto", None)
            canal.entre_frentes(12, 45, canal.MensagemInput(texto="x", para="job:99"), "texto", None)
        postar.assert_not_called()

    def test_resposta_a_copia_volta_a_origem_e_fecha_a_pergunta(self):
        uns = [{"espelho": "job:12:45"}, {"id": 80}]
        with mock.patch.object(canal.db, "one", side_effect=lambda *a: uns.pop(0)) as one, mock.patch.object(canal.db, "q") as q:
            canal.entre_frentes(13, 70, canal.MensagemInput(passo="plan", texto="pedidos", responde_a=66), "resposta", 66)
        insert = one.call_args_list[1].args
        self.assertEqual(insert[1:], (12, "job:13:planner", "pedidos", [], 45, "job:13:70"))
        self.assertEqual(q.call_args.args[1:], ("respondida", 45, 12))

    def test_a_copia_de_outra_frente_entra_no_prompt_e_a_da_esteira_nao(self):
        self.assertFalse(canal._copia_da_esteira({"espelho": "job:12:45"}))
        self.assertTrue(canal._copia_da_esteira({"espelho": "passagem"}))
        self.assertFalse(canal._copia_da_esteira({"espelho": None}))

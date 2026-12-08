"""O passo que caiu porque o orquestrador ficou fora do ar (worker main.erro_do_passo) conta como máquina, não como
código (DW3, 04/11: o fix-2 do 420 caiu com "<urlopen error [Errno 111] Connection refused>" no reinício do orquestrador
e o item abriu o 422 do zero). Com o banco de teste:

    cd orchestrator && python3 -m unittest discover tests
"""

import unittest

from app import db, projetos

from tests import test_drenagem

ERRO = "infraestrutura: o orquestrador ficou fora do ar durante o passo (<urlopen error [Errno 111] Connection refused>)"


class OrquestradorFora(unittest.TestCase):
    def setUp(self):
        test_drenagem.Drenagem.setUp(self)
        self.addCleanup(test_drenagem.Drenagem.tearDown, self)

    def test_conta_como_maquina(self):
        jid = test_drenagem.Drenagem.task(self)
        db.q("UPDATE tasks SET status = 'failed', error = %s WHERE job_id = %s", ERRO, jid)
        db.q("UPDATE jobs SET status = 'failed' WHERE id = %s", jid)
        self.assertEqual(projetos.falha_por_tempo(jid), ERRO)
        # O erro do código continua sendo do item.
        db.q("UPDATE tasks SET error = 'gates falharam' WHERE job_id = %s", jid)
        self.assertIsNone(projetos.falha_por_tempo(jid))


if __name__ == "__main__":
    unittest.main()

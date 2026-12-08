"""A mídia das evidências servida pelo painel (api_jobs.get_artifact): só os tipos que o worker aceita, com o tipo deles e
o nome limpo. Sem banco:

    cd orchestrator && python3 -m unittest discover tests
"""

import base64
import unittest
from unittest import mock


class Midia(unittest.TestCase):
    def get(self, nome, conteudo, kind="midia"):
        from app import api_jobs, db
        with mock.patch.object(db, "one", return_value={"name": nome, "kind": kind, "content": conteudo}):
            return api_jobs.get_artifact(1, 2)

    def test_video_com_o_tipo_dele(self):
        r = self.get('multi"player.mp4', "data:video/mp4;base64," + base64.b64encode(b"\0\0\0\x18ftyp").decode())
        self.assertEqual(r.media_type, "video/mp4")
        self.assertEqual(r.body, b"\0\0\0\x18ftyp")
        self.assertIn('filename="multi_player.mp4"', r.headers["content-disposition"])
        self.assertEqual(r.headers["x-content-type-options"], "nosniff")

    def test_tipo_fora_da_lista_vira_texto(self):
        r = self.get("x.html", "data:text/html;base64," + base64.b64encode(b"<script>").decode())
        self.assertTrue(r.media_type.startswith("text/plain"))


if __name__ == "__main__":
    unittest.main()

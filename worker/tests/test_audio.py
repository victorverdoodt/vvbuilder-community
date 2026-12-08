"""Voz e música pelo portão (audio.py, audio_mcp.py): a chave fica no worker, o teto por passo vale, o Suno é esperado pelo
record-info e o MCP grava só .mp3 dentro da pasta do job.

    cd worker && python3 -m unittest tests.test_audio
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
from unittest import mock

from vvbuilder_worker import audio, audio_mcp, gateway

MP3 = b"ID3" + b"\0" * 200
VOZES = {"voices": [{"voice_id": "abcdefghijklmnopqrst", "name": "Amanda", "labels": {"language": "pt"}}]}


def pedir_falso(respostas: list, vistos: list):
    """pedir() que devolve as respostas na ordem e anota (url, método, cabeçalhos, corpo)."""
    def pedir(url, metodo, cab, corpo, timeout):
        vistos.append((url, metodo, cab, json.loads(corpo) if corpo else None))
        status, tipo, raw = respostas.pop(0)
        return status, tipo, raw if isinstance(raw, bytes) else json.dumps(raw).encode()
    return pedir


class Voz(unittest.TestCase):
    def setUp(self):
        audio.configurar(1, 3)

    def test_sem_chave_nao_liga(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(audio.ligado())
            self.assertEqual(audio.atender(1, b'{"acao": "voz", "texto": "oi"}', lambda *a: (200, "", b""))[0], 503)
            self.assertNotIn("VVBUILDER_AUDIO_URL", gateway.sandbox_env(1, "http://portao"))

    def test_voz_pelo_nome_com_a_chave_do_worker(self):
        vistos: list = []
        pedir = pedir_falso([(200, "application/json", VOZES), (200, "audio/mpeg", MP3)], vistos)
        with mock.patch.dict(os.environ, {"ELEVENLABS_API_KEY": "xi-segredo"}):
            self.assertTrue(audio.ligado())
            self.assertIn("xi-segredo", gateway.segredos(1))
            self.assertTrue(gateway.sandbox_env(1, "http://portao")["VVBUILDER_AUDIO_URL"].startswith("http://portao/audio/"))
            status, out = audio.atender(1, json.dumps({"acao": "voz", "texto": "Olá, mundo", "voz": "amanda"}).encode(), pedir)
        self.assertEqual(status, 200, out)
        self.assertEqual(base64.b64decode(out["audio"]), MP3)
        self.assertEqual((out["provedor"], out["voz"], out["caracteres"]), ("elevenlabs", "abcdefghijklmnopqrst", 10))
        url, metodo, cab, corpo = vistos[1]
        self.assertTrue(url.startswith(audio.ELEVENLABS + "/v1/text-to-speech/abcdefghijklmnopqrst"))
        self.assertEqual((metodo, cab["xi-api-key"], corpo["model_id"]), ("POST", "xi-segredo", audio.MODELO_VOZ))

    def test_voz_desconhecida_texto_longo_e_teto(self):
        with mock.patch.dict(os.environ, {"ELEVENLABS_API_KEY": "k"}):
            status, out = audio.atender(1, json.dumps({"acao": "voz", "texto": "oi", "voz": "ninguem"}).encode(),
                                        pedir_falso([(200, "application/json", VOZES)], []))
            self.assertEqual(status, 400)
            self.assertIn("vozes()", out["erro"])
            status, out = audio.atender(1, json.dumps({"acao": "voz", "texto": "x" * 6000}).encode(), pedir_falso([], []))
            self.assertEqual(status, 400)
            status, out = audio.atender(1, json.dumps({"acao": "voz", "texto": "oi"}).encode(), pedir_falso([(200, "application/json", VOZES), (500, "application/json", {"detail": {"message": "quota"}})], []))
            self.assertEqual((status, "quota" in out["erro"]), (502, True))
            # Três chamadas gastas: a quarta bate no teto do passo.
            status, out = audio.atender(1, json.dumps({"acao": "voz", "texto": "oi"}).encode(), pedir_falso([], []))
            self.assertEqual(status, 429)

    def test_relatar_vira_execucao_do_passo(self):
        with mock.patch.dict(os.environ, {"ELEVENLABS_API_KEY": "k"}):
            audio.atender(1, json.dumps({"acao": "voz", "texto": "Olá"}).encode(), pedir_falso([(200, "application/json", VOZES), (200, "audio/mpeg", MP3)], []))
        runs = []
        uso = audio.relatar(1, runs.append)
        self.assertEqual(uso["elevenlabs/eleven_multilingual_v2"]["caracteres"], 3)
        self.assertEqual((runs[0]["agent"], runs[0]["turns"], runs[0]["usage"]["input"]), ("audio", 1, 0))
        self.assertEqual(audio.relatar(1, runs.append), {})


class Musica(unittest.TestCase):
    def setUp(self):
        audio.configurar(2)

    def test_suno_espera_o_record_info_e_baixa_a_faixa(self):
        vistos: list = []
        pedir = pedir_falso([(200, "application/json", {"code": 200, "data": {"taskId": "t1"}}),
                             (200, "application/json", {"code": 200, "data": {"status": "PENDING"}}),
                             (200, "application/json", {"code": 200, "data": {"status": "SUCCESS", "response": {"sunoData": [
                                 {"audioUrl": "https://cdn.exemplo/t1.mp3", "duration": 61.2, "title": "Dark"}]}}}),
                             (200, "audio/mpeg", MP3)], vistos)
        with mock.patch.dict(os.environ, {"SUNO_API_KEY": "suno-k", "ELEVENLABS_API_KEY": "k"}):
            status, out = audio.atender(2, json.dumps({"acao": "musica", "descricao": "synth sombrio", "duracao_s": 60}).encode(), pedir, dormir=lambda s: None)
        self.assertEqual(status, 200, out)
        self.assertEqual((out["provedor"], out["titulo"], out["duracao_s"], out["tarefa"]), ("suno", "Dark", 61.2, "t1"))
        self.assertEqual(vistos[0][0], audio.SUNO + "/api/v1/generate")
        self.assertEqual(vistos[0][2]["Authorization"], "Bearer suno-k")
        self.assertEqual(vistos[0][3]["instrumental"], True)
        self.assertIn("taskId=t1", vistos[1][0])
        self.assertEqual(vistos[3][0], "https://cdn.exemplo/t1.mp3")

    def test_suno_que_falha_e_sem_suno_a_elevenlabs(self):
        with mock.patch.dict(os.environ, {"SUNO_API_KEY": "suno-k"}):
            status, out = audio.atender(2, json.dumps({"acao": "musica", "descricao": "x"}).encode(),
                                        pedir_falso([(200, "application/json", {"data": {"taskId": "t2"}}),
                                                     (200, "application/json", {"data": {"status": "CREATE_TASK_FAILED", "errorMessage": "sem créditos"}})], []),
                                        dormir=lambda s: None)
            self.assertEqual((status, "sem créditos" in out["erro"]), (502, True))
        vistos: list = []
        with mock.patch.dict(os.environ, {"ELEVENLABS_API_KEY": "k"}, clear=True):
            status, out = audio.atender(2, json.dumps({"acao": "musica", "descricao": "piano calmo", "duracao_s": 30, "instrumental": False}).encode(),
                                        pedir_falso([(200, "audio/mpeg", MP3)], vistos))
        self.assertEqual((status, out["provedor"], out["modelo"]), (200, "elevenlabs", "eleven_music"))
        self.assertEqual(vistos[0][3], {"prompt": "piano calmo", "music_length_ms": 30000, "force_instrumental": False})


class Mcp(unittest.TestCase):
    def test_grava_so_mp3_dentro_da_pasta_do_job(self):
        d = tempfile.mkdtemp()
        with mock.patch.object(audio_mcp, "chamar", return_value={"audio": base64.b64encode(MP3).decode(), "provedor": "elevenlabs",
                                                                   "modelo": "m", "voz": "v", "caracteres": 3}):
            r = audio_mcp.responder({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "voz", "arguments": {"texto": "Olá", "saida": "voz/c1.mp3"}}}, d)
            saida = json.loads(r["result"]["content"][0]["text"])
            self.assertEqual(saida["bytes"], len(MP3))
            with open(os.path.join(d, "voz", "c1.mp3"), "rb") as f:
                self.assertEqual(f.read(), MP3)
            r = audio_mcp.responder({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "voz", "arguments": {"texto": "Olá", "saida": "../x.mp3"}}}, d)
            self.assertTrue(r["result"]["isError"])
            r = audio_mcp.responder({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "musica", "arguments": {"descricao": "x", "saida": "t.wav"}}}, d)
            self.assertIn(".mp3", r["result"]["content"][0]["text"])
        with mock.patch.dict(os.environ, {}, clear=True):
            r = audio_mcp.responder({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "vozes", "arguments": {}}}, d)
            self.assertIn("não está ligado", r["result"]["content"][0]["text"])
        self.assertEqual([t["name"] for t in audio_mcp.responder({"jsonrpc": "2.0", "id": 5, "method": "tools/list"}, d)["result"]["tools"]], ["vozes", "voz", "musica"])


if __name__ == "__main__":
    unittest.main()

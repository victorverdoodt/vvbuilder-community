"""Voz e música pelo portão: o MCP audio (audio_mcp.py) pede, e a rota /audio/<token do job> do portão (gateway.py) chama a
ElevenLabs (voz) e o Suno (música) com as chaves do worker, devolvendo o áudio para a pasta do job.

O sandbox não tem internet e nunca vê a chave; o pedido vai com o token do job, como a visão (visao.py). O caso é a
entrega de vídeo: a narração final e a trilha vêm de serviços pagos, e a esteira precisa oferecê-los a qualquer modelo
sem o agente ganhar saída nem segredo. Cada chamada custa dinheiro, então há teto por passo e tudo entra no registro do
job (relatar), como execução do agente "audio".

    voz        ELEVENLABS_API_KEY; POST /v1/text-to-speech/<voz> (até MAX_CARACTERES por chamada), modelo MODELO_VOZ
               (eleven_multilingual_v2, ou o que o agente pedir); a voz vem pelo nome ou pelo id (GET /v1/voices), e sem
               voz pedida vale a primeira da conta
    música     SUNO_API_KEY e SUNO_API_URL: o Suno não tem API pública oficial; o portão fala o contrato das APIs
               compatíveis (api.sunoapi.org: POST /api/v1/generate, GET /api/v1/generate/record-info?taskId=), com espera
               até MUSICA_ESPERA_S. Sem chave do Suno, a música vai pela ElevenLabs (POST /v1/music), que tem a mesma
               chave da voz
    teto       TETO chamadas por passo (40); o projeto pode pôr menos (audio_max)
    tamanho    até MAX_AUDIO_BYTES por arquivo devolvido
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
import urllib.parse
from typing import Callable

ELEVENLABS = "https://api.elevenlabs.io"
SUNO = os.environ.get("SUNO_API_URL") or "https://api.sunoapi.org"
MODELO_VOZ = "eleven_multilingual_v2"
MODELO_MUSICA_SUNO = "V4_5"
# A API do Suno exige um callBackUrl; o portão não recebe chamada de fora e espera pelo record-info, então vai um inerte.
SUNO_CALLBACK = "https://localhost/vvbuilder-sem-callback"
TETO = 40
MAX_CARACTERES = 5000
MAX_AUDIO_BYTES = 25 * 1024 * 1024
MUSICA_MAX_S = 300
MUSICA_ESPERA_S = 300
MUSICA_INTERVALO_S = 10
VOZES_MAX = 40

# pedir(url, metodo, cabeçalhos, corpo ou None, timeout) -> (status, content-type, bytes). O portão a fornece (sai com a
# chave, pelo proxy da máquina).
Pedir = Callable[[str, str, dict, bytes | None, float], tuple[int, str, bytes]]

_lock = threading.Lock()
_jobs: dict[int, dict] = {}


def chaves() -> dict[str, str | None]:
    return {"elevenlabs": os.environ.get("ELEVENLABS_API_KEY") or None, "suno": os.environ.get("SUNO_API_KEY") or None}


def ligado() -> bool:
    """O worker tem alguma chave de áudio (o sandbox_env só põe a URL quando sim)."""
    return any(chaves().values())


def segredos() -> list[str]:
    return [k for k in chaves().values() if k]


def configurar(job_id: int, maximo: int | None = None) -> None:
    with _lock:
        _jobs[job_id] = {"chamadas": 0, "uso": {}, "inicio": time.time(), "maximo": min(maximo, TETO) if isinstance(maximo, int) and maximo > 0 else TETO}


def _ler(status: int, tipo: str, corpo: bytes):
    if "json" in (tipo or "") or (corpo[:1] in (b"{", b"[") and "audio" not in (tipo or "")):
        try:
            return json.loads(corpo)
        except ValueError:
            return corpo[:300].decode("utf-8", "replace")
    return corpo


def _erro(resposta) -> str:
    if isinstance(resposta, dict):
        d = resposta.get("detail") or resposta.get("msg") or resposta.get("message") or resposta.get("error") or resposta
        return str(d.get("message") if isinstance(d, dict) and d.get("message") else d)[:300]
    return str(resposta)[:300]


# ------------------------------------------------------------------ ElevenLabs

def _eleven(pedir: Pedir, metodo: str, caminho: str, corpo: dict | None, chave: str, timeout: float = 120):
    cab = {"xi-api-key": chave, "Accept": "application/json, audio/mpeg"}
    if corpo is not None:
        cab["Content-Type"] = "application/json"
    status, tipo, raw = pedir(ELEVENLABS + caminho, metodo, cab, json.dumps(corpo).encode() if corpo is not None else None, timeout)
    return status, _ler(status, tipo, raw)


def vozes(pedir: Pedir, chave: str) -> tuple[int, dict]:
    status, r = _eleven(pedir, "GET", "/v1/voices", None, chave, 60)
    if status != 200 or not isinstance(r, dict):
        return 502, {"erro": f"a ElevenLabs respondeu {status}: {_erro(r)}"}
    lista = [{"id": v.get("voice_id"), "nome": v.get("name"), "rotulos": v.get("labels") or {}} for v in (r.get("voices") or [])[:VOZES_MAX]]
    return 200, {"vozes": lista}


def _voice_id(pedir: Pedir, chave: str, voz: str | None) -> str:
    voz = (voz or "").strip()
    status, r = vozes(pedir, chave)
    if status != 200:
        raise ValueError(r["erro"])
    lista = r["vozes"]
    if not voz:
        if not lista:
            raise ValueError("a conta da ElevenLabs não tem vozes")
        return str(lista[0]["id"])
    for v in lista:
        if voz in (v.get("id"), v.get("nome")) or str(v.get("nome") or "").lower() == voz.lower():
            return str(v["id"])
    if len(voz) >= 16 and voz.isalnum():
        return voz  # um id de voz que a listagem não traz (voz compartilhada)
    raise ValueError(f"voz {voz!r} não existe na conta; vozes() lista as disponíveis")


def falar(pedir: Pedir, chave: str, texto: str, voz: str | None, modelo: str | None) -> tuple[int, dict]:
    if not texto or len(texto) > MAX_CARACTERES:
        return 400, {"erro": f"texto: de 1 a {MAX_CARACTERES} caracteres por chamada (divida por cena)"}
    try:
        vid = _voice_id(pedir, chave, voz)
    except ValueError as e:
        return 400, {"erro": str(e)}
    corpo = {"text": texto, "model_id": modelo or MODELO_VOZ}
    status, r = _eleven(pedir, "POST", f"/v1/text-to-speech/{urllib.parse.quote(vid)}?output_format=mp3_44100_128", corpo, chave, 180)
    if status != 200 or not isinstance(r, bytes):
        return 502, {"erro": f"a ElevenLabs respondeu {status}: {_erro(r)}"}
    if len(r) > MAX_AUDIO_BYTES:
        return 502, {"erro": f"áudio com {len(r)} bytes, acima de {MAX_AUDIO_BYTES}"}
    return 200, {"audio": base64.b64encode(r).decode(), "mime": "audio/mpeg", "provedor": "elevenlabs", "modelo": corpo["model_id"],
                 "voz": vid, "caracteres": len(texto)}


def musica_eleven(pedir: Pedir, chave: str, descricao: str, duracao_s: int, instrumental: bool) -> tuple[int, dict]:
    corpo = {"prompt": descricao, "music_length_ms": duracao_s * 1000, "force_instrumental": instrumental}
    status, r = _eleven(pedir, "POST", "/v1/music?output_format=mp3_44100_128", corpo, chave, 300)
    if status != 200 or not isinstance(r, bytes):
        return 502, {"erro": f"a ElevenLabs (música) respondeu {status}: {_erro(r)}"}
    if len(r) > MAX_AUDIO_BYTES:
        return 502, {"erro": f"áudio com {len(r)} bytes, acima de {MAX_AUDIO_BYTES}"}
    return 200, {"audio": base64.b64encode(r).decode(), "mime": "audio/mpeg", "provedor": "elevenlabs", "modelo": "eleven_music",
                 "duracao_s": duracao_s}


# ------------------------------------------------------------------ Suno (API compatível)

def _suno(pedir: Pedir, metodo: str, caminho: str, corpo: dict | None, chave: str, timeout: float = 60):
    cab = {"Authorization": f"Bearer {chave}", "Accept": "application/json"}
    if corpo is not None:
        cab["Content-Type"] = "application/json"
    status, tipo, raw = pedir(SUNO + caminho, metodo, cab, json.dumps(corpo).encode() if corpo is not None else None, timeout)
    return status, _ler(status, tipo, raw)


def _faixas(dados) -> list[dict]:
    """As faixas prontas numa resposta de record-info, nos formatos que as APIs compatíveis usam."""
    if isinstance(dados, dict):
        resp = dados.get("response") if isinstance(dados.get("response"), dict) else dados
        for chave in ("sunoData", "data", "clips", "items"):
            if isinstance(resp.get(chave), list):
                return [x for x in resp[chave] if isinstance(x, dict)]
    return dados if isinstance(dados, list) else []


def musica_suno(pedir: Pedir, chave: str, descricao: str, duracao_s: int, instrumental: bool, dormir: Callable[[float], None] = time.sleep) -> tuple[int, dict]:
    corpo = {"prompt": descricao, "customMode": False, "instrumental": instrumental, "model": MODELO_MUSICA_SUNO,
             "callBackUrl": SUNO_CALLBACK}
    status, r = _suno(pedir, "POST", "/api/v1/generate", corpo, chave)
    tarefa = (r.get("data") or {}).get("taskId") if isinstance(r, dict) and isinstance(r.get("data"), dict) else None
    if status != 200 or not tarefa:
        return 502, {"erro": f"o Suno respondeu {status}: {_erro(r)}"}
    fim = time.time() + MUSICA_ESPERA_S
    while True:
        dormir(MUSICA_INTERVALO_S)
        status, r = _suno(pedir, "GET", f"/api/v1/generate/record-info?taskId={urllib.parse.quote(str(tarefa))}", None, chave)
        dados = (r.get("data") or {}) if isinstance(r, dict) else {}
        estado = str(dados.get("status") or "").upper()
        prontas = [f for f in _faixas(dados) if f.get("audioUrl") or f.get("audio_url") or f.get("sourceAudioUrl")]
        if prontas and estado in ("SUCCESS", "COMPLETE", "COMPLETED", "FIRST_SUCCESS", ""):
            break
        if "FAIL" in estado or "ERROR" in estado or status >= 400:
            return 502, {"erro": f"o Suno falhou ({estado or status}): {_erro(dados.get('errorMessage') or r)}"}
        if time.time() > fim:
            return 504, {"erro": f"o Suno não terminou em {MUSICA_ESPERA_S} s (tarefa {tarefa}); tente de novo mais tarde"}
    faixa = prontas[0]
    url = faixa.get("audioUrl") or faixa.get("audio_url") or faixa.get("sourceAudioUrl")
    u = urllib.parse.urlsplit(str(url))
    if u.scheme != "https" or not u.hostname:
        return 502, {"erro": "o Suno devolveu um endereço de áudio inválido"}
    status, tipo, raw = pedir(str(url), "GET", {"Accept": "audio/mpeg, */*"}, None, 180)
    if status != 200 or not raw or raw[:1] == b"{":
        return 502, {"erro": f"o áudio do Suno não baixou ({status})"}
    if len(raw) > MAX_AUDIO_BYTES:
        return 502, {"erro": f"áudio com {len(raw)} bytes, acima de {MAX_AUDIO_BYTES}"}
    dur = faixa.get("duration")
    return 200, {"audio": base64.b64encode(raw).decode(), "mime": "audio/mpeg", "provedor": "suno", "modelo": MODELO_MUSICA_SUNO,
                 "duracao_s": round(float(dur), 1) if isinstance(dur, (int, float)) else duracao_s, "titulo": faixa.get("title"),
                 "tarefa": tarefa}


# ------------------------------------------------------------------ o portão

def atender(job_id: int, corpo: bytes, pedir: Pedir, dormir: Callable[[float], None] = time.sleep) -> tuple[int, dict]:
    """O pedido do MCP ({"acao": vozes|voz|musica, ...}): (status HTTP, resposta). Conta a chamada no teto do passo e o uso."""
    try:
        pedido = json.loads(corpo or b"{}")
    except ValueError:
        return 400, {"erro": "corpo inválido"}
    acao = pedido.get("acao")
    k = chaves()
    if acao == "vozes":
        if not k["elevenlabs"]:
            return 503, {"erro": "o worker não tem ELEVENLABS_API_KEY"}
        return vozes(pedir, k["elevenlabs"])
    if acao not in ("voz", "musica"):
        return 400, {"erro": "acao: vozes, voz ou musica"}
    with _lock:
        job = _jobs.setdefault(job_id, {"chamadas": 0, "uso": {}, "inicio": time.time(), "maximo": TETO})
        if job["chamadas"] >= job["maximo"]:
            return 429, {"erro": f"limite de {job['maximo']} chamadas de áudio neste passo: reaproveite os arquivos já gerados"}
        job["chamadas"] += 1
    if acao == "voz":
        if not k["elevenlabs"]:
            return 503, {"erro": "o worker não tem ELEVENLABS_API_KEY"}
        status, out = falar(pedir, k["elevenlabs"], str(pedido.get("texto") or ""), pedido.get("voz"), pedido.get("modelo"))
    else:
        descricao = str(pedido.get("descricao") or "").strip()
        dur = pedido.get("duracao_s")
        dur = int(dur) if isinstance(dur, (int, float)) and 10 <= dur <= MUSICA_MAX_S else 60
        if not descricao or len(descricao) > 1000:
            return 400, {"erro": "descricao: de 1 a 1000 caracteres"}
        instrumental = pedido.get("instrumental") is not False
        if k["suno"]:
            status, out = musica_suno(pedir, k["suno"], descricao, dur, instrumental, dormir)
        elif k["elevenlabs"]:
            status, out = musica_eleven(pedir, k["elevenlabs"], descricao, dur, instrumental)
        else:
            return 503, {"erro": "o worker não tem SUNO_API_KEY nem ELEVENLABS_API_KEY"}
    if status == 200:
        with _lock:
            u = _jobs[job_id]["uso"].setdefault(f"{out['provedor']}/{out['modelo']}", {"chamadas": 0, "caracteres": 0, "segundos": 0})
            u["chamadas"] += 1
            u["caracteres"] += int(out.get("caracteres") or 0)
            u["segundos"] += int(out.get("duracao_s") or 0)
    return status, out


def relatar(job_id: int, report) -> dict:
    """Fim do passo: o uso vira uma execução do passo (agente "audio"), sem tokens, com o desfecho em caracteres e segundos."""
    with _lock:
        job = _jobs.pop(job_id, None)
    uso = (job or {}).get("uso") or {}
    if not uso:
        return {}
    chamadas = sum(u["chamadas"] for u in uso.values())
    desfecho = "; ".join(f"{m}: {u['chamadas']} chamada(s), {u['caracteres']} caracteres, {u['segundos']} s" for m, u in uso.items())
    zero = {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0}
    report({"agent": "audio", "model": next(iter(uso)) if len(uso) == 1 else None, "outcome": desfecho, "started": job["inicio"],
            "ended": time.time(), "turns": chamadas, "usage": zero, "models": {m: dict(zero) for m in uso}, "prompt": "audio",
            "audio": uso})
    return uso

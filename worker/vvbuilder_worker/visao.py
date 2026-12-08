"""Visão para o agente que só lê texto: o MCP visao (visao_mcp.py) manda um frame PNG do job e uma pergunta, e o portão
(gateway.py, rota /visao/<token do job>) pergunta a um modelo com visão e devolve o texto.

O caso é o benchmark do Digimon World 3: o DeepSeek, que não vê imagem, precisa navegar pela abertura, pelos menus e pela
criação do personagem com entradas de controle no emulador. O modelo do agente continua o mesmo; a visão é só uma
ferramenta, com o modelo dela:

    modelo      o modelo_visao do projeto (projetos.py), senão VVBUILDER_VISAO_MODELO (claude-haiku-5-5). "claude-*" vai
                pela API da Anthropic; "openrouter/<modelo>" pelo OpenRouter; "deepseek/<modelo>" pela API da DeepSeek;
                "nvidia/<modelo>" pelos modelos grátis da NVIDIA (nvidia/meta/llama-3.2-90b-vision-instruct leu cor e texto
                de um quadro de teste em 09/11, sem custo, no limite por minuto da chave); o resto pela API da OpenAI. A chave é a do worker, como a das CLIs: o sandbox não ganha saída nova.
    saída       1024 tokens no Claude; 4096 nos outros, que raciocinam antes de responder.
    imagem      só PNG, até MAX_PX (640x480, a maior tela do PS1) e MAX_BYTES (1,5 MB).
                Nada que não seja PNG passa (nem a ROM nem a BIOS).
    chamadas    por passo: o visao_max do projeto, senão metade do teto de turnos do passo (a estimativa do plano), no
                mínimo MAX_CHAMADAS (30) e no máximo VVBUILDER_VISAO_TETO (150).
    custo       o uso que a API devolve vira uma execução do passo com o agente "visao" e o modelo dela (relatar): entra
                no custo do job, no teto do projeto, no uso do painel por modelo e no Langfuse.
"""

from __future__ import annotations

import base64
import json
import os
import struct
import threading
import time

from . import medidor

MODELO = os.environ.get("VVBUILDER_VISAO_MODELO") or "claude-haiku-5-5"
MAX_CHAMADAS = 30
TETO = int(os.environ.get("VVBUILDER_VISAO_TETO") or "150")
MAX_BYTES = 1536 * 1024
MAX_PX = (640, 480)
PNG = b"\x89PNG\r\n\x1a\n"
# A saída do pedido. O Claude responde direto; os modelos no formato da OpenAI que raciocinam antes (o deepseek-flash)
# gastam de 870 a 950 tokens só pensando numa pergunta curta (DW3, 06/11, medido pelo portão): com 1024, 58 das 95
# chamadas do dia voltaram vazias ("fim: length, só raciocínio") e a conferência visual ficou sem ver os quadros.
SAIDA_CLAUDE = 1024
SAIDA_RACIOCINIO = 4096

INSTRUCAO = ("Você descreve um frame de um jogo para um agente que não vê a imagem. Responda em português, curto e factual: "
             "que tela é (abertura, menu, diálogo, criação de personagem, mapa, batalha, carregando), o texto visível na "
             "íntegra, onde está o cursor ou a seleção, e se o jogador está andando num mapa. Não invente o que não aparece. "
             "Depois, a pergunta do agente:\n\n")

_lock = threading.Lock()
_jobs: dict[int, dict] = {}


def teto_do_passo(do_projeto: int | None, max_turns: int | None) -> int:
    """As chamadas de visão do passo: o que o projeto fixou (até 300) ou, sem isso, uma a cada dois turnos do teto do passo
    (que vem da estimativa do plano), entre MAX_CHAMADAS e TETO."""
    if isinstance(do_projeto, int) and do_projeto > 0:
        return min(do_projeto, 300)
    if isinstance(max_turns, int) and max_turns > 0:
        return max(MAX_CHAMADAS, min(TETO, -(-max_turns // 2)))
    return MAX_CHAMADAS


def configurar(job_id: int, modelo: str | None, maximo: int | None = None) -> None:
    """Começo do passo: zera as chamadas e guarda o modelo da visão do job e o teto de chamadas do passo."""
    with _lock:
        _jobs[job_id] = {"modelo": modelo or MODELO, "chamadas": 0, "uso": {}, "inicio": time.time(), "maximo": maximo or MAX_CHAMADAS}


def chamadas(job_id: int) -> int:
    """As chamadas de visão do passo até agora (o Revisor que diz ter visto os quadros sem chamar nenhuma não viu)."""
    with _lock:
        return int((_jobs.get(job_id) or {}).get("chamadas") or 0)


def dimensoes(png: bytes) -> tuple[int, int]:
    """Largura e altura do PNG (o IHDR, logo depois da assinatura); ValueError se não for PNG."""
    if not png.startswith(PNG) or png[12:16] != b"IHDR" or len(png) < 24:
        raise ValueError("não é um PNG")
    return struct.unpack(">II", png[16:24])


def validar(png: bytes) -> None:
    if len(png) > MAX_BYTES:
        raise ValueError(f"o PNG tem {len(png)} bytes; o máximo é {MAX_BYTES}")
    w, h = dimensoes(png)
    if w > MAX_PX[0] or h > MAX_PX[1] or not w or not h:
        raise ValueError(f"o PNG tem {w}x{h}; o máximo é {MAX_PX[0]}x{MAX_PX[1]} (reduza antes de mandar)")


def _pedido(modelo: str, png: bytes, pergunta: str) -> tuple[str, str, dict, dict]:
    """(provedor do portão, caminho, cabeçalhos sem a chave, corpo) do pedido ao modelo."""
    dado = base64.b64encode(png).decode()
    texto = INSTRUCAO + (pergunta.strip() or "O que há na tela?")
    if modelo.startswith("claude"):
        return "anthropic", "/v1/messages", {"anthropic-version": "2023-06-01"}, {
            "model": modelo, "max_tokens": SAIDA_CLAUDE, "output_config": {"effort": "low"},
            "messages": [{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": dado}},
                {"type": "text", "text": texto}]}]}
    # "deepseek/<modelo>": a API da DeepSeek, no formato da OpenAI (o V4.1-Flash lê imagem), com a DEEPSEEK_API_KEY.
    provedor, _, nome = modelo.partition("/") if modelo.startswith(("openrouter/", "deepseek/", "nvidia/")) else ("openai", "", modelo)
    caminho = "/api/v1/chat/completions" if provedor == "openrouter" else "/v1/chat/completions"
    return provedor, caminho, {}, {
        "model": nome, "max_tokens": SAIDA_RACIOCINIO,
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{dado}"}},
            {"type": "text", "text": texto}]}]}


def _texto(provedor: str, resposta: dict) -> str:
    if provedor == "anthropic":
        return "".join(b.get("text", "") for b in resposta.get("content") or [] if b.get("type") == "text").strip()
    escolhas = resposta.get("choices") or [{}]
    return str((escolhas[0].get("message") or {}).get("content") or "").strip()


def _sem_texto(provedor: str, resposta: dict, uso: dict) -> str:
    """O que a resposta vazia diz de si: o motivo do fim, se houve só raciocínio e quantos tokens saíram."""
    if provedor == "anthropic":
        fim, raciocinio = resposta.get("stop_reason"), any(b.get("type") == "thinking" for b in resposta.get("content") or [])
    else:
        escolha = (resposta.get("choices") or [{}])[0]
        msg = escolha.get("message") or {}
        fim, raciocinio = escolha.get("finish_reason"), bool(msg.get("reasoning_content") or msg.get("reasoning"))
    return ", ".join(x for x in (f"fim: {fim or '?'}", "só raciocínio" if raciocinio else "", f"{uso.get('output', 0)} tokens de saída") if x)


def atender(job_id: int, corpo: bytes, chamar) -> tuple[int, dict]:
    """O pedido do MCP ({"imagem": base64 do PNG, "pergunta"}): (status HTTP, {"texto"} ou {"erro"}). chamar(provedor,
    caminho, cabeçalhos, corpo) faz o pedido ao provedor com a chave do worker e devolve (status, JSON)."""
    with _lock:
        job = _jobs.setdefault(job_id, {"modelo": MODELO, "chamadas": 0, "uso": {}, "inicio": time.time()})
        maximo = job.get("maximo") or MAX_CHAMADAS
        if job["chamadas"] >= maximo:
            return 429, {"erro": f"limite de {maximo} chamadas de visão neste passo: decida pela RAM e pelos hashes de frame, "
                                 "ou compare o frame com um já descrito"}
        job["chamadas"] += 1
        modelo = job["modelo"]
    try:
        pedido = json.loads(corpo or b"{}")
        png = base64.b64decode(str(pedido.get("imagem") or ""), validate=True)
        validar(png)
    except (ValueError, TypeError) as e:
        return 400, {"erro": str(e)}
    provedor, caminho, cabecalhos, payload = _pedido(modelo, png, str(pedido.get("pergunta") or "")[:2000])
    status, resposta = chamar(provedor, caminho, cabecalhos, payload)
    if status != 200 or not isinstance(resposta, dict):
        return 502, {"erro": f"o modelo de visão ({modelo}) respondeu {status}: {str(resposta)[:300]}"}
    u = medidor._de(resposta.get("usage") or {})
    with _lock:
        total = _jobs[job_id]["uso"].setdefault(modelo, {"input": 0, "output": 0, "cache_read": 0, "cache_creation": 0, "calls": 0})
        for k in ("input", "output", "cache_read", "cache_creation"):
            total[k] += u.get(k, 0)
        total["calls"] += 1
    if not (texto := _texto(provedor, resposta)):
        with _lock:
            total["vazias"] = total.get("vazias", 0) + 1
        # DW3, 05/11: a crítica-9 do 421 recebeu 4 respostas 200 sem texto e o Revisor aprovou sem ver os quadros. Vazio é
        # erro, com o porquê que o provedor deu (fim por tamanho, só raciocínio), para o Revisor não tomar como descrição.
        return 502, {"erro": f"o modelo de visão ({modelo}) respondeu sem texto ({_sem_texto(provedor, resposta, u)}): "
                             "a conferência visual fica sem ver este quadro; confira se o modelo lê imagem"}
    with _lock:
        usadas = _jobs.get(job_id, {}).get("chamadas", 0)
    if (restam := maximo - usadas) <= max(3, maximo // 5):
        # Antes do teto: o agente guarda o que já sabe enquanto ainda pode confirmar uma cena.
        texto += (f"\n\n[visão: restam {restam} de {maximo} chamadas neste passo. Grave agora um save state da cena e anote no "
                  "caderno do item o que já sabe; daqui em diante, decida pela RAM e pelos hashes de frame e guarde a visão "
                  "para confirmar uma cena nova.]")
    return 200, {"texto": texto, "modelo": modelo}


def relatar(job_id: int, report) -> dict:
    """Fim do passo: o uso da visão vira uma execução do passo (agente "visao") e o job sai da lista."""
    with _lock:
        job = _jobs.pop(job_id, None)
    uso = (job or {}).get("uso") or {}
    if not uso:
        return {}
    models = {m: {k: u[k] for k in ("input", "output", "cache_read", "cache_creation")} for m, u in uso.items()}
    total = {k: sum(u[k] for u in uso.values()) for k in ("input", "output", "cache_read", "cache_creation")}
    chamadas = sum(u["calls"] for u in uso.values())
    vazias = sum(u.get("vazias", 0) for u in uso.values())
    saida = sum(u["output"] for u in uso.values())
    # Sem cost_usd: o orquestrador estima pela tabela de preços dele (observability.record_run), como no externo.
    desfecho = f"{chamadas - vazias} frame(s) descritos{f', {vazias} sem texto' if vazias else ''} ({saida} tokens de saída)"
    report({"agent": "visao", "model": next(iter(uso)) if len(uso) == 1 else None, "outcome": desfecho,
            "started": job["inicio"], "ended": time.time(), "turns": chamadas, "usage": total, "models": models,
            "prompt": "ver_frame"})
    return uso

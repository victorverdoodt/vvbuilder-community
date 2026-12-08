"""O oráculo de projeto, do lado de dentro: o serviço de vida longa que responde às perguntas dos agentes.

Roda no contêiner do oráculo (oraculo.py sobe e derruba), sem rota para fora, com o projeto do Ghidra já analisado
(preparo.py), a ROM e a BIOS só leitura e o caderno do projeto. Só o worker fala com ele: cada pedido traz a chave que o
worker gerou ao subir o contêiner (ORACULO_CHAVE), que os sandboxes não veem.

    POST /ghidra  {"modo": "decompilar|desmontar|xrefs|simbolos", "alvo": "0x80012345 | nome | filtro*", "n": 40,
                   "programa": "CARDGAME.PRO"}  (sem programa: o principal e os overlays que cobrem o endereço)
    POST /recomp  {"alvo": "0x800A387C | f_CARDGAME_800A387C", "segmento": "CARDGAME"}  (o C gerado, oraculo_recomp.py)
    POST /rodar   {"item": "item-4", "state": "cena3.sstate", "quadros": 120, "lua": "...", "ler": [{"endereco": "0x800A1234",
                   "tamanho": 64}], "capturar": true, "salvar": "depois.sstate"}
    POST /explorar {"item": "item-28", "state": "menu.sstate", "ler": [...], "sequencias": [{"nome": "...", "passos": [...]}]}
                   (oraculo_explorar.py: entrada -> mudança da RAM e do quadro, contra a rodada sem entrada)
    GET  /estado
    POST /mcp/registrar {"token", "servidores": {nome: {"command", "args", "env"}}}  e  POST /mcp/remover {"token"}
                   os MCPs que o núcleo pôs no serviço (um para N jobs): o worker registra o token de cada job, e o agente
                   abre o servidor pela ponte nesta máquina, na porta PORTA_MCP (ponte_mcp.py)

O Ghidra roda no analyzeHeadless com o projeto copiado para /oraculo (o original fica só leitura), -readOnly e
-noanalysis, o script VVOraculo.java. O emulador é um PCSX-Redux sem tela por pedido, a partir do save state do caderno
do item, sem limitador de quadros. Nenhum pedido muda o estado de outro: agentes em paralelo não se atrapalham. A RAM
volta só nas regiões pedidas (até LER_MAX bytes), o quadro como PNG; o save state nunca sai daqui.
"""

from __future__ import annotations

import base64
import hmac
import json
import os
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import oraculo_recomp

PORTA = int(os.environ.get("ORACULO_PORTA") or "8500")
PORTA_MCP = PORTA + 1
CHAVE = os.environ.get("ORACULO_CHAVE", "")
CONFIG = json.loads(os.environ.get("ORACULO_CONFIG") or "{}")
RAIZ = os.environ.get("ORACULO_RAIZ") or "/oraculo"
PREPARO = os.environ.get("VVBUILDER_PREPARO") or "/preparo"
ENTRADA = os.environ.get("VVBUILDER_ENTRADA") or "/entrada"
CADERNOS = os.environ.get("ORACULO_CADERNOS") or "/cadernos"
SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ghidra")
EMULADOR = os.environ.get("ORACULO_EMULADOR") or "pcsx-redux"
HEADLESS = os.environ.get("ORACULO_HEADLESS") or "analyzeHeadless"
QUADROS_MAX = 60 * 60 * 30  # 30 minutos de jogo
# A rodada termina antes de o cliente MCP da CLI desistir (o do OpenCode corta em 60 s com -32001; item 34 do DW3: a
# rodada travada prendia o emulador por 300 s e derrubava as seguintes). O oraculo_mcp espera um pouco mais que isto.
RODAR_TIMEOUT = float(os.environ.get("ORACULO_RODAR_TIMEOUT") or "50")
# Sem Vsync novo por este tempo depois do primeiro, o jogo parou de emitir Vsync (o modo 6 do DW3 fica em
# hrtimer_nanosleep): a rodada para na hora, com o erro dizendo que foi o jogo.
VSYNC_PARADO_S = float(os.environ.get("ORACULO_VSYNC_PARADO_S") or "10")
# De quantos em quantos Vsync o Lua grava o progresso (o arquivo "progresso", com o número do quadro).
PROGRESSO_A_CADA = 15
LER_MAX = 64 * 1024
TEXTO_MAX = 60_000
_ghidra = threading.Semaphore(int(os.environ.get("ORACULO_GHIDRAS") or "2"))
_emulador = threading.Semaphore(int(os.environ.get("ORACULO_EMULADORES") or "2"))
_copia = threading.Lock()
contagem = {"ghidra": 0, "rodar": 0, "erros": 0, "desde": time.time()}
ANFITRIAO: dict = {}
NOME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,80}")


class Recusa(ValueError):
    """Pedido inválido: volta 400 com a mensagem."""


# ------------------------------------------------------------------ Ghidra

def projeto_ghidra() -> tuple[str, str]:
    """A cópia gravável do projeto do Ghidra (o analyzeHeadless grava o lock), feita uma vez por geração do preparo."""
    g = CONFIG.get("ghidra") or {}
    if not g:
        raise Recusa("o oráculo deste projeto não tem Ghidra (oraculo.ghidra no vvbuilder.json)")
    origem = os.path.realpath(os.path.join(PREPARO, g.get("preparo") or "ghidra", g.get("pasta") or ""))
    destino = os.path.join(RAIZ, "ghidra")
    marca = os.path.join(RAIZ, "ghidra.origem")
    with _copia:
        atual = open(marca).read() if os.path.exists(marca) else ""
        if atual != origem or not os.path.isdir(destino):
            if not os.path.isdir(origem):
                raise Recusa(f"o projeto do Ghidra não está pronto em {origem} (o preparo rodou?)")
            shutil.rmtree(destino, ignore_errors=True)
            shutil.copytree(origem, destino, symlinks=False)
            with open(marca, "w") as f:
                f.write(origem)
    return destino, str(g.get("projeto") or "")


def comando_ghidra(pasta: str, projeto: str, modo: str, alvo: str, saida: str, n: int, programa: str | None = None,
                   pasta_projeto: str = "", varios: bool = False) -> list[str]:
    """O analyzeHeadless de um pedido. Com pasta_projeto e varios, roda em todos os programas da pasta do projeto (os
    overlays de um slot): o script junta as respostas, cada uma com o nome do programa, e cala os que não têm o alvo."""
    g = CONFIG.get("ghidra") or {}
    cmd = [HEADLESS, pasta, projeto + pasta_projeto]
    if varios:
        cmd += ["-process"]
    elif programa or g.get("programa"):
        cmd += ["-process", str(programa or g["programa"])]
    return cmd + ["-readOnly", "-noanalysis", "-scriptPath", SCRIPTS, "-postScript", "VVOraculo.java", modo, alvo, saida, str(n),
                  *(["varios"] if varios else [])]


def overlays(pasta: str) -> list[dict]:
    """O overlays.json que o preparo do repositório deixa no projeto: [{"programa", "pasta", "base", "tamanho"}], cada
    overlay importado na base do slot dele, numa pasta do projeto por slot (/mode, /stage)."""
    try:
        with open(os.path.join(pasta, "overlays.json"), encoding="utf-8") as f:
            dados = json.load(f)
    except (OSError, ValueError):
        return []
    lista = dados.get("overlays") if isinstance(dados, dict) else dados
    out = []
    for o in lista if isinstance(lista, list) else []:
        try:
            base = int(str(o["base"]), 0)
            tam = int(str(o["tamanho"]), 0)
            out.append({"programa": str(o["programa"]), "pasta": "/" + str(o.get("pasta") or "").strip("/"), "base": base, "tamanho": tam})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _pastas_do_alvo(lista: list[dict], modo: str, alvo: str, achou: bool) -> list[str]:
    """As pastas de overlay que entram na resposta: as que cobrem o endereço; em simbolos, todas; com um nome que o
    principal não achou, todas."""
    pastas = sorted({o["pasta"] for o in lista})
    if modo == "simbolos":
        return pastas
    try:
        a = int(alvo, 16) if re.fullmatch(r"(0x)?[0-9A-Fa-f]{1,8}", alvo) else None
    except ValueError:
        a = None
    if a is not None:
        return sorted({o["pasta"] for o in lista if o["base"] <= a < o["base"] + o["tamanho"]})
    return [] if achou else pastas


def _rodar_ghidra(cmd: list[str], saida: str) -> str:
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=int(os.environ.get("ORACULO_GHIDRA_TIMEOUT") or "300"),
                       env={**os.environ, "MAXMEM": os.environ.get("ORACULO_GHIDRA_MAXMEM") or "2G"})
    if not os.path.exists(saida):
        raise RuntimeError(f"o Ghidra não respondeu (saiu com {r.returncode}): {(r.stdout + r.stderr)[-1500:]}")
    return open(saida, encoding="utf-8", errors="replace").read()


def ghidra(pedido: dict) -> dict:
    modo = str(pedido.get("modo") or "")
    if modo not in ("decompilar", "desmontar", "xrefs", "simbolos"):
        raise Recusa("modo: decompilar, desmontar, xrefs ou simbolos")
    alvo = str(pedido.get("alvo") or "").strip()
    if not alvo or len(alvo) > 200 or not re.fullmatch(r"[A-Za-z0-9_.:*?@$-]+", alvo):
        raise Recusa("alvo: um endereço (0x80012345), um nome de função ou, em simbolos, um filtro com * e ?")
    programa = str(pedido.get("programa") or "").strip() or None
    if programa and not NOME.fullmatch(programa):
        raise Recusa("programa: o nome de um programa do projeto (CARDGAME.PRO)")
    n = max(1, min(int(pedido.get("n") or 40), 500))
    pasta, projeto = projeto_ghidra()
    lista = overlays(pasta)
    inicio = time.time()
    with _ghidra, tempfile.TemporaryDirectory(dir=os.path.join(RAIZ, "tmp")) as tmp:
        if programa:
            o = next((o for o in lista if o["programa"].lower() == programa.lower()), None)
            saida = os.path.join(tmp, "resposta.txt")
            texto = _rodar_ghidra(comando_ghidra(pasta, projeto, modo, alvo, saida, n, o["programa"] if o else programa,
                                                 o["pasta"] if o else ""), saida)
        else:
            saida = os.path.join(tmp, "resposta.txt")
            texto = _rodar_ghidra(comando_ghidra(pasta, projeto, modo, alvo, saida, n), saida)
            achou = not texto.startswith("ERRO") and texto.strip() != ""
            extras = []
            for i, p in enumerate(_pastas_do_alvo(lista, modo, alvo, achou)):
                s = os.path.join(tmp, f"overlay-{i}.txt")
                open(s, "w").close()  # o script acrescenta; vazio = nenhum overlay da pasta tem o alvo
                t = _rodar_ghidra(comando_ghidra(pasta, projeto, modo, alvo, s, n, pasta_projeto=p, varios=True), s)
                if t.strip():
                    extras.append(t)
            if extras:
                principal = f"== {(CONFIG.get('ghidra') or {}).get('programa') or 'principal'}\n{texto}" if achou else ""
                texto = principal + "".join(extras)
    contagem["ghidra"] += 1
    return {"texto": texto[:TEXTO_MAX] + ("\n… (cortado)" if len(texto) > TEXTO_MAX else ""), "segundos": round(time.time() - inicio, 1)}


def recomp(pedido: dict) -> dict:
    """O C gerado da recompilação (oraculo_recomp.py): a função no endereço, com quem a chama e o que ela chama."""
    c = CONFIG.get("recomp") or {}
    if not c:
        raise Recusa("o oráculo deste projeto não tem o C da recompilação (oraculo.recomp no vvbuilder.json)")
    alvo = str(pedido.get("alvo") or "").strip()
    segmento = str(pedido.get("segmento") or "").strip() or None
    if not alvo or not re.fullmatch(r"[A-Za-z0-9_]{1,80}", alvo) or (segmento and not re.fullmatch(r"[A-Za-z0-9_]{1,40}", segmento)):
        raise Recusa("alvo: o endereço (0x800A387C) ou o nome (f_CARDGAME_800A387C); segmento: MAIN, CARDGAME...")
    pasta = oraculo_recomp.pasta_gerada(PREPARO, c)
    if not pasta:
        raise Recusa(f"o C gerado não está no preparo {c.get('preparo')} ({c.get('gerado')}): o preparo rodou?")
    inicio = time.time()
    texto = oraculo_recomp.consultar(oraculo_recomp.indice(pasta), alvo, segmento, corpo=pedido.get("corpo", True) is not False)
    contagem["recomp"] = contagem.get("recomp", 0) + 1
    return {"texto": texto[:TEXTO_MAX] + ("\n… (cortado)" if len(texto) > TEXTO_MAX else ""), "segundos": round(time.time() - inicio, 1)}


# ------------------------------------------------------------------ emulador

def lua_str(s: str) -> str:
    if any(c in s for c in "\n\r\0"):
        raise Recusa("caminho inválido")
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def endereco(v) -> int:
    """Endereço da RAM do PS1 (0x80000000 ou 0x00000000 em diante, ou o deslocamento) para o índice nos 2 MB."""
    try:
        x = int(str(v), 0)
    except ValueError:
        raise Recusa(f"endereço inválido: {v}") from None
    return x & 0x1FFFFF


def caderno_do_item(item: str) -> str:
    if not NOME.fullmatch(item or ""):
        raise Recusa("item inválido")
    d = os.path.join(CADERNOS, item, "states")
    os.makedirs(d, exist_ok=True)
    return d


def script_rodar(pedido: dict, tmp: str) -> tuple[str, list[tuple[int, int]]]:
    """O Lua do pedido: carrega o state, roda o trecho do agente, conta os Vsync e no último lê a RAM, captura e salva."""
    states = caderno_do_item(str(pedido.get("item") or ""))
    quadros = int(pedido["quadros"] if pedido.get("quadros") is not None else 1)
    if not 1 <= quadros <= QUADROS_MAX:
        raise Recusa(f"quadros: de 1 a {QUADROS_MAX}")
    regioes = []
    for r in pedido.get("ler") or []:
        regioes.append((endereco((r or {}).get("endereco")), max(1, int((r or {}).get("tamanho") or 4))))
    if sum(t for _, t in regioes) > LER_MAX:
        raise Recusa(f"ler: no máximo {LER_MAX} bytes ao todo")
    linhas = ["local saida = " + lua_str(tmp), "local mem = PCSX.getMemPtr()"]
    if pedido.get("state"):
        nome = str(pedido["state"])
        if not NOME.fullmatch(nome) or not os.path.isfile(os.path.join(states, nome)):
            raise Recusa(f"state {nome!r} não está no caderno do item")
        linhas.append(f"PCSX.loadSaveState(Support.File.open({lua_str(os.path.join(states, nome))}))")
    salvar = ""
    if pedido.get("salvar"):
        salvar = str(pedido["salvar"])
        if not NOME.fullmatch(salvar) or not salvar.endswith(".sstate"):
            raise Recusa("salvar: um nome de arquivo .sstate")
    lua = str(pedido.get("lua") or "")
    if len(lua) > 20_000:
        raise Recusa("lua: no máximo 20000 caracteres")
    linhas.append("-- trecho do agente (pode definir vvQuadro(n), chamada a cada Vsync)")
    linhas.append(lua)
    fim = [f"local f = Support.File.open(saida .. '/ram-{i}.bin', 'TRUNCATE')\n"
           f"for j = 0, {t - 1} do f:writeU8(mem[({o} + j) % 2097152]) end\nf:close()" for i, (o, t) in enumerate(regioes)]
    if pedido.get("capturar"):
        fim.append("local ss = PCSX.GPU.takeScreenShot()\nlocal f = Support.File.open(saida .. '/quadro.raw', 'TRUNCATE')\n"
                   "f:writeU16(ss.width)\nf:writeU16(ss.height)\nf:writeU8(tonumber(ss.bpp) == 1 and 24 or 16)\n"
                   "f:writeMoveSlice(ss.data)\nf:close()")
    if salvar:
        fim.append(f"local sf = Support.File.open({lua_str(os.path.join(states, salvar))}, 'TRUNCATE')\n"
                   "sf:writeMoveSlice(PCSX.createSaveState())\nsf:close()")
    fim.append("local f = Support.File.open(saida .. '/fim', 'TRUNCATE')\nf:writeU8(1)\nf:close()\nPCSX.quit(0)")
    linhas.append("local quadro = 0\nvvOraculo = PCSX.Events.createEventListener('GPU::Vsync', function()\n"
                  "  quadro = quadro + 1\n  if vvQuadro then vvQuadro(quadro) end\n"
                  f"  if quadro == 1 or quadro % {PROGRESSO_A_CADA} == 0 then\n"
                  "    local p = Support.File.open(saida .. '/progresso', 'TRUNCATE')\n    p:writeU32(quadro)\n    p:close()\n  end\n"
                  f"  if quadro >= {quadros} then\n" + "\n".join(fim) + "\n  end\nend)")
    return "\n".join(linhas) + "\n", regioes


def raw_para_png(raw: str, png: str) -> None:
    """O frame do takeScreenShot (largura u16, altura u16, bpp u8 e os pixels) vira PNG no tamanho de origem, sem
    dependência: 16 bpp é o BGR555 da VRAM do PS1 (cada canal de 5 bits sobe para 8); 24 bpp, RGB."""
    with open(raw, "rb") as f:
        w, h, bpp = struct.unpack("<HHB", f.read(5))
        pixels = f.read()
    esperado = w * h * (3 if bpp == 24 else 2)
    if not w or not h or len(pixels) < esperado:
        raise RuntimeError(f"frame incompleto ({w}x{h}, {bpp} bpp)")
    linhas = bytearray()
    for y in range(h):
        linhas.append(0)  # filtro "nenhum" da linha
        if bpp == 24:
            linhas += pixels[y * w * 3:(y + 1) * w * 3]
            continue
        for (v,) in struct.iter_unpack("<H", pixels[y * w * 2:(y + 1) * w * 2]):
            r, g, b = v & 0x1F, (v >> 5) & 0x1F, (v >> 10) & 0x1F
            linhas += bytes(((r << 3) | (r >> 2), (g << 3) | (g >> 2), (b << 3) | (b >> 2)))

    def bloco(tipo: bytes, dados: bytes) -> bytes:
        return struct.pack(">I", len(dados)) + tipo + dados + struct.pack(">I", zlib.crc32(tipo + dados) & 0xFFFFFFFF)
    with open(png, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + bloco(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + bloco(b"IDAT", zlib.compress(bytes(linhas), 6)) + bloco(b"IEND", b""))


def _progresso(tmp: str) -> int:
    try:
        with open(os.path.join(tmp, "progresso"), "rb") as f:
            dados = f.read(4)
        return struct.unpack("<I", dados)[0] if len(dados) == 4 else 0
    except OSError:
        return 0


def _matar(proc: subprocess.Popen) -> None:
    """O emulador e o que ele abriu (o grupo de processos), sem esperar ele sair sozinho."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def executar(cmd: list[str], tmp: str, quadros: int, desistiu=lambda: False, limite: float | None = None) -> str:
    """Roda o emulador até o arquivo "fim", com o limite por tempo de parede (RODAR_TIMEOUT) e o vigia do Vsync. O
    pedido que o cliente largou (desistiu) também para: o emulador morre e a vaga solta. Devolve o fim da saída; erro
    claro quando o jogo parou de emitir Vsync ou o tempo acabou."""
    limite = RODAR_TIMEOUT if limite is None else limite
    with open(os.path.join(tmp, "saida.log"), "w+") as log:
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        inicio = time.time()
        visto, quando = 0, inicio
        motivo = None
        while proc.poll() is None:
            agora = time.time()
            if (n := _progresso(tmp)) != visto:
                visto, quando = n, agora
            if desistiu():
                motivo = "o pedido foi largado pelo cliente (a CLI desistiu de esperar)"
            elif visto and agora - quando > VSYNC_PARADO_S:
                motivo = (f"o jogo parou de emitir Vsync depois de {visto} de {quadros} quadro(s): {VSYNC_PARADO_S:g} s sem um "
                          "Vsync novo. É o jogo (o modo em que ele está não chega ao Vsync), não o oráculo: rode menos quadros "
                          "ou parta de outro state")
            elif agora - inicio > limite:
                motivo = (f"o emulador passou do limite de {limite:g} s com {visto} de {quadros} quadro(s)"
                          + (": peça menos quadros por rodada" if visto else " (nenhum Vsync: o state ou o boot não chegou ao jogo)"))
            if motivo:
                _matar(proc)
                break
            time.sleep(0.2)
        log.seek(0)
        saida = log.read()[-4000:]
    if motivo or not os.path.exists(os.path.join(tmp, "fim")):
        raise RuntimeError(f"{motivo or 'o emulador saiu sem chegar ao último quadro'}. Saída do emulador: {saida[-1500:]}")
    return saida


def rodar(pedido: dict, desistiu=lambda: False) -> dict:
    e = CONFIG.get("emulador") or {}
    if not e.get("bios") or not e.get("iso"):
        raise Recusa("o oráculo deste projeto não tem emulador (oraculo.emulador com bios e iso no vvbuilder.json)")
    os.makedirs(os.path.join(RAIZ, "tmp"), exist_ok=True)
    with _emulador, tempfile.TemporaryDirectory(dir=os.path.join(RAIZ, "tmp")) as tmp:
        lua, regioes = script_rodar(pedido, tmp)
        script = os.path.join(tmp, "oraculo.lua")
        with open(script, "w") as f:
            f.write(lua)
        cmd = [EMULADOR, "-no-ui", "-bios", os.path.join(ENTRADA, e["bios"]), "-iso", os.path.join(ENTRADA, e["iso"]),
               "-run", "-exec", f"dofile({lua_str(script)})"]
        inicio = time.time()
        saida = executar(cmd, tmp, int(pedido.get("quadros") or 1), desistiu)
        out: dict = {"segundos": round(time.time() - inicio, 1), "log": saida[-2000:], "ram": []}
        for i, (o, t) in enumerate(regioes):
            with open(os.path.join(tmp, f"ram-{i}.bin"), "rb") as f:
                out["ram"].append({"endereco": hex(0x80000000 | o), "tamanho": t, "hex": f.read().hex()})
        if os.path.exists(os.path.join(tmp, "quadro.raw")):
            png = os.path.join(tmp, "quadro.png")
            raw_para_png(os.path.join(tmp, "quadro.raw"), png)
            out["png"] = base64.b64encode(open(png, "rb").read()).decode()
        if pedido.get("salvar"):
            out["salvo"] = str(pedido["salvar"])
    contagem["rodar"] += 1
    return out


# ------------------------------------------------------------------ HTTP

class Atendente(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # o log do pedido não leva o corpo
        print(f"[oraculo] {self.command} {self.path} {args[1] if len(args) > 1 else ''}", flush=True)

    def _json(self, status: int, data: dict) -> None:
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _autorizado(self) -> bool:
        if CHAVE and hmac.compare_digest(self.headers.get("X-Oraculo-Chave") or "", CHAVE):
            return True
        self._json(401, {"erro": "chave do oráculo inválida"})
        return False

    def _largou(self) -> bool:
        """O cliente fechou a conexão enquanto o pedido rodava (o socket fica legível e não tem nada)."""
        try:
            pronto, _, _ = select.select([self.connection], [], [], 0)
            return bool(pronto) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def do_GET(self) -> None:
        if not self._autorizado():
            return
        if self.path == "/estado":
            self._json(200, {"ok": True, "contagem": contagem, "ghidra": bool(CONFIG.get("ghidra")), "recomp": bool(CONFIG.get("recomp")),
                             "emulador": bool(CONFIG.get("emulador"))})
        else:
            self._json(404, {"erro": "rota desconhecida"})

    def do_POST(self) -> None:
        if not self._autorizado():
            return
        n = int(self.headers.get("Content-Length") or 0)
        if n > 256 * 1024:
            self._json(413, {"erro": "pedido grande demais"})
            return
        try:
            pedido = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(pedido, dict):
                raise Recusa("o corpo deve ser um objeto JSON")
            if self.path == "/ghidra":
                self._json(200, ghidra(pedido))
            elif self.path == "/recomp":
                self._json(200, recomp(pedido))
            elif self.path == "/rodar":
                self._json(200, rodar(pedido, self._largou))
            elif self.path == "/mcp/registrar":
                if not isinstance(pedido.get("servidores"), dict) or not isinstance(pedido.get("token"), str):
                    raise Recusa("token e servidores")
                os.makedirs(os.path.join(RAIZ, "mcp"), exist_ok=True)
                ANFITRIAO["ponte"].registrar(pedido["token"], pedido["servidores"], os.path.join(RAIZ, "mcp"))
                self._json(200, {"ok": True, "porta": PORTA_MCP})
            elif self.path == "/mcp/remover":
                ANFITRIAO["ponte"].remover(str(pedido.get("token") or ""))
                self._json(200, {"ok": True})
            elif self.path == "/explorar":
                from . import oraculo_explorar
                # O serviço roda como __main__: o explorador usa este módulo (o semáforo do emulador e a contagem).
                oraculo_explorar.s = sys.modules[__name__]
                self._json(200, oraculo_explorar.explorar(pedido, self._largou))
            else:
                self._json(404, {"erro": "rota desconhecida"})
        except (Recusa, ValueError, TypeError) as e:
            self._json(400, {"erro": str(e)})
        except Exception as e:
            contagem["erros"] += 1
            self._json(500, {"erro": str(e)[-2000:]})


def main() -> None:
    if not CHAVE:
        sys.exit("oraculo: sem ORACULO_CHAVE")
    os.makedirs(os.path.join(RAIZ, "tmp"), exist_ok=True)
    from . import ponte_mcp
    ANFITRIAO["ponte"] = ponte_mcp.Ponte({}, "", RAIZ, lambda linha: print(linha, flush=True), porta=PORTA_MCP)
    srv = ThreadingHTTPServer(("0.0.0.0", PORTA), Atendente)
    srv.daemon_threads = True
    print(f"[oraculo] no ar na porta {PORTA} (ghidra: {bool(CONFIG.get('ghidra'))}, emulador: {bool(CONFIG.get('emulador'))})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()

"""O explorador do oráculo (esteira nova explorador): roda sequências curtas de botões no emulador a partir do mesmo save
state e devolve a tabela entrada -> mudança da RAM e do quadro, sem o agente escrever código para isso.

Os casos são do DW3 (04/11): o job 420 (item 28) passou três rodadas no menu de troca lendo a mesma coisa, e o 62 levou
três correções para descobrir que o cursor da mão só anda com o botão segurado ("held", +1020) e não com o toque
("pressed", +1012). Com o explorador, uma chamada compara "tocar DOWN", "segurar DOWN 20 quadros" e "segurar DOWN e
tocar CIRCLE" contra a mesma rodada sem entrada, e diz quais bytes e quanto da tela mudou em cada uma.

    POST /explorar {"item": "item-28", "state": "menu.sstate", "ler": [{"endereco": "0x800A1000", "tamanho": 64}],
                    "sequencias": [{"nome": "segurar_baixo", "passos": [{"botao": "DOWN", "modo": "segurar", "quadros": 20},
                                                                         {"espera": 10}]}],
                    "capturar": true}

Tudo numa abertura do emulador: o Lua carrega o state, roda a primeira sequência (a linha de base, sem entrada, com o
mesmo número de quadros da mais longa), lê a RAM e a tela, carrega o state de novo e roda a próxima. O controle é o pad 1
da porta 1 do PCSX-Redux (setOverride e clearOverride a cada quadro).
"""

from __future__ import annotations

import base64
import os
import struct
import tempfile
import time

from . import oraculo_servico as s

BOTOES = ("SELECT", "L3", "R3", "START", "UP", "RIGHT", "DOWN", "LEFT", "L2", "R2", "L1", "R1", "TRIANGLE", "CIRCLE", "CROSS", "SQUARE")
SEQUENCIAS_MAX = 8
QUADROS_SEQ_MAX = 600  # 10 s de jogo por sequência
# O toque fica dois quadros apertado e um solto: o jogo lê o controle uma vez por quadro, e o "pressed" é a borda.
TOQUE_QUADROS = 2
# Quadros depois da última entrada, para o jogo reagir antes da leitura.
ASSENTAR = 10
MUDANCAS_MAX = 48


def eventos(passos: list) -> tuple[dict[int, tuple[list[str], list[str]]], int]:
    """Os passos de uma sequência viram, por quadro, os botões que apertam e os que soltam. Devolve os eventos e o total."""
    ev: dict[int, tuple[list[str], list[str]]] = {}
    q = 0

    def marcar(n: int, apertar: list[str], soltar: list[str]) -> None:
        a, b = ev.setdefault(n, ([], []))
        a.extend(apertar)
        b.extend(soltar)
    for p in passos or []:
        if not isinstance(p, dict):
            raise s.Recusa("passo: um objeto {botao, modo, quadros} ou {espera}")
        if "espera" in p:
            q += max(1, min(int(p["espera"]), QUADROS_SEQ_MAX))
            continue
        botoes = p.get("botao")
        botoes = [botoes] if isinstance(botoes, str) else list(botoes or [])
        botoes = [str(b).upper() for b in botoes]
        if not botoes or any(b not in BOTOES for b in botoes):
            raise s.Recusa(f"botao: um ou mais de {', '.join(BOTOES)}")
        modo = str(p.get("modo") or "tocar")
        if modo not in ("tocar", "segurar"):
            raise s.Recusa("modo: tocar ou segurar")
        dura = TOQUE_QUADROS if modo == "tocar" else max(1, min(int(p.get("quadros") or 1), QUADROS_SEQ_MAX))
        marcar(q + 1, botoes, [])
        marcar(q + 1 + dura, [], botoes)
        q += dura + 1
    total = q + ASSENTAR
    if total > QUADROS_SEQ_MAX:
        raise s.Recusa(f"a sequência passa de {QUADROS_SEQ_MAX} quadros")
    return ev, total


def sequencias(pedido: dict) -> list[tuple[str, dict, int]]:
    """A linha de base (sem entrada, tão longa quanto a maior) e as sequências pedidas."""
    pedidas = pedido.get("sequencias") or []
    if not isinstance(pedidas, list) or not 1 <= len(pedidas) <= SEQUENCIAS_MAX:
        raise s.Recusa(f"sequencias: de 1 a {SEQUENCIAS_MAX}")
    out = []
    for i, sq in enumerate(pedidas, start=1):
        nome = str((sq or {}).get("nome") or f"seq{i}")[:60]
        ev, total = eventos((sq or {}).get("passos"))
        out.append((nome, ev, total))
    maior = max(t for _, _, t in out)
    return [("sem_entrada", {}, maior), *out]


def script(pedido: dict, tmp: str) -> tuple[str, list[tuple[int, int]], list[tuple[str, dict, int]]]:
    states = s.caderno_do_item(str(pedido.get("item") or ""))
    nome = str(pedido.get("state") or "")
    if not s.NOME.fullmatch(nome) or not os.path.isfile(os.path.join(states, nome)):
        raise s.Recusa("state: um save state do caderno do item (as sequências partem todas dele)")
    regioes = [(s.endereco((r or {}).get("endereco")), max(1, int((r or {}).get("tamanho") or 4))) for r in pedido.get("ler") or []]
    if not regioes:
        raise s.Recusa("ler: pelo menos uma região da RAM para comparar")
    if sum(t for _, t in regioes) > s.LER_MAX // 4:
        raise s.Recusa(f"ler: no máximo {s.LER_MAX // 4} bytes ao todo")
    seqs = sequencias(pedido)
    lua_seqs = []
    for _, ev, total in seqs:
        corpo = ", ".join(f"[{q}] = {{{{{', '.join(f'B.{b}' for b in a)}}}, {{{', '.join(f'B.{b}' for b in o)}}}}}"
                          for q, (a, o) in sorted(ev.items()))
        lua_seqs.append(f"{{total = {total}, ev = {{{corpo}}}}}")
    leitura = "\n".join(f"    local f = Support.File.open(saida .. '/ram-' .. s .. '-{i}.bin', 'TRUNCATE')\n"
                        f"    for j = 0, {t - 1} do f:writeU8(mem[({o} + j) % 2097152]) end\n    f:close()"
                        for i, (o, t) in enumerate(regioes))
    captura = ("    local ss = PCSX.GPU.takeScreenShot()\n    local f = Support.File.open(saida .. '/quadro-' .. s .. '.raw', 'TRUNCATE')\n"
               "    f:writeU16(ss.width)\n    f:writeU16(ss.height)\n    f:writeU8(tonumber(ss.bpp) == 1 and 24 or 16)\n"
               "    f:writeMoveSlice(ss.data)\n    f:close()") if pedido.get("capturar", True) else ""
    lua = f"""local saida = {s.lua_str(tmp)}
local mem = PCSX.getMemPtr()
local pad = PCSX.SIO0.slots[1].pads[1]
local B = PCSX.CONSTS.PAD.BUTTON
local TODOS = {{{', '.join(f'B.{b}' for b in BOTOES)}}}
local seqs = {{{', '.join(lua_seqs)}}}
local function carregar() PCSX.loadSaveState(Support.File.open({s.lua_str(os.path.join(states, nome))})) end
local function soltar_tudo() for _, b in ipairs(TODOS) do pad.clearOverride(b) end end
local s, quadro, geral = 1, 0, 0
carregar()
vvExplorar = PCSX.Events.createEventListener('GPU::Vsync', function()
  quadro = quadro + 1
  geral = geral + 1
  if geral == 1 or geral % {s.PROGRESSO_A_CADA} == 0 then
    local p = Support.File.open(saida .. '/progresso', 'TRUNCATE')
    p:writeU32(geral)
    p:close()
  end
  local e = seqs[s].ev[quadro]
  if e then
    for _, b in ipairs(e[1]) do pad.setOverride(b) end
    for _, b in ipairs(e[2]) do pad.clearOverride(b) end
  end
  if quadro >= seqs[s].total then
{leitura}
{captura}
    soltar_tudo()
    s, quadro = s + 1, 0
    if s > #seqs then
      local f = Support.File.open(saida .. '/fim', 'TRUNCATE')
      f:writeU8(1)
      f:close()
      PCSX.quit(0)
    else
      carregar()
    end
  end
end)
"""
    return lua, regioes, seqs


def ler_quadro(raw: str) -> tuple[int, int, list[tuple[int, int, int]]] | None:
    """Os pixels RGB do quadro gravado pelo Lua (o mesmo formato do rodar_jogo), para comparar dois quadros."""
    if not os.path.exists(raw):
        return None
    s.raw_para_png(raw, raw[:-4] + ".png")
    with open(raw, "rb") as f:
        w, h, bpp = struct.unpack("<HHB", f.read(5))
        dados = f.read()
    if bpp == 24:
        px = [tuple(dados[i:i + 3]) for i in range(0, w * h * 3, 3)]
    else:
        px = [(v & 0x1F, (v >> 5) & 0x1F, (v >> 10) & 0x1F) for (v,) in struct.iter_unpack("<H", dados[:w * h * 2])]
    return w, h, px


def mudancas(base: bytes, outra: bytes, inicio: int) -> list[str]:
    """Os bytes que mudaram em relação à linha de base, em faixas: 0x800A1012: 00 -> 01."""
    out, i = [], 0
    while i < min(len(base), len(outra)):
        if base[i] == outra[i]:
            i += 1
            continue
        j = i
        while j < min(len(base), len(outra)) and base[j] != outra[j] and j - i < 8:
            j += 1
        out.append(f"{hex(0x80000000 | (inicio + i))}: {base[i:j].hex()} -> {outra[i:j].hex()}")
        i = j
    return out


def explorar(pedido: dict, desistiu=lambda: False) -> dict:
    e = s.CONFIG.get("emulador") or {}
    if not e.get("bios") or not e.get("iso"):
        raise s.Recusa("o oráculo deste projeto não tem emulador (oraculo.emulador com bios e iso no vvbuilder.json)")
    os.makedirs(os.path.join(s.RAIZ, "tmp"), exist_ok=True)
    with s._emulador, tempfile.TemporaryDirectory(dir=os.path.join(s.RAIZ, "tmp")) as tmp:
        lua, regioes, seqs = script(pedido, tmp)
        caminho = os.path.join(tmp, "explorar.lua")
        with open(caminho, "w") as f:
            f.write(lua)
        cmd = [s.EMULADOR, "-no-ui", "-bios", os.path.join(s.ENTRADA, e["bios"]), "-iso", os.path.join(s.ENTRADA, e["iso"]),
               "-run", "-exec", f"dofile({s.lua_str(caminho)})"]
        inicio = time.time()
        s.executar(cmd, tmp, sum(t for _, _, t in seqs), desistiu)
        return tabela(tmp, regioes, seqs, round(time.time() - inicio, 1))


def tabela(tmp: str, regioes: list[tuple[int, int]], seqs: list, segundos: float) -> dict:
    """Compara cada sequência com a linha de base (a primeira): bytes e quadro."""
    def ler(nome: str) -> bytes:
        with open(os.path.join(tmp, nome), "rb") as f:
            return f.read()

    def ram(k: int) -> list[bytes]:
        return [ler(f"ram-{k}-{i}.bin") for i in range(len(regioes))]
    base_ram, base_q = ram(1), ler_quadro(os.path.join(tmp, "quadro-1.raw"))
    linhas = []
    for k, (nome, _, total) in enumerate(seqs, start=1):
        if k == 1:
            continue
        bytes_ = [m for (o, _), b, x in zip(regioes, base_ram, ram(k)) for m in mudancas(b, x, o)]
        linha = {"sequencia": nome, "quadros": total, "ram": bytes_[:MUDANCAS_MAX], "ram_mudou": len(bytes_)}
        q = ler_quadro(os.path.join(tmp, f"quadro-{k}.raw"))
        if q and base_q and q[:2] == base_q[:2]:
            dif = sum(1 for a, b in zip(q[2], base_q[2]) if a != b)
            linha["tela_mudou_pct"] = round(100 * dif / max(1, len(q[2])), 1)
        if os.path.exists(os.path.join(tmp, f"quadro-{k}.png")):
            linha["png"] = base64.b64encode(ler(f"quadro-{k}.png")).decode()
        linhas.append(linha)
    s.contagem["explorar"] = s.contagem.get("explorar", 0) + 1
    return {"segundos": segundos, "base": seqs[0][2], "linhas": linhas}

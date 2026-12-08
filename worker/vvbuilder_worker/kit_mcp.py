"""O MCP kit (stdio): o ferramental de shell do problema, que não fica no contêiner do agente (vvpost/docs/decisoes/
0001-onde-roda-cada-mcp.md).

Roda no sandbox do job (o contêiner de ferramentas), que tem o kit de PS1 e o kit de vídeo da imagem do worker e as mesmas pastas do
agente (o job, a entrada só leitura, o caderno). O agente pede executar(ferramenta, argumentos) e recebe o código de
saída e o fim da saída; a ferramenta roda na pasta do job, e o que ela grava ali o agente vê. Só as ferramentas de KIT,
sem shell: nada de pipe, redirecionamento nem comando composto (o agente monta isso com os arquivos da pasta).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

KIT = {
    "dumpsxiso": "extrai a imagem de disco do PS1 (BIN/CUE, com setores XA): dumpsxiso -x <pasta> -s <layout.xml> <.cue>",
    "mkpsxiso": "remonta a imagem de disco a partir do layout XML do dumpsxiso",
    "bchunk": "BIN/CUE para ISO",
    "7z": "lê e extrai ISO e arquivos compactados",
    "xorriso": "lê e monta ISO 9660",
    "mips-linux-gnu-objdump": "desmonta MIPS R3000 cru: -b binary -m mips:3000 -EL -D <arquivo>",
    "spimdisasm": "desmontagem por símbolo",
    "splat": "divide o binário (projetos de decomp)",
    "m2c": "MIPS para C",
    "analyzeHeadless": "Ghidra headless (prefira o MCP oraculo quando ele está ligado)",
    "pcsx-redux": "o emulador sem tela: -no-ui -bios <BIOS> -iso <.cue> -run -exec \"dofile('script.lua')\"",
    "ps1-gravar": "grava o jogo, PNGs ou duas telas lado a lado em MP4, WebM ou GIF (evidencias/midia/)",
    "ffmpeg": "converte e corta vídeo e imagem",
    "ffprobe": "mede vídeo e áudio (duração, fps, faixas); o MCP midia resume isso",
    "tesseract": "lê o texto de um PNG: tesseract quadro.png - -l por+eng --psm 11",
    "vv-transcrever": "transcreve a fala de um vídeo ou áudio (faster-whisper, offline): vv-transcrever --idioma pt arquivo",
    "vv-falar": "narração offline (Piper): vv-falar --texto roteiro.txt --saida fala.wav; prefira falar do MCP midia",
    "remotion": "renderiza um projeto Remotion: remotion render src/index.ts <composicao> saida.mp4 --browser-executable /opt/pw-browsers/...",
}
PRAZO_MAX_S = 840  # abaixo do timeout_s do catálogo (900)
LINHAS = 200
CARACTERES = 20000

FERRAMENTAS = [
    {"name": "executar",
     "description": ("Roda uma ferramenta do kit na pasta do job e devolve o código de saída e o fim da saída. Sem shell: "
                     "ferramenta é o nome, argumentos é a lista. O que ela gravar na pasta do job fica para você."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["ferramenta"],
                     "properties": {"ferramenta": {"type": "string", "enum": sorted(KIT)},
                                    "argumentos": {"type": "array", "items": {"type": "string"}},
                                    "pasta": {"type": "string", "description": "subpasta do job onde rodar (padrão: o repositório)"},
                                    "prazo_s": {"type": "integer", "minimum": 1, "maximum": PRAZO_MAX_S}}}},
    {"name": "ferramentas", "description": "As ferramentas do kit desta máquina, com o uso de cada uma.",
     "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}}},
]


def disponiveis() -> dict[str, str]:
    return {n: uso for n, uso in KIT.items() if shutil.which(n)}


def _dentro(raiz: str, pasta: str | None) -> str:
    if not pasta:
        return raiz
    destino = os.path.realpath(os.path.join(raiz, pasta))
    if destino != os.path.realpath(raiz) and not destino.startswith(os.path.realpath(raiz) + os.sep):
        raise ValueError("a pasta tem de ficar dentro do job")
    return destino


def executar(args: dict, raiz: str) -> str:
    nome = args.get("ferramenta")
    if nome not in KIT:
        raise ValueError(f"ferramenta fora do kit: {nome}")
    caminho = shutil.which(nome)
    if not caminho:
        raise ValueError(f"{nome} não está nesta máquina")
    argumentos = args.get("argumentos") or []
    if not isinstance(argumentos, list) or not all(isinstance(a, str) for a in argumentos):
        raise ValueError("argumentos é uma lista de textos")
    prazo = min(int(args.get("prazo_s") or PRAZO_MAX_S), PRAZO_MAX_S)
    try:
        r = subprocess.run([caminho, *argumentos], cwd=_dentro(raiz, args.get("pasta")), stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", timeout=prazo)
        codigo, saida = r.returncode, r.stdout
    except subprocess.TimeoutExpired as e:
        codigo, saida = "tempo esgotado", (e.stdout or "") if isinstance(e.stdout, str) else ""
    linhas = saida.splitlines()[-LINHAS:]
    return f"saída {codigo}\n" + "\n".join(linhas)[-CARACTERES:]


def ferramentas(args: dict, raiz: str) -> str:
    return "\n".join(f"- {n}: {uso}" for n, uso in sorted(disponiveis().items())) or "nenhuma ferramenta do kit nesta máquina"


ACOES = {"executar": executar, "ferramentas": ferramentas}


def responder(msg: dict, raiz: str) -> dict | None:
    metodo, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if metodo == "initialize":
        versao = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        res = {"protocolVersion": versao, "capabilities": {"tools": {}}, "serverInfo": {"name": "kit", "version": "1"}}
    elif metodo == "tools/list":
        res = {"tools": FERRAMENTAS}
    elif metodo == "tools/call":
        p = msg.get("params") or {}
        acao = ACOES.get(p.get("name"))
        if acao is None:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"ferramenta desconhecida: {p.get('name')}"}}
        try:
            res = {"content": [{"type": "text", "text": acao(p.get("arguments") or {}, raiz)}]}
        except (ValueError, OSError) as e:
            res = {"content": [{"type": "text", "text": f"{p.get('name')}: {e}"}], "isError": True}
    elif metodo == "ping":
        res = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"método desconhecido: {metodo}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": res}


def main() -> None:
    raiz = os.environ.get("VVBUILDER_KIT_RAIZ") or os.getcwd()
    for linha in sys.stdin:
        if not linha.strip():
            continue
        try:
            msg = json.loads(linha)
        except ValueError:
            continue
        if isinstance(msg, dict) and (resposta := responder(msg, raiz)) is not None:
            sys.stdout.write(json.dumps(resposta) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()

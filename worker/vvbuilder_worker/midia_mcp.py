"""O MCP midia (stdio): medir, recortar e preparar vídeo e áudio na pasta do job, sem modelo e sem rede.

Roda no contêiner de ferramentas do job (mcps.CATALOGO["midia"]), ligado pelo mecanismo "midia" para qualquer modelo. É
o que um agente que não vê nem ouve precisa para trabalhar com mídia: números no lugar de impressão. Nada aqui diz o que
é um vídeo bom; só mede, para o gate do repositório e para o próprio agente decidirem.

    inspecionar(arquivo)             duração, resolução, fps, faixas; com detalhes, os trechos pretos, congelados e em
                                     silêncio, os cortes de cena e o loudness (ffmpeg)
    quadros(arquivo, instantes)      PNGs de instantes do vídeo (até 640 de largura), para o MCP visao ver
    ocr(quadro)                      o texto de um PNG (tesseract), para conferir o que aparece na tela
    transcrever(arquivo)             a narração em texto com tempos (faster-whisper, na máquina)
    falar(texto, saida)              narração sintética offline (Piper, vozes pt-BR), para a prévia e o animatic
    previa(entrada, saida)           cópia barata do vídeo (540p, 15 fps) para conferir sem esperar o render

Só caminhos dentro da pasta do job (VVBUILDER_MIDIA_RAIZ); o que a ferramenta não tem na máquina (camada kit-video da
imagem do worker) responde com erro claro, não com silêncio. O ffmpeg e o ffprobe também vêm do kit de vídeo.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys

PRAZO_S = 540  # abaixo do timeout_s do catálogo (600)
LARGURA_MAX = 640
QUADROS_MAX = 12
TEXTO_MAX = 4000
PASTA_QUADROS = ".vvbuilder/midia"
VIDEO = (".mp4", ".webm", ".mov", ".mkv", ".gif")
AUDIO = (".wav", ".mp3", ".m4a", ".ogg", ".flac")

FERRAMENTAS = [
    {"name": "inspecionar",
     "description": ("Mede um vídeo ou áudio da pasta do job: duração, resolução, fps, faixas. Com detalhes=true, também os trechos "
                     "pretos, congelados e em silêncio, os cortes de cena e o loudness (LUFS). Use antes de decidir e depois de renderizar."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["arquivo"],
                     "properties": {"arquivo": {"type": "string", "description": "caminho dentro da pasta do job"},
                                    "detalhes": {"type": "boolean", "description": "roda os detectores (mais lento)"}}}},
    {"name": "quadros",
     "description": (f"Extrai PNGs de instantes do vídeo (até {QUADROS_MAX}, até {LARGURA_MAX} px de largura) em {PASTA_QUADROS}/ e devolve os "
                     "caminhos, para passar ao MCP visao (ver_frame) ou ao ocr."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["arquivo", "instantes"],
                     "properties": {"arquivo": {"type": "string"},
                                    "instantes": {"type": "array", "items": {"type": "number", "minimum": 0}, "maxItems": QUADROS_MAX,
                                                  "description": "segundos"}}}},
    {"name": "ocr",
     "description": "O texto visível num PNG (tesseract). Para conferir o texto na tela do vídeo, não para ler documento.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["quadro"],
                     "properties": {"quadro": {"type": "string", "description": "PNG dentro da pasta do job"},
                                    "idioma": {"type": "string", "description": "por+eng (padrão), eng..."}}}},
    {"name": "transcrever",
     "description": "A fala de um vídeo ou áudio em texto, com o tempo de cada trecho (faster-whisper, na máquina, sem rede).",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["arquivo"],
                     "properties": {"arquivo": {"type": "string"}, "idioma": {"type": "string", "description": "pt (padrão), en..."}}}},
    {"name": "falar",
     "description": ("Gera a narração de um texto num WAV (Piper, offline, vozes pt-BR). Serve para a prévia e o animatic; a voz final "
                     "vem do MCP audio quando ele está ligado."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["texto", "saida"],
                     "properties": {"texto": {"type": "string", "maxLength": TEXTO_MAX}, "saida": {"type": "string", "description": ".wav dentro da pasta do job"},
                                    "voz": {"type": "string", "description": "nome da voz do Piper (padrão: a pt-BR da imagem)"}}}},
    {"name": "previa",
     "description": "Uma cópia barata do vídeo (540p, 15 fps, crf 30) para conferir cedo, em segundos em vez de minutos.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["entrada", "saida"],
                     "properties": {"entrada": {"type": "string"}, "saida": {"type": "string", "description": ".mp4 dentro da pasta do job"},
                                    "altura": {"type": "integer", "minimum": 144, "maximum": 1080}, "fps": {"type": "integer", "minimum": 5, "maximum": 60}}}},
]
NOMES = tuple(f["name"] for f in FERRAMENTAS)


def _dentro(raiz: str, caminho: str, existir: bool = True) -> str:
    """O caminho absoluto dentro da pasta do job (ou de repo/, onde o agente trabalha); fora dela, erro."""
    if not caminho or not isinstance(caminho, str):
        raise ValueError("caminho vazio")
    raiz = os.path.realpath(raiz)
    alvo = os.path.realpath(os.path.join(raiz, caminho))
    if existir and not os.path.exists(alvo) and not os.path.isabs(caminho) and os.path.exists(no_repo := os.path.join(raiz, "repo", caminho)):
        alvo = os.path.realpath(no_repo)
    if os.path.commonpath([raiz, alvo]) != raiz:
        raise ValueError(f"{caminho} está fora da pasta do job")
    if existir and not os.path.isfile(alvo):
        raise ValueError(f"{caminho} não existe")
    return alvo


def _tem(cmd: str, camada: str = "kit-video") -> str:
    caminho = shutil.which(cmd)
    if not caminho:
        raise ValueError(f"{cmd} não está nesta máquina (camada {camada} da imagem do worker)")
    return caminho


def _falha(stderr: str) -> str:
    """As últimas linhas com conteúdo do stderr: a mensagem da exceção, não o meio de uma pilha."""
    linhas = [l.strip() for l in (stderr or "").splitlines() if l.strip()]
    return " | ".join(linhas[-3:])[-300:] or "sem detalhe"


def _rodar(cmd: list[str], prazo: int = PRAZO_S) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=prazo)
    except subprocess.TimeoutExpired:
        raise ValueError(f"{cmd[0]} passou de {prazo} s") from None


def _ffmpeg(arquivo: str, filtro: str, audio: bool = False, de: float | None = None, ate: float | None = None) -> str:
    cmd = [_tem("ffmpeg"), "-hide_banner", "-nostats"]
    if de is not None:
        cmd += ["-ss", f"{de:.3f}"]
    if ate is not None:
        cmd += ["-to", f"{ate:.3f}"]
    cmd += ["-i", arquivo, "-af" if audio else "-vf", filtro, "-f", "null", "-"]
    return _rodar(cmd).stderr


def _num(x) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ inspecionar

def forma(arquivo: str) -> dict:
    r = _rodar([_tem("ffprobe"), "-v", "error", "-print_format", "json", "-show_streams", "-show_format", arquivo], 60)
    if r.returncode != 0:
        raise ValueError(f"ffprobe: {_falha(r.stderr)}")
    probe = json.loads(r.stdout or "{}")
    v = next((s for s in probe.get("streams") or [] if s.get("codec_type") == "video"), None)
    a = next((s for s in probe.get("streams") or [] if s.get("codec_type") == "audio"), None)
    out: dict = {"duracao_s": round(_num((probe.get("format") or {}).get("duration")) or 0.0, 3),
                 "bytes": int(_num((probe.get("format") or {}).get("size")) or 0)}
    if v:
        n, _, d = str(v.get("r_frame_rate") or "0/1").partition("/")
        fps = (_num(n) or 0) / (_num(d) or 1)
        out["video"] = {"largura": v.get("width"), "altura": v.get("height"), "fps": round(fps, 3), "codec": v.get("codec_name")}
    if a:
        out["audio"] = {"codec": a.get("codec_name"), "canais": a.get("channels"), "taxa_hz": int(_num(a.get("sample_rate")) or 0)}
    return out


def _pares(saida: str, inicio: str, fim: str, dur: float) -> list[list[float]]:
    inis = [float(m.group(1)) for m in re.finditer(inicio, saida)]
    fins = [float(m.group(1)) for m in re.finditer(fim, saida)]
    return [[round(i, 2), round(fins[k] if k < len(fins) else dur, 2)] for k, i in enumerate(inis)]


def detalhes(arquivo: str, f: dict) -> dict:
    dur = f.get("duracao_s") or 0.0
    out: dict = {}
    if f.get("video"):
        out["pretos"] = _pares(_ffmpeg(arquivo, "blackdetect=d=0.5:pic_th=0.98"), r"black_start:([\d.]+)", r"black_end:([\d.]+)", dur)
        out["congelados"] = _pares(_ffmpeg(arquivo, "freezedetect=n=-60dB:d=1"), r"freeze_start: ([\d.]+)", r"freeze_end: ([\d.]+)", dur)
        cortes = [round(float(m.group(1)), 2) for m in re.finditer(r"pts_time:([\d.]+)", _ffmpeg(arquivo, "select=gt(scene\\,0.3),showinfo"))]
        out["cortes"] = cortes[:200]
        out["cortes_por_10s"] = round(len(cortes) / dur * 10, 2) if dur else None
        # Diferença média entre quadros consecutivos (0 a 255): um vídeo parado fica perto de 0.
        mov = [float(m.group(1)) for m in re.finditer(r"YAVG=([\d.]+)", _ffmpeg(
            arquivo, "scale=160:-1,format=gray,tblend=all_mode=difference,signalstats,metadata=print:key=lavfi.signalstats.YAVG"))][1:]
        out["movimento_medio"] = round(sum(mov) / len(mov), 3) if mov else None
    if f.get("audio"):
        out["silencios"] = _pares(_ffmpeg(arquivo, "silencedetect=n=-40dB:d=1", audio=True), r"silence_start: ([\d.]+)", r"silence_end: ([\d.]+)", dur)
        # Só o resumo: a linha de cada quadro também traz "I: … LUFS", e a primeira é sempre -70. framelog=verbose tira essas
        # linhas do stderr; "quiet" não serve, porque o ffmpeg 5.1 da imagem (Debian 12) o recusa e o resumo sai 0.0.
        lu = re.search(r"Integrated loudness:\s*I:\s+(-?[\d.]+) LUFS", _ffmpeg(arquivo, "ebur128=framelog=verbose", audio=True))
        out["loudness_lufs"] = float(lu.group(1)) if lu else None
    return out


def inspecionar(args: dict, raiz: str) -> str:
    arquivo = _dentro(raiz, args.get("arquivo"))
    f = forma(arquivo)
    if args.get("detalhes"):
        f["detalhes"] = detalhes(arquivo, f)
    return json.dumps(f, ensure_ascii=False)


# ------------------------------------------------------------------ quadros, ocr, transcrever

def quadros(args: dict, raiz: str) -> str:
    arquivo = _dentro(raiz, args.get("arquivo"))
    instantes = args.get("instantes")
    if not isinstance(instantes, list) or not instantes or len(instantes) > QUADROS_MAX or not all(isinstance(t, (int, float)) and t >= 0 for t in instantes):
        raise ValueError(f"instantes: lista de 1 a {QUADROS_MAX} segundos")
    pasta = os.path.join(_pasta_de_trabalho(raiz), PASTA_QUADROS)
    os.makedirs(pasta, exist_ok=True)
    nome = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(arquivo))[-40:]
    saidas = []
    for t in instantes:
        png = os.path.join(pasta, f"{nome}-{float(t):07.2f}.png")
        r = _rodar([_tem("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{float(t):.3f}", "-i", arquivo,
                    "-frames:v", "1", "-vf", f"scale='min({LARGURA_MAX},iw)':-2", png], 120)
        if r.returncode != 0 or not os.path.isfile(png):
            raise ValueError(f"quadro em {t} s não extraído: {_falha(r.stderr)}")
        saidas.append(png)
    return "\n".join(saidas)


def _pasta_de_trabalho(raiz: str) -> str:
    """Onde o agente trabalha: repo/ dentro da pasta do job, quando existe."""
    repo = os.path.join(raiz, "repo")
    return repo if os.path.isdir(repo) else raiz


def ocr(args: dict, raiz: str) -> str:
    quadro = _dentro(raiz, args.get("quadro"))
    if not quadro.lower().endswith(".png"):
        raise ValueError("só PNG (use quadros antes)")
    idioma = str(args.get("idioma") or "por+eng")
    if not re.fullmatch(r"[a-z_+]{3,20}", idioma):
        raise ValueError("idioma: códigos do tesseract, como por+eng")
    r = _rodar([_tem("tesseract"), quadro, "-", "-l", idioma, "--psm", "11"], 120)
    texto = " ".join(r.stdout.split())
    return texto[:TEXTO_MAX] if texto else "(nenhum texto lido)"


def transcrever(args: dict, raiz: str) -> str:
    arquivo = _dentro(raiz, args.get("arquivo"))
    if not arquivo.lower().endswith(VIDEO + AUDIO):
        raise ValueError("só vídeo ou áudio")
    idioma = str(args.get("idioma") or "pt")
    if not re.fullmatch(r"[a-z]{2}", idioma):
        raise ValueError("idioma: código de duas letras")
    r = _rodar([_tem("vv-transcrever"), "--idioma", idioma, arquivo])
    if r.returncode != 0:
        raise ValueError(f"transcrição falhou: {_falha(r.stderr)}")
    return r.stdout.strip()[:20000] or "(sem fala)"


# ------------------------------------------------------------------ falar, previa

def falar(args: dict, raiz: str) -> str:
    texto = str(args.get("texto") or "").strip()
    if not texto or len(texto) > TEXTO_MAX:
        raise ValueError(f"texto: de 1 a {TEXTO_MAX} caracteres")
    saida = _dentro(raiz, args.get("saida"), existir=False)
    if not saida.lower().endswith(".wav"):
        raise ValueError("saida: .wav")
    os.makedirs(os.path.dirname(saida), exist_ok=True)
    cmd = [_tem("vv-falar"), "--saida", saida]
    if voz := args.get("voz"):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", str(voz)):
            raise ValueError("voz: nome simples")
        cmd += ["--voz", str(voz)]
    r = subprocess.run(cmd, input=texto, capture_output=True, text=True, errors="replace", timeout=PRAZO_S)
    if r.returncode != 0 or not os.path.isfile(saida):
        raise ValueError(f"a voz falhou: {_falha(r.stderr)}")
    return json.dumps({"saida": saida, **forma(saida)}, ensure_ascii=False)


def previa(args: dict, raiz: str) -> str:
    entrada = _dentro(raiz, args.get("entrada"))
    saida = _dentro(raiz, args.get("saida"), existir=False)
    if not saida.lower().endswith(".mp4"):
        raise ValueError("saida: .mp4")
    altura = int(args.get("altura") or 540)
    fps = int(args.get("fps") or 15)
    os.makedirs(os.path.dirname(saida), exist_ok=True)
    r = _rodar([_tem("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-i", entrada,
                "-vf", f"scale=-2:{altura},fps={fps}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "96k", saida])
    if r.returncode != 0 or not os.path.isfile(saida):
        raise ValueError(f"prévia falhou: {_falha(r.stderr)}")
    return json.dumps({"saida": saida, **forma(saida)}, ensure_ascii=False)


EXECUTAR = {"inspecionar": inspecionar, "quadros": quadros, "ocr": ocr, "transcrever": transcrever, "falar": falar, "previa": previa}


def responder(msg: dict, raiz: str) -> dict | None:
    metodo, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if metodo == "initialize":
        versao = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
        res = {"protocolVersion": versao, "capabilities": {"tools": {}}, "serverInfo": {"name": "midia", "version": "1"}}
    elif metodo == "tools/list":
        res = {"tools": FERRAMENTAS}
    elif metodo == "tools/call":
        p = msg.get("params") or {}
        nome = p.get("name")
        if nome not in EXECUTAR:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"ferramenta desconhecida: {nome}"}}
        try:
            res = {"content": [{"type": "text", "text": EXECUTAR[nome](p.get("arguments") or {}, raiz)}]}
        except (ValueError, OSError, subprocess.SubprocessError) as e:
            res = {"content": [{"type": "text", "text": f"{nome}: {e}"}], "isError": True}
    elif metodo == "ping":
        res = {}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"método desconhecido: {metodo}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": res}


def main() -> None:
    raiz = os.environ.get("VVBUILDER_MIDIA_RAIZ") or os.getcwd()
    for linha in sys.stdin:
        if not linha.strip():
            continue
        try:
            msg = json.loads(linha)
        except ValueError:
            continue
        if isinstance(msg, dict) and (resposta := responder(msg, raiz)) is not None:
            sys.stdout.write(json.dumps(resposta, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()

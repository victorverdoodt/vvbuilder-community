"""O que o worker prepara para o Revisor antes do agente: as checagens mecânicas (escopo do item e artefatos que só os
gates ou a evidência gravam), que mandam o passo direto ao Fixer sem gastar o Revisor, e a conferência visual, com os
quadros da evidência em PNG para o MCP visao.

O caso é o DW3: o Revisor lia só o JSON da evidência e, em 6 passadas, não viu que o spike 2 (job 311) mostrava só a
sombra e o pé, nem que o clone do item 26 (job 313) seguia o jogador. E barrava por escopo e por artefato regravado o
que uma conta de arquivos resolve.

Configuração, toda opcional:
- no item do backlog, "escopo": ["src/m2/*", "tests/test_m2*"] — o item só muda esses caminhos (fnmatch, o * cobre a
  barra);
- no vvbuilder.json, "artefatos": ["evidencias/*.json"] — o que os gates e a evidência gravam; o diff do item não muda;
- no item do backlog, "produz": ["prototipo/*", "roteiro.md"] — o que o item deixa no repositório além do pedido (o protótipo,
  a pesquisa, o roteiro, a documentação); sem um arquivo que case com cada caminho, o passo volta ao Fixer. É o "nada se
  perde" da entrega que não é código, como gate e não como regra.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
from typing import Callable

Log = Callable[[str], None]

QUADROS = ".vvbuilder/revisor-quadros"
MAX_QUADROS = 8
POR_ARQUIVO = 4
IMAGENS = (".png", ".gif", ".jpg", ".jpeg", ".webp")
VIDEOS = (".mp4", ".webm", ".gif")
MIDIA = "evidencias/midia"
# O critério que só se prova vendo a tela.
TELA = re.compile(r"\b(tela|screen|frame|quadro|sprite|imagem|visual|aparec\w*|mostra\w*|renderiz\w*|gif|v[ií]deo|captura)\b", re.I)


def _casa(caminho: str, padroes: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(caminho, p) for p in padroes)


def _lista(valor: object) -> list[str]:
    return [p for p in valor if isinstance(p, str) and p.strip()] if isinstance(valor, list) else []


def artefatos(repo: str) -> list[str]:
    try:
        with open(os.path.join(repo, "vvbuilder.json"), encoding="utf-8") as f:
            return _lista(json.load(f).get("artefatos"))
    except (OSError, ValueError, AttributeError):
        return []


def mecanico(arquivos: list[str], escopo: list[str], gravados: list[str], faltam: list[str] | None = None) -> list[dict]:
    """Os achados das checagens mecânicas sobre os arquivos do diff: fora do escopo do item, artefato regravado e o que o
    item devia produzir e não está no repositório (faltam: os caminhos de "produz" sem arquivo)."""
    achados = []
    if faltam:
        achados.append({"gravidade": "bloqueante", "categoria": "issue", "arquivo": faltam[0], "linha": 0, "confianca": 1.0, "mecanico": "produz",
                        "texto": f"O item declara que produz {', '.join(faltam)} e o repositório não tem arquivo nenhum nesses caminhos. "
                                 "Produza-os (o protótipo, a pesquisa, o roteiro, a documentação são entregáveis do projeto) ou, se o item não "
                                 "os produz mesmo, tire do \"produz\" dele no backlog."})
    fora = [a for a in arquivos if escopo and not _casa(a, escopo)]
    if fora:
        achados.append({"gravidade": "bloqueante", "categoria": "issue", "arquivo": fora[0], "linha": 0, "confianca": 1.0, "mecanico": "escopo",
                        "texto": f"Fora do escopo do item ({', '.join(escopo)}): {', '.join(fora[:10])}"
                                 + (f" e mais {len(fora) - 10}" if len(fora) > 10 else "")
                                 + ". Volte esses arquivos ao que estão na principal (git checkout <base> -- <arquivo>), ou, se o "
                                   "item precisa deles, ponha o caminho no \"escopo\" do item no backlog."})
    regravados = [a for a in arquivos if _casa(a, gravados)]
    if regravados:
        achados.append({"gravidade": "bloqueante", "categoria": "manutencao", "arquivo": regravados[0], "linha": 0, "confianca": 1.0,
                        "mecanico": "artefatos",
                        "texto": f"Artefato que só os gates e a evidência gravam (\"artefatos\" no vvbuilder.json) mudou no diff: "
                                 f"{', '.join(regravados[:10])}. Volte ao que está na principal; quem o grava é a esteira."})
    return achados


def nao_produzidos(repo: str, produz: list[str], git: Callable[..., str]) -> list[str]:
    """Os caminhos de "produz" sem arquivo no repositório (os versionados e os novos; um padrão com * casa qualquer um deles)."""
    if not produz:
        return []
    try:
        existentes = [a for a in git(["ls-files", "--cached", "--others", "--exclude-standard"], repo).splitlines() if a.strip()]
    except RuntimeError:
        existentes = []
    faltam = []
    for p in produz:
        padrao = p.rstrip("/")
        casa = any(a == padrao or a.startswith(padrao + "/") or fnmatch.fnmatchcase(a, padrao) or fnmatch.fnmatchcase(a, padrao.rstrip("*") + "*")
                   for a in existentes)
        if not casa:
            faltam.append(p)
    return faltam


def _sem_sha256_do_canal(valor: object) -> object:
    """O JSON sem o "sha256" que o canal grava ao lado de um caminho de evidencias/midia/ (canal.publicar). Um "sha256" de
    outro objeto (o de um binário, por exemplo) fica: mudar esse é mudar o artefato."""
    if isinstance(valor, dict):
        cita_midia = any(isinstance(v, str) and v.strip().lstrip("./").startswith("evidencias/midia/") for v in valor.values())
        return {k: _sem_sha256_do_canal(v) for k, v in valor.items() if not (k == "sha256" and cita_midia)}
    if isinstance(valor, list):
        return [_sem_sha256_do_canal(v) for v in valor]
    return valor


def so_sha256_do_canal(repo: str, base: str, arquivo: str, git: Callable[..., str]) -> bool:
    """O artefato do diff só ganhou ou trocou o sha256 que o canal grava (job 704 do DW3, 26/11: a esteira regravava o
    evidencias/recomp.json a cada gate e a checagem barrava o Fixer por isso)."""
    if not arquivo.lower().endswith(".json"):
        return False
    try:
        antes = json.loads(git(["show", f"{base}:{arquivo}"], repo))
        depois = json.loads(git(["show", f":{arquivo}"], repo))
    except (RuntimeError, subprocess.CalledProcessError, ValueError):
        return False
    return _sem_sha256_do_canal(antes) == _sem_sha256_do_canal(depois)


def checar(repo: str, base: str, task: dict, git: Callable[..., str], log: Log) -> dict | None:
    """O resultado do passo quando a checagem mecânica falha (sem rodar o Revisor), senão None."""
    escopo = _lista(task.get("escopo"))
    gravados = artefatos(repo)
    produz = _lista(task.get("produz"))
    if not escopo and not gravados and not produz:
        return None
    arquivos = [a for a in git(["diff", "--cached", "--name-only", base], repo).splitlines() if a.strip()]
    if gravados:
        # O sha256 que o próprio canal grava no JSON de evidência não é mudança do agente.
        arquivos = [a for a in arquivos if not (_casa(a, gravados) and so_sha256_do_canal(repo, base, a, git))]
    achados = mecanico(arquivos, escopo, gravados, nao_produzidos(repo, produz, git))
    if not achados:
        log(f"[revisor] checagem mecânica ok ({len(arquivos)} arquivo(s){', escopo do item' if escopo else ''}{', artefatos' if gravados else ''}"
            f"{', produz' if produz else ''})")
        return None
    log(f"[revisor] checagem mecânica: {len(achados)} achado(s); o passo vai ao Fixer sem o Revisor")
    return {"veredito": "mudar", "resumo": "A checagem mecânica (escopo do item, artefatos e o que o item produz) barrou antes do Revisor.",
            "achados": achados, "mecanico": True}


def _citados(valor: object) -> list[str]:
    """Os caminhos de evidencias/midia/ citados num JSON (em qualquer campo, em qualquer profundidade)."""
    if isinstance(valor, str):
        v = valor.strip().lstrip("./")
        return [v] if v.startswith(MIDIA + "/") and v.lower().endswith(IMAGENS + VIDEOS) and ".." not in v.split("/") else []
    if isinstance(valor, dict):
        return [c for v in valor.values() for c in _citados(v)]
    if isinstance(valor, list):
        return [c for v in valor for c in _citados(v)]
    return []


def declarada(repo: str, arquivos: list[str]) -> list[str]:
    """A mídia que os JSONs de evidência do diff citam (evidencias/m8.json: "midia": {"arquivo": "evidencias/midia/m8-troca.gif"}),
    que existe na pasta do job."""
    out: list[str] = []
    for a in arquivos:
        if not a.lower().endswith(".json") or not a.startswith("evidencias/"):
            continue
        try:
            with open(os.path.join(repo, a), encoding="utf-8") as f:
                dados = json.load(f)
        except (OSError, ValueError):
            continue
        for c in _citados(dados):
            caminho = os.path.join(repo, c)
            if os.path.isfile(caminho) and not os.path.islink(caminho):
                out.append(c)
    return list(dict.fromkeys(out))


def _midia(repo: str, arquivos: list[str], git: Callable[..., str] | None = None) -> list[str]:
    """As imagens e os vídeos da evidência deste job: os do diff e a mídia que os JSONs de evidência do diff citam. Sem
    nenhuma citada, os de evidencias/midia (fora do git, vão para o painel) gravados depois que a pasta do job nasceu. O que
    já estava na principal e não mudou é de outro item (job #320 do DW3: um item sem nada visual recebeu os quadros de
    outros itens); e a suíte inteira dos gates regrava a mídia de todos os itens depois do clone (job #401: 316 arquivos,
    e os 8 quadros saíram dos primeiros na ordem alfabética, de outros itens), por isso a citada vem antes."""
    out = [a for a in arquivos if a.lower().endswith(IMAGENS + VIDEOS) and os.path.isfile(os.path.join(repo, a))]
    citada = declarada(repo, arquivos)
    if citada:
        return list(dict.fromkeys(citada + out))
    pasta = os.path.join(repo, MIDIA)
    if os.path.isdir(pasta) and not os.path.islink(pasta):
        versionados = set()
        if git is not None:
            try:
                versionados = set(git(["ls-files", "--", MIDIA], repo).splitlines())
            except RuntimeError:
                pass
        nasceu = _nascimento(repo)
        for n in sorted(os.listdir(pasta)):
            rel, caminho = f"{MIDIA}/{n}", os.path.join(pasta, n)
            if not n.lower().endswith(IMAGENS + VIDEOS) or not os.path.isfile(caminho) or os.path.islink(caminho):
                continue
            if rel in versionados and rel not in arquivos:
                continue  # da principal, sem mudança neste job
            if rel not in versionados and nasceu and os.path.getmtime(caminho) < nasceu:
                continue  # de antes da pasta do job
            out.append(rel)
    return list(dict.fromkeys(out))


def _nascimento(repo: str) -> float:
    """Quando a pasta do job foi clonada (o .git/description nasce no clone e não muda); 0 sem ele."""
    try:
        return os.path.getmtime(os.path.join(repo, ".git", "description"))
    except OSError:
        return 0.0


def _duracao(caminho: str) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", caminho],
                       capture_output=True, text=True, timeout=60)
    try:
        return max(float(r.stdout.strip()), 0.0)
    except ValueError:
        return 0.0


def _quadros(repo: str, rel: str, saida: str, n: int) -> list[str]:
    """Até n PNGs espalhados pelo arquivo (o começo, o meio e o fim do vídeo ou do GIF), até 640 de largura."""
    origem = os.path.join(repo, rel)
    nome = re.sub(r"[^A-Za-z0-9._-]", "_", rel)[-60:]
    if not shutil.which("ffmpeg"):
        if not rel.lower().endswith(".png"):
            return []
        destino = os.path.join(saida, nome)
        shutil.copyfile(origem, destino)
        return [destino]
    dur = _duracao(origem) if shutil.which("ffprobe") else 0.0
    filtro = (f"fps={n / dur:.4f}," if dur > 0 else "") + "scale='min(640,iw)':-2"
    padrao = os.path.join(saida, f"{nome}-%02d.png")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", origem, "-vf", filtro, "-frames:v", str(n), padrao],
                   capture_output=True, timeout=120)
    return sorted(os.path.join(saida, f) for f in os.listdir(saida) if f.startswith(f"{nome}-") and f.endswith(".png"))


# O começo do bloco {{visual}} quando a evidência tem imagem ou vídeo (os quadros que o Revisor precisa abrir).
OBRIGATORIA = "## Conferência visual (obrigatória)"


# O que o último visual() viu na mídia de cada pasta de job: quantos arquivos e os grupos idênticos byte a byte.
_MIDIA: dict[str, dict] = {}


def duplicados(repo: str, midia: list[str]) -> list[list[str]]:
    """Os grupos de arquivos de mídia idênticos byte a byte (DW3, job 431: o m7-invocacao.gif era cópia do m7-campo.gif,
    e o critério pedia os dois momentos)."""
    por_hash: dict[str, list[str]] = {}
    for rel in midia:
        try:
            with open(os.path.join(repo, rel), "rb") as f:
                por_hash.setdefault(hashlib.sha256(f.read()).hexdigest(), []).append(rel)
        except OSError:
            continue
    return [g for g in por_hash.values() if len(g) > 1]


def conferencia(bloco: str, vistos: int | None, repo: str | None = None) -> dict:
    """O que a revisão diz ao orquestrador sobre a conferência visual (graph.visual_inconclusiva): se havia o que ver, se
    havia quadros, quantas chamadas ao MCP visao o Revisor fez, quantos arquivos de mídia havia e os que se repetem byte a
    byte. Sem bloco, nada: o critério não pede tela."""
    if not bloco:
        return {}
    m = _MIDIA.get(repo or "", {})
    return {"visual_exigido": True, "visual_quadros": bloco.startswith(OBRIGATORIA),
            **({"visual_vistos": vistos} if vistos is not None else {}),
            **({"visual_arquivos": m["arquivos"]} if m.get("arquivos") else {}),
            **({"visual_duplicados": m["duplicados"]} if m.get("duplicados") else {})}


def visual(repo: str, base: str, task: dict, git: Callable[..., str], log: Log) -> str:
    """O bloco {{visual}} do prompt: com imagem ou vídeo na evidência, os quadros e a conferência obrigatória; com o
    critério falando de tela e sem imagem, o aviso; senão vazio."""
    criterio = str(task.get("criterio") or "")
    arquivos = [a for a in git(["diff", "--cached", "--name-only", base], repo).splitlines() if a.strip()]
    midia = _midia(repo, arquivos, git)
    fala_de_tela = bool(TELA.search(criterio))
    if not midia:
        if not fala_de_tela:
            return ""
        return ("## Conferência visual\n\nO critério fala do que aparece na tela, mas a evidência não tem imagem nem vídeo. Se o "
                "critério só se prova vendo a tela (e não pela RAM ou por um hash de frame), isso é um achado bloqueante de "
                "categoria issue. Preencha `visual` com o que a evidência mostra e o que o critério pede.\n\n")
    iguais = duplicados(repo, midia)
    _MIDIA[repo] = {"arquivos": len(midia), "duplicados": iguais}
    saida = os.path.join(repo, QUADROS)
    shutil.rmtree(saida, ignore_errors=True)
    os.makedirs(saida, exist_ok=True)
    quadros: list[str] = []
    for rel in midia:
        if len(quadros) >= MAX_QUADROS:
            break
        try:
            quadros += _quadros(repo, rel, saida, min(POR_ARQUIVO, MAX_QUADROS - len(quadros)))
        except (OSError, subprocess.SubprocessError) as e:
            log(f"[revisor] quadros de {rel} não extraídos: {e}")
    # O caminho inteiro: o MCP visao não roda na pasta do repositório (job #401: o relativo deu ENOENT).
    quadros = [os.path.abspath(q) for q in quadros[:MAX_QUADROS]]
    log(f"[revisor] conferência visual: {len(midia)} arquivo(s) de mídia, {len(quadros)} quadro(s) para o MCP visao")
    linhas = "\n".join(f"- {q}" for q in quadros) or "(os quadros não foram extraídos: abra os arquivos abaixo)"
    return (f"{OBRIGATORIA}\n\n"
            + f"A evidência do item tem imagem ou vídeo ({', '.join(midia[:8])}). Antes do veredito, passe cada quadro abaixo pelo "
            "MCP visao, com ver_frame(caminho, pergunta), e pergunte pelo que o critério pede ver (o personagem inteiro, "
            "quantos, onde, se acompanha o jogador). Não aceite o JSON da evidência no lugar da imagem. Com o MCP oraculo "
            "na sua lista, você pode reproduzir a prova com rodar_jogo. Preencha `visual` com o que a imagem mostra e o que "
            "o critério pede; se não baterem, `bate` é false e há um achado bloqueante de categoria issue. Sem o MCP visao, "
            "diga em `imagem_mostra` que não conseguiu ver e deixe `bate` como null.\n\n"
            + ("Arquivos idênticos byte a byte na evidência: " + "; ".join(" = ".join(g) for g in iguais)
               + ". Se o critério pede momentos diferentes, a cópia não prova o segundo: achado bloqueante de categoria issue.\n\n"
               if iguais else "")
            + f"Quadros:\n{linhas}\n\n")


# O diff com a função inteira em volta de cada mudança (git diff --function-context), com o mecanismo "contexto": o
# Revisor vê o que a mudança toca sem abrir o arquivo. Só quando cabe: até FUNCOES_FATOR vezes o diff normal e
# FUNCOES_MAX caracteres; passou disso, o diff normal (o arquivo grande inteiro como "função" não ajuda ninguém).
FUNCOES_FATOR = 3
FUNCOES_MAX = 60_000


def com_funcoes(diff: str, com_contexto: Callable[[], str]) -> str:
    if not diff.strip():
        return diff
    try:
        largo = com_contexto()
    except RuntimeError:
        return diff
    return largo if largo.strip() and len(largo) <= min(FUNCOES_MAX, FUNCOES_FATOR * len(diff)) else diff

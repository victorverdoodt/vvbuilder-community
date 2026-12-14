"""O brief da frente que a central abre (aprendizados do Claude Code, C10). A Anthropic mede que o brief ruim faz o
subagente repetir trabalho: ele precisa do objetivo, do formato da saída, das fontes e dos limites da tarefa, porque não
herda a conversa do líder. E o subagente recebe na largada a lista dos irmãos a quem pode escrever.

Aqui, a execução com origem "central" só abre com as quatro partes no pedido (objetivo, pronto, área de arquivos, o que
não tocar; 422 com o modelo quando falta alguma) e leva no fim do pedido as frentes da central ainda abertas no mesmo
repositório, com id, título e área, tirada na largada: para a conversa direta entre frentes (canal_postar com
para "job:<n>") e para não pôr duas frentes no mesmo arquivo. A área sobreposta vira aviso no pedido e na resposta.
A área fica em jobs.ticket.area, para a lista das próximas."""
from __future__ import annotations

import re

from . import central, db

# Cada parte e os rótulos aceitos no começo de uma linha ("Objetivo:", "## Pronto quando", "- **Área**: ...").
PARTES = {
    "objetivo": ("objetivo",),
    "pronto": ("pronto quando", "pronto", "critério de pronto", "criterio de pronto"),
    "area": ("área de arquivos", "area de arquivos", "área", "area", "arquivos"),
    "nao_tocar": ("não tocar", "nao tocar", "não mexer", "nao mexer", "fora do escopo"),
}
NOMES = {"objetivo": "Objetivo", "pronto": "Pronto quando", "area": "Área de arquivos", "nao_tocar": "Não tocar"}
MODELO = "\n".join(f"## {NOMES[k]}\n..." for k in PARTES)
IRMAS_MAX = 12
_ROTULOS = sorted(((r, k) for k, rs in PARTES.items() for r in rs), key=lambda x: -len(x[0]))
_LINHA = re.compile(r"^\s*(?:#{1,4}\s*|[-*]\s+)?\**\s*(?P<rotulo>[^\n:*#]{3,40}?)\s*\**\s*(?::|$)(?P<resto>.*)$", re.I)


def partes(texto: str) -> dict[str, str]:
    """As partes achadas no pedido, cada uma com o texto dela (o resto da linha do rótulo e as linhas até o próximo)."""
    achadas: dict[str, list[str]] = {}
    atual: str | None = None
    for linha in str(texto or "").splitlines():
        m = _LINHA.match(linha)
        chave = None
        if m:
            rotulo = m["rotulo"].strip().lower()
            chave = next((k for r, k in _ROTULOS if rotulo == r), None)
        if chave:
            atual = chave
            achadas.setdefault(chave, []).append(m["resto"].strip().lstrip("*").strip())
        elif atual:
            if re.match(r"^\s*#{1,4}\s", linha):
                atual = None
            else:
                achadas[atual].append(linha.strip())
    return {k: " ".join(x for x in v if x).strip() for k, v in achadas.items() if " ".join(v).strip()}


def faltam(texto: str) -> list[str]:
    achadas = partes(texto)
    return [NOMES[k] for k in PARTES if k not in achadas]


def _caminhos(area: str) -> list[str]:
    """Os caminhos de uma área escrita à mão: o que parece arquivo ou pasta, sem o curinga do fim."""
    out = []
    for t in re.split(r"[\s,;`'\"()]+", str(area or "")):
        t = t.strip().rstrip(".").removeprefix("./")
        if "/" in t or re.search(r"\.\w{1,6}$", t):
            out.append(re.sub(r"(/\*\*?)+$|/$|\*+$", "", t))
    return [c for c in out if c]


def sobrepoe(a: str, b: str) -> list[str]:
    """Onde as duas áreas se cobrem (um caminho igual ou dentro do outro): o mais fundo de cada par."""
    def dentro(x: str, y: str) -> bool:
        return x == y or x.startswith(y.rstrip("/") + "/")
    return sorted({x if dentro(x, y) else y for x in _caminhos(a) for y in _caminhos(b) if dentro(x, y) or dentro(y, x)})


def irmas(repo: str) -> list[dict]:
    """As frentes da central ainda abertas no repositório, com a área de cada uma."""
    return db.q("""SELECT id, title, status, ticket->>'area' AS area FROM jobs
                    WHERE origem = %s AND repo = %s AND NOT (status = ANY(%s)) ORDER BY id LIMIT %s""",
                central.ORIGEM, repo, list(central.TERMINADAS), IRMAS_MAX)


def anexar(issue: str, lista: list[dict], area: str) -> tuple[str, list[str]]:
    """O pedido com a lista das irmãs no fim, e os avisos de área sobreposta."""
    if not lista:
        return issue, []
    avisos = []
    linhas = []
    for f in lista:
        comum = sobrepoe(area, f.get("area") or "")
        if comum:
            avisos.append(f"#{f['id']} {f.get('title') or ''} também mexe em {', '.join(comum)}")
        linhas.append(f"- #{f['id']} {f.get('title') or ''} ({f.get('status')}): área {f.get('area') or 'não dita'}")
    bloco = ("\n\n## Frentes irmãs abertas (na largada)\n" + "\n".join(linhas) +
             "\nPara falar com uma: canal_postar com para \"job:<n>\". Não edite arquivo da área de outra frente: "
             "pergunte a ela antes.")
    if avisos:
        bloco += "\nÁrea em comum: " + "; ".join(avisos) + "."
    return issue + bloco, avisos


def exigir(issue: str, quem: str | None) -> str | None:
    """Para a execução da central: 422 com o modelo quando falta parte do brief; senão a área dele."""
    if not central.e_central(quem):
        return None
    from fastapi import HTTPException
    falta = faltam(issue)
    if falta:
        db.log("central", f"brief recusado: falta {', '.join(falta)}")
        raise HTTPException(422, f"Brief da frente incompleto: falta {', '.join(falta)}. A frente não herda a conversa; "
                                 f"escreva as quatro partes no pedido:\n{MODELO}")
    return partes(issue).get("area", "")[:500]

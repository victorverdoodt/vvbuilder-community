"""Anexos na conversa do painel: a pessoa manda imagem, vídeo, log ou texto junto da mensagem, e o agente lê da pasta.

Os bytes ficam onde ficam os do canal do job (canal.py: pelo sha256, no bucket do VVCloud ou no volume do orquestrador,
com os mesmos formatos aceitos). A mensagem da conversa guarda em info.anexos o sha256, o nome, o tipo e o caminho
relativo em que o arquivo aparece na pasta da conversa; uma nota da pessoa no canal do job cita os mesmos sha256, o que
deixa o worker baixá-los (a rota do worker confere que o anexo está no canal de um job do repositório) e a retenção de
90 dias valer como para os outros anexos.

Na pasta, os arquivos ficam em .vvbuilder-anexos/turno-N/<nome>, fora do git (o .git/info/exclude do job): não entram
no diff da conversa, no checkpoint nem no Virar job. O worker baixa os de todos os turnos que faltam na máquina, então
a conversa que muda de máquina continua com eles.

    POST /api/conversas/anexos?nome=...   sobe um arquivo (o corpo é o arquivo; com base64=true, o arquivo em base64, para
                                          quem só manda texto, como os plugins do VVPost); devolve o sha256, que vai em
                                          "anexos" no POST /api/conversas (a primeira mensagem) ou no .../mensagens
"""

from __future__ import annotations

import binascii

from fastapi import APIRouter, HTTPException, Request

from . import canal, db

router = APIRouter()

PASTA = ".vvbuilder-anexos"
POR_MENSAGEM = 10


def validar(shas: list[str]) -> list[dict]:
    """Os anexos da mensagem, na ordem, com o que se sabe de cada um. 400 no que não foi subido ou expirou."""
    if len(shas) > POR_MENSAGEM:
        raise HTTPException(400, f"Até {POR_MENSAGEM} anexos por mensagem.")
    out: list[dict] = []
    for sha in dict.fromkeys(s.strip().lower() for s in shas):
        if not canal.SHA.match(sha):
            raise HTTPException(400, f"anexo {sha[:12]!r}: o sha256 que o POST /api/conversas/anexos devolveu")
        meta = db.one("SELECT sha256, mime, bytes, nome, expirado_em FROM canal_anexos WHERE sha256 = %s", sha)
        if meta is None:
            raise HTTPException(400, f"anexo {sha[:12]}: suba o arquivo antes (POST /api/conversas/anexos)")
        if meta["expirado_em"] is not None:
            raise HTTPException(400, f"anexo {sha[:12]} ({meta['nome']}) expirou; suba de novo")
        out.append({"sha256": sha, "mime": meta["mime"], "bytes": int(meta["bytes"]), "nome": meta["nome"]})
    return out


def com_caminhos(anexos: list[dict], turno: int) -> list[dict]:
    """O caminho de cada um na pasta da conversa; o mesmo nome duas vezes na mensagem ganha um número na frente."""
    usados: set[str] = set()
    out = []
    for i, a in enumerate(anexos):
        nome = a["nome"] if a["nome"] not in usados else f"{i + 1}-{a['nome']}"
        usados.add(nome)
        out.append({**a, "caminho": f"{PASTA}/turno-{turno}/{nome}"})
    return out


def registrar(job_id: int, turno: int, anexos: list[dict], por: str) -> None:
    """A nota da pessoa no canal do job com os sha256: o worker pode baixá-los e a retenção os conta."""
    if anexos:
        canal.postar(job_id, f"turno-{turno}", "pessoa" if por in ("", "painel", "pessoa") else f"pessoa:{por}"[:60], "nota",
                     "Anexos da mensagem do turno %d: %s" % (turno, ", ".join(a["nome"] for a in anexos)), [a["sha256"] for a in anexos])


def da_conversa(job_id: int) -> list[dict]:
    """Os anexos de todas as mensagens da pessoa, para o worker pôr na pasta os que faltam."""
    out = []
    for m in db.q("SELECT info FROM conversa_mensagens WHERE job_id = %s AND autor = 'pessoa' AND info ? 'anexos' ORDER BY id", job_id):
        out += [{"sha256": a["sha256"], "caminho": a["caminho"]} for a in (m["info"] or {}).get("anexos") or []]
    return out


def _tamanho(n: int) -> str:
    return f"{n} bytes" if n < 1024 else f"{n // 1024} KB" if n < 1024 * 1024 else f"{n / (1024 * 1024):.1f} MB"


def bloco(anexos: list[dict]) -> str:
    """O que o agente lê junto da mensagem: onde está cada arquivo."""
    if not anexos:
        return ""
    linhas = [f"- {a['caminho']} ({a['mime']}, {_tamanho(int(a.get('bytes') or 0))})" for a in anexos]
    return ("\n\nA pessoa anexou a esta mensagem (na pasta da conversa, fora do git; abra com a ferramenta de leitura, "
            "imagens também):\n" + "\n".join(linhas))


@router.post("/api/conversas/anexos", status_code=201)
async def subir_anexo_conversa(request: Request, nome: str, base64: bool = False):
    """Sobe um arquivo (imagem, vídeo, log ou texto; em base64 com base64=true) para ir junto de uma mensagem da conversa; devolve o sha256."""
    conteudo = await request.body()
    if base64:
        try:
            conteudo = binascii.a2b_base64(conteudo.strip(), strict_mode=True)
        except (binascii.Error, ValueError):
            raise HTTPException(400, "O arquivo em base64 não decodifica.")
    if not conteudo:
        raise HTTPException(400, "O arquivo está vazio.")
    tipo = canal.mime(nome, conteudo[:16]) or ""
    return canal.guardar(conteudo, nome, "imagem" if tipo.startswith("image/") else "outro")

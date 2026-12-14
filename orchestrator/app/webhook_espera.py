"""O webhook de "espera você" (item 3 dos aprendizados do Orca): quando a execução precisa da pessoa, um POST para o
endereço que ela configurou, com o link para a execução. Genérico (decisão do Victor, 14/12): serve ao Discord, ao
Slack, ao ntfy, ao Telegram, a um bot próprio ou a qualquer serviço que receba um webhook, para quem não está olhando o
painel nem o VVPost.

As saídas de antes eram o comentário no ticket (fala com quem pediu a mudança, e a execução pedida pelo VVPost não tem
ticket) e o webhook do vigia (VVBUILDER_AVISOS_URL, fixo no formato do Discord e do Slack, com os avisos de projeto).

A configuração fica no banco, pelo painel ou pela API, sem reiniciar nada:

    url          o endereço (http ou https); cifrado no banco, porque às vezes leva o token (o do bot do Telegram)
    metodo       POST (padrão) ou PUT
    cabecalhos   os cabeçalhos a mais ({"Authorization": "Bearer ..."}); cifrados, e a leitura só devolve os nomes
    corpo        o modelo do corpo, com {{titulo}}, {{texto}}, {{link}}, {{job}} e {{tipo}}; o valor entra escapado
                 para uma string JSON, então o modelo JSON segue válido. Vazio: o corpo padrão (abaixo)
    link         o endereço do painel que o celular alcança (padrão: VVBUILDER_PUBLIC_URL); no modo local o localhost
                 não abre fora da máquina, então aqui vai o IP dela na rede ou o endereço de um túnel
    ligado       desliga sem apagar

O corpo padrão é JSON com evento, tipo, job, titulo, texto e link, e com content e text (o Discord lê o content, o Slack
o text). O Content-Type é application/json, a não ser que os cabeçalhos digam outro.

O que dispara (uma vez por espera; voltar a esperar depois de andar dispara de novo):

    pergunta    a execução espera a resposta à pergunta do Planner (awaiting_answer; a segunda pergunta é outra espera)
    revisao     a entrega espera a revisão (awaiting_approval)
    producao    o deploy em produção espera o ok (awaiting_production)
    chamado     o alerta do job parado chamou o dono (alerta_parado._escalar: teto, cota, nota, worker fora, ...)
    ferramenta  o agente de uma conversa com "aprovar cada ferramenta" pede para usar uma (conversa_permissoes.py)

O texto leva o número e o título da execução e o que ela precisa, nunca a pergunta, o diff nem o que o agente escreveu
(o destino pode ser um tópico público). A execução com uma pessoa no terminal (assumir.py) não dispara. A espera de
antes de o webhook ser configurado só fica gravada, para não disparar um lote de avisos velhos.

    GET    /api/webhook-espera         a configuração (sem o endereço inteiro nem os valores dos cabeçalhos) e os
                                       últimos 20 disparos, com o erro de entrega
    PUT    /api/webhook-espera         grava; cabecalhos ausente mantém os de antes, url ausente mantém a de antes
    DELETE /api/webhook-espera         apaga
    POST   /api/webhook-espera/teste   dispara um aviso de teste agora (502 com o que o destino respondeu)
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from . import db

router = APIRouter()

SCHEMA = """
CREATE TABLE IF NOT EXISTS webhook_espera (
  id int PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  segredo bytea NOT NULL,
  destino text NOT NULL,
  metodo text NOT NULL DEFAULT 'POST',
  corpo text,
  link text,
  ligado boolean NOT NULL DEFAULT true,
  desde timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS webhook_espera_disparos (
  id bigserial PRIMARY KEY,
  chave text NOT NULL UNIQUE,
  job_id int,
  tipo text NOT NULL,
  titulo text NOT NULL,
  texto text NOT NULL,
  enviado boolean NOT NULL DEFAULT false,
  erro text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS webhook_espera_atual (job_id int PRIMARY KEY, base text NOT NULL);
"""

TICK_S = 20.0
TIMEOUT_S = 10
CAMPOS = ("titulo", "texto", "link", "job", "tipo")
# O status da execução → (tipo, o que ela precisa).
ESPERAS = {"awaiting_answer": ("pergunta", "o Planner tem uma pergunta antes de mexer no código"),
           "awaiting_approval": ("revisao", "a entrega espera a sua revisão (aprovar, pedir mudança ou recusar)"),
           "awaiting_production": ("producao", "o deploy em produção espera o seu ok")}


# ------------------------------------------------------------------ configuração

def config() -> dict | None:
    """A configuração ligada, com a url e os cabeçalhos abertos; None sem configuração ou desligada."""
    from . import github
    row = db.one("SELECT * FROM webhook_espera WHERE id = 1")
    if not row or not row["ligado"]:
        return None
    return {**row, **github.unseal(row["segredo"])}


def validar_url(url: str) -> str:
    p = urllib.parse.urlsplit(url.strip())
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError("A url do webhook precisa começar com http:// ou https://.")
    return url.strip()


def mascarar(url: str) -> str:
    """O endereço sem o caminho nem a query (onde mora o token de alguns serviços)."""
    p = urllib.parse.urlsplit(url)
    return f"{p.scheme}://{p.hostname}{f':{p.port}' if p.port else ''}/…"


def validar_corpo(corpo: str | None) -> str | None:
    if not corpo or not corpo.strip():
        return None
    desconhecidos = sorted(set(re.findall(r"\{\{\s*(\w+)\s*\}\}", corpo)) - set(CAMPOS))
    if desconhecidos:
        raise ValueError(f"Campo(s) desconhecido(s) no corpo: {', '.join(desconhecidos)} (use {', '.join(CAMPOS)})")
    return corpo


def link(job_id: int | None = None, base: str | None = None) -> str:
    from . import github
    raiz = (base or "").strip().rstrip("/") or github.PUBLIC_URL
    return f"{raiz}/#job-{job_id}" if job_id is not None else raiz


# ------------------------------------------------------------------ envio

def montar(cfg: dict, valores: dict) -> tuple[bytes, dict]:
    """O corpo e os cabeçalhos do disparo."""
    cabecalhos = {"User-Agent": "vvbuilder-espera", **(cfg.get("cabecalhos") or {})}
    if not any(k.lower() == "content-type" for k in cabecalhos):
        cabecalhos["Content-Type"] = "application/json"
    if cfg.get("corpo"):
        corpo = re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: json.dumps(str(valores.get(m.group(1), "")))[1:-1], cfg["corpo"])
    else:
        linha = f"{valores['titulo']}\n{valores['texto']}\n{valores['link']}"
        corpo = json.dumps({"evento": "espera_voce", **valores, "content": linha[:1900], "text": linha[:3900]})
    return corpo.encode(), cabecalhos


def enviar(cfg: dict, valores: dict) -> None:
    """Dispara; o erro (com o começo da resposta do destino) sobe para quem chamou gravar."""
    corpo, cabecalhos = montar(cfg, valores)
    req = urllib.request.Request(cfg["url"], data=corpo, headers=cabecalhos, method=cfg.get("metodo") or "POST")
    try:
        urllib.request.urlopen(req, timeout=TIMEOUT_S).read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"HTTP {e.code}: {e.read()[:200].decode(errors='replace')}") from e


def disparar(chave: str, tipo: str, job_id: int | None, titulo: str, texto: str, mandar: bool = True) -> bool:
    """Grava o disparo uma vez por chave e, se for novo (e mandar), manda. Devolve se era novo. Sem webhook não grava
    nada: configurar depois não dispara o que já passou."""
    cfg = config()
    if cfg is None:
        return False
    row = db.one("""INSERT INTO webhook_espera_disparos (chave, job_id, tipo, titulo, texto) VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (chave) DO NOTHING RETURNING id""", chave, job_id, tipo, titulo[:200], texto[:1000])
    if row is None:
        return False
    if not mandar:
        return True
    erro = None
    try:
        enviar(cfg, {"titulo": titulo, "texto": texto, "link": link(job_id, cfg.get("link")),
                     "job": "" if job_id is None else job_id, "tipo": tipo})
    except Exception as e:  # noqa: BLE001 - o disparo fica no banco e no painel; só a entrega falhou
        erro = str(e)[:300]
        db.log("webhook_espera", f"o webhook de espera não respondeu ({tipo}, execução #{job_id}): {erro}", "warn")
    db.q("UPDATE webhook_espera_disparos SET enviado = %s, erro = %s WHERE id = %s", erro is None, erro, row["id"])
    return True


# ------------------------------------------------------------------ o que espera

def base_espera(job: dict) -> str | None:
    """A espera de agora: a mesma enquanto a execução espera; a segunda pergunta do Planner é outra."""
    tipo = ESPERAS.get(job["status"])
    if not tipo:
        return None
    extra = f":{job.get('perguntas') or 1}" if job["status"] == "awaiting_answer" else ""
    return f"espera:{job['id']}:{tipo[0]}{extra}"


def texto_espera(job: dict) -> tuple[str, str]:
    precisa = ESPERAS[job["status"]][1]
    titulo = f"Execução #{job['id']} espera você"
    texto = f"{(job.get('title') or '').strip()[:160]}\n{precisa[0].upper()}{precisa[1:]}."
    return titulo, texto.strip()


def esperando() -> list[dict]:
    return db.q("""SELECT j.id, j.title, j.status, (j.result->'question'->>'asked')::int AS perguntas,
                          j.updated_at < (SELECT desde FROM webhook_espera WHERE id = 1) AS de_antes
                   FROM jobs j WHERE j.status = ANY(%s) AND NOT (j.result ? 'assumido') ORDER BY j.id""", list(ESPERAS))


def vigiar() -> None:
    """A espera em curso de cada execução fica em webhook_espera_atual; quando a execução anda, a linha sai, e a próxima
    vez que ela esperar (a revisão de novo depois de um pedido de mudança) é outro disparo."""
    if config() is None:
        return
    agora = {j["id"]: j for j in esperando()}
    db.q("DELETE FROM webhook_espera_atual WHERE NOT (job_id = ANY(%s))", list(agora))
    em_curso = {r["job_id"]: r["base"] for r in db.q("SELECT job_id, base FROM webhook_espera_atual")}
    for jid, j in agora.items():
        base = base_espera(j)
        if not base or em_curso.get(jid) == base:
            continue
        vez = db.one("SELECT count(*)::int AS n FROM webhook_espera_disparos WHERE chave LIKE %s", base + "#%")["n"] + 1
        db.q("""INSERT INTO webhook_espera_atual (job_id, base) VALUES (%s, %s)
                ON CONFLICT (job_id) DO UPDATE SET base = EXCLUDED.base""", jid, base)
        titulo, texto = texto_espera(j)
        disparar(f"{base}#{vez}", ESPERAS[j["status"]][0], jid, titulo, texto, mandar=not j["de_antes"])


def chamado(job: dict, chave: str, texto: str) -> None:
    """O alerta do job parado chamou o dono (alerta_parado._escalar): o mesmo texto vai ao webhook."""
    try:
        disparar(f"chamado:{chave}", "chamado", job["id"], f"Execução #{job['id']} precisa de você", texto)
    except Exception as e:  # noqa: BLE001 - o alerta já chamou o dono pelo canal do vigia; o webhook não o derruba
        db.log("webhook_espera", f"o chamado da execução #{job['id']} não foi ao webhook: {e}", "warn")


def init() -> None:
    db.script(SCHEMA)
    from . import replicas
    replicas.leader_loop("webhook_espera", vigiar, TICK_S)


# ------------------------------------------------------------------ API

class WebhookInput(BaseModel):
    url: str | None = Field(default=None, max_length=2000)
    metodo: str = Field(default="POST", pattern="^(POST|PUT)$")
    cabecalhos: dict[str, str] | None = None
    corpo: str | None = Field(default=None, max_length=8000)
    link: str | None = Field(default=None, max_length=500)
    ligado: bool = True


@router.get("/api/webhook-espera")
def ler_webhook_espera():
    """A configuração do webhook de espera, sem o endereço inteiro nem os valores dos cabeçalhos, e os últimos 20 disparos."""
    from . import github
    row = db.one("SELECT * FROM webhook_espera WHERE id = 1")
    disparos = db.q("""SELECT id, job_id, tipo, titulo, texto, enviado, erro, created_at FROM webhook_espera_disparos
                       ORDER BY id DESC LIMIT 20""")
    if not row:
        return {"configurado": False, "campos": list(CAMPOS), "disparos": disparos}
    segredo = github.unseal(row["segredo"])
    return {"configurado": True, "ligado": row["ligado"], "destino": row["destino"], "metodo": row["metodo"],
            "cabecalhos": sorted(segredo.get("cabecalhos") or {}), "corpo": row["corpo"], "link": link(base=row["link"]),
            "campos": list(CAMPOS), "disparos": disparos}


@router.put("/api/webhook-espera")
def gravar_webhook_espera(body: WebhookInput):
    """Grava o webhook de espera; sem url ou sem cabecalhos, mantém os de antes. Ligar conta a espera de agora em diante."""
    from . import github
    row = db.one("SELECT * FROM webhook_espera WHERE id = 1")
    antes = github.unseal(row["segredo"]) if row else {}
    try:
        url = validar_url(body.url) if body.url is not None else antes.get("url")
        if not url:
            raise ValueError("Informe a url do webhook.")
        corpo = validar_corpo(body.corpo)
        base = validar_url(body.link).rstrip("/") if body.link and body.link.strip() else None
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    cabecalhos = body.cabecalhos if body.cabecalhos is not None else antes.get("cabecalhos") or {}
    try:
        segredo = github.seal({"url": url, "cabecalhos": cabecalhos})
    except github.GitHubError as e:
        raise HTTPException(409, str(e)) from e
    # Ligar (ou trocar o destino) conta o desde de agora: a espera que já existia só fica gravada.
    db.q("""INSERT INTO webhook_espera (id, segredo, destino, metodo, corpo, link, ligado) VALUES (1, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (id) DO UPDATE SET segredo = EXCLUDED.segredo, destino = EXCLUDED.destino, metodo = EXCLUDED.metodo,
              corpo = EXCLUDED.corpo, link = EXCLUDED.link, ligado = EXCLUDED.ligado,
              desde = CASE WHEN webhook_espera.ligado AND EXCLUDED.ligado THEN webhook_espera.desde ELSE now() END""",
         segredo, mascarar(url), body.metodo, corpo, base, body.ligado)
    db.log("webhook_espera", f"webhook de espera {'ligado' if body.ligado else 'desligado'}: {mascarar(url)}")
    return ler_webhook_espera()


@router.delete("/api/webhook-espera")
def apagar_webhook_espera():
    """Apaga o webhook de espera; o histórico de disparos fica."""
    db.q("DELETE FROM webhook_espera WHERE id = 1")
    db.q("DELETE FROM webhook_espera_atual")
    return {"ok": True}


@router.post("/api/webhook-espera/teste")
def testar_webhook_espera():
    """Dispara um aviso de teste agora: 409 sem webhook ligado, 502 com o que o destino respondeu."""
    cfg = config()
    if cfg is None:
        raise HTTPException(409, "Configure e ligue o webhook antes (PUT /api/webhook-espera).")
    try:
        enviar(cfg, {"titulo": "VVBuilder", "texto": "Aviso de teste: quando uma execução esperar você, ele chega assim.",
                     "link": link(base=cfg.get("link")), "job": "", "tipo": "teste"})
    except Exception as e:  # noqa: BLE001 - a resposta diz o que o destino respondeu
        raise HTTPException(502, f"O destino não aceitou o aviso: {str(e)[:300]}") from e
    return {"ok": True}

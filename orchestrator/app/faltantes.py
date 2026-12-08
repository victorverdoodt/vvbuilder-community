"""O que a entrega precisa ver, o que o projeto tem e o que falta: a decisão da esteira antes de abrir um item.

O caso é a entrega que não é código: um vídeo de um produto precisa gravar o produto (o repositório dele, uma página, ou
um protótipo quando só há a ideia), de uma voz, de clipes de terceiros com licença. Nas sessões à mão, quem olhava o que
tinha, pedia o que faltava e mandava prototipar era a pessoa; aqui é o orquestrador, com o pacote tipado do protocolo e a
regra da receita, e o repositório só fornece as opções. Nada aqui sabe o que é vídeo: um relatório, um site ou um manual
usam os mesmos campos.

    recursos_necessarios   no item do backlog: o que a entrega precisa ter à mão (protocolo.RECURSOS), como texto
                           ("repositorio") ou objeto ({"tipo": "produto", "para": "gravar as telas do app"})
    produz                 no item do backlog: os caminhos de apoio que o item deixa no git (protótipo, pesquisa, roteiro,
                           documentação), que o worker exige no diff (revisao.py) e o painel lista como entregáveis
    recursos               no projeto: o que o gerente registrou (POST /api/projetos/{id}/recursos) e o que a esteira
                           decidiu (o protótipo); cada um {"tipo", "ref", ...}
    pedidos                no projeto: o Espera você de cada item que não pode começar, com o pacote tipado
    sem_produto            a regra da receita (esteira.yaml, desenvolver.sem_produto; painel "sem_produto"): o que fazer
                           quando o item precisa de um produto para gravar e o projeto não tem nenhum: pedir (padrão),
                           prototipar (abre o item com a ordem de produzir prototipo/ primeiro) ou parar
"""

from __future__ import annotations

import time
from typing import Any

from . import protocolo

RECURSOS = protocolo.RECURSOS
SEM_PRODUTO = ("pedir", "prototipar", "parar")
# Quais recursos registrados cobrem cada necessidade: um produto para gravar é um repositório, uma página ou um protótipo.
COBRE = {"produto": ("produto", "repositorio", "pagina", "prototipo"), "repositorio": ("repositorio",), "pagina": ("pagina",),
         "arquivo": ("arquivo",), "credencial_demo": ("credencial_demo",), "voz": ("voz",), "midia_terceiro": ("midia_terceiro",),
         "ambiente": ("ambiente", "repositorio")}
# O que cada recurso liga na esteira do item (mecanismos do worker), sem regra fixa: a página pede a leitura da web, a voz
# pede o MCP audio.
MECANISMOS = {"pagina": {"web": True}, "voz": {"audio": True}}
STATUS = "aguardando_recurso"
MAX_RECURSOS = 12
MAX_PRODUZ = 20


class Invalido(ValueError):
    pass


# ------------------------------------------------------------------ o backlog

def ler_recursos(item: dict, item_id: str) -> list[dict] | None:
    v = item.get("recursos_necessarios")
    if v is None or v == []:
        return None
    if not isinstance(v, list) or len(v) > MAX_RECURSOS:
        raise Invalido(f"o item {item_id}: recursos_necessarios é uma lista de até {MAX_RECURSOS} ({', '.join(RECURSOS)})")
    out = []
    for r in v:
        r = {"tipo": r} if isinstance(r, str) else r
        if not isinstance(r, dict) or r.get("tipo") not in RECURSOS:
            raise Invalido(f"o item {item_id}: recursos_necessarios aceita {', '.join(RECURSOS)}, como texto ou {{\"tipo\", \"para\"}}")
        para = r.get("para")
        if para is not None and (not isinstance(para, str) or len(para) > 200):
            raise Invalido(f"o item {item_id}: recursos_necessarios[].para é um texto curto")
        out.append({"tipo": r["tipo"], **({"para": para.strip()} if isinstance(para, str) and para.strip() else {})})
    return out


def ler_produz(item: dict, item_id: str) -> list[str] | None:
    v = item.get("produz")
    if v is None or v == []:
        return None
    if not isinstance(v, list) or len(v) > MAX_PRODUZ or not all(isinstance(x, str) and x.strip() and len(x) <= 200 and ".." not in x for x in v):
        raise Invalido(f"o item {item_id}: produz é uma lista de caminhos do repositório (ex. [\"prototipo/*\", \"roteiro.md\"])")
    return [x.strip().lstrip("/") for x in v]


# ------------------------------------------------------------------ o que falta

def faltantes(item: dict, recursos: list[dict] | None) -> list[dict]:
    """Os recursos_necessarios do item que nenhum recurso registrado no projeto cobre."""
    tem = {str(r.get("tipo")) for r in recursos or [] if isinstance(r, dict)}
    return [n for n in item.get("recursos_necessarios") or [] if not (set(COBRE.get(n["tipo"], (n["tipo"],))) & tem)]


_TEXTO = {"produto": "um produto para gravar: o repositório (com um usuário de demonstração), a página pública, ou nada, e aí a esteira prototipa",
          "repositorio": "o repositório do produto, ligado ao projeto só leitura (ele aparece em /entrada/repos/)",
          "pagina": "o endereço público da página (a leitura da web liga para o item)",
          "arquivo": "o arquivo na entrada do worker (/entrada), copiado por quem opera a máquina",
          "credencial_demo": "a credencial de demonstração, como segredo do worker, só pelo nome",
          "voz": "a voz: a chave da ElevenLabs no worker (liga o MCP audio) ou a narração pronta em /entrada",
          "midia_terceiro": "a mídia de terceiro em /entrada, com a licença e o crédito anotados",
          "ambiente": "o ambiente para rodar o produto (banco, API, dados de demonstração) ou o repositório que o sobe"}


def pedido(item: dict, falta: dict) -> dict:
    """O Espera você tipado do item: a pergunta no teto, as opções fechadas e o pedido que o painel sabe atender."""
    tipo = falta["tipo"]
    para = falta.get("para") or item.get("titulo") or ""
    texto = f"O item {item['id']} ({item.get('titulo') or ''}) precisa de {_TEXTO.get(tipo, tipo)}. Para: {para}."
    opcoes = ["registrar o recurso (POST /api/projetos/{id}/recursos)"]
    if tipo == "produto":
        opcoes += ["prototipar: a esteira produz prototipo/ e grava dele", "parar o projeto"]
    else:
        opcoes += ["seguir sem ele (o item decide como)", "parar o projeto"]
    pacote = protocolo.espera_voce(texto, opcoes, {"tipo": tipo, "para": str(item["id"]), "detalhe": para[:200] or None})
    return {"item": str(item["id"]), "tipo": tipo, "texto": texto, "pacote": pacote, "criado_em": time.time()}


def decidir(item: dict, p: dict, regras: dict | None = None) -> tuple[str, Any]:
    """O que a esteira faz com o item pronto: ("seguir", None), ("pedir", pedido), ("prototipar", falta) ou ("parar", motivo)."""
    faltas = faltantes(item, p.get("recursos"))
    if not faltas:
        return "seguir", None
    falta = faltas[0]
    if falta["tipo"] == "produto":
        if regras is None:
            from . import esteira
            regras = esteira.regras(p.get("repo"))
        escolha = str(regras.get("sem_produto") or "pedir")
        if escolha == "prototipar":
            return "prototipar", falta
        if escolha == "parar":
            return "parar", f"o item {item['id']} precisa de um produto para gravar e o projeto não tem repositório, página nem protótipo (regra sem_produto: parar)"
    return "pedir", pedido(item, falta)


# ------------------------------------------------------------------ o que a esteira e o gerente registram

def pedir(p: dict, item: dict, ped: dict) -> None:
    """O item espera o recurso: sai da fila (status aguardando_recurso) e o pedido fica no projeto, uma vez por item."""
    item["status"] = STATUS
    p["pedidos"] = [x for x in p.get("pedidos") or [] if x.get("item") != ped["item"]] + [ped]


def prototipar(p: dict, item: dict, falta: dict) -> None:
    """A receita mandou prototipar: o projeto ganha o recurso "prototipo" (os itens seguintes já o têm) e o item leva a ordem."""
    item["prototipar"] = True
    if not any(r.get("tipo") == "prototipo" for r in p.get("recursos") or []):
        p["recursos"] = [*(p.get("recursos") or []), {"tipo": "prototipo", "ref": "prototipo/", "origem": "receita", "para": falta.get("para"),
                                                      "em": time.time()}]


def registrar(p: dict, recurso: dict) -> list[str]:
    """O gerente registrou um recurso: entra no projeto, e cada item que esperava algo que ele cobre volta para a fila.
    Devolve os ids que voltaram."""
    p["recursos"] = [*(p.get("recursos") or []), {**recurso, "em": time.time()}]
    voltaram = []
    for i in p.get("itens") or []:
        if i.get("status") == STATUS and not faltantes(i, p["recursos"]):
            i["status"] = "pendente"
            voltaram.append(i["id"])
    p["pedidos"] = [x for x in p.get("pedidos") or [] if x.get("item") not in voltaram]
    return voltaram


def responder(p: dict, item_id: str, decisao: str) -> str:
    """O gerente respondeu ao pedido sem registrar recurso: prototipar (só para produto), seguir sem ele, ou parar.
    Devolve o que aconteceu; ValueError quando não há pedido ou a decisão não cabe."""
    ped = next((x for x in p.get("pedidos") or [] if x.get("item") == str(item_id)), None)
    it = next((i for i in p.get("itens") or [] if str(i["id"]) == str(item_id)), None)
    if not ped or not it:
        raise ValueError(f"o item {item_id} não está esperando recurso")
    if decisao == "prototipar":
        if ped["tipo"] != "produto":
            raise ValueError("prototipar só responde a um pedido de produto")
        prototipar(p, it, {"tipo": "produto", "para": ped.get("texto")})
    elif decisao == "seguir":
        it["sem_recurso"] = [*(it.get("sem_recurso") or []), ped["tipo"]]
        p["recursos"] = [*(p.get("recursos") or []), {"tipo": ped["tipo"], "ref": None, "origem": "gerente: seguir sem", "para": ped["item"], "em": time.time()}]
    elif decisao == "parar":
        return "parar"
    else:
        raise ValueError("decisao: prototipar, seguir ou parar")
    it["status"] = "pendente"
    p["pedidos"] = [x for x in p["pedidos"] if x.get("item") != str(item_id)]
    return decisao


def mecanismos(recursos: list[dict] | None) -> dict[str, bool]:
    """O que os recursos do projeto ligam nos jobs dos itens (a página liga a web, a voz liga o audio)."""
    out: dict[str, bool] = {}
    for r in recursos or []:
        out.update(MECANISMOS.get(str(r.get("tipo")), {}))
    return out


def nota(p: dict, item: dict) -> str:
    """O que vai no prompt do item: os recursos liberados, a ordem de prototipar e o que o item tem de deixar no git."""
    partes = []
    rec = [r for r in p.get("recursos") or [] if r.get("ref") or r.get("tipo") == "prototipo"]
    if rec:
        linhas = "\n".join(f"- {r['tipo']}: {r.get('ref') or ''}" + (f" ({r['descricao']})" if r.get("descricao") else "") for r in rec)
        partes.append("Recursos que o gerente liberou para o projeto (o repositório ligado aparece em /entrada/repos/<dono__nome>, só "
                      f"leitura; o arquivo, em /entrada; a credencial, só pelo nome, como segredo do worker):\n{linhas}")
    if item.get("prototipar"):
        partes.append("Não há produto para gravar: a esteira decidiu prototipar. Antes do resto do item, produza em prototipo/ uma "
                      "aplicação estática mínima com as telas que a entrega precisa mostrar, com os tokens da marca e dados de "
                      "demonstração, e documente-a no VVPost do projeto (visão, telas, marca, decisões). O protótipo fica no git: "
                      "o cliente pode usá-lo depois na implementação real.")
    if item.get("produz"):
        partes.append("Este item deixa no repositório, além do que a issue pede: " + ", ".join(item["produz"]) + ". O worker confere que "
                      "esses caminhos existem no PR; eles são entregáveis do projeto, não rascunho.")
    if item.get("sem_recurso"):
        partes.append("O gerente decidiu seguir sem: " + ", ".join(item["sem_recurso"]) + ". Decida como o item cumpre o critério sem isso e registre a decisão.")
    return ("\n\n" + "\n\n".join(partes)) if partes else ""

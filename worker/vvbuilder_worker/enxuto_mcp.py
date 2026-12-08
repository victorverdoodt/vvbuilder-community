"""O tools/list enxuto na ponte: o catálogo grande de um MCP não vai inteiro em cada turno do agente.

As CLIs de agente põem o tools/list de cada MCP no contexto de todo turno. Um servidor com catálogo grande (o REA devolve
305 KB, uns 75 mil tokens, mesmo com o esquema compacto dele) custa isso por turno, chamado ou não: no DW3, depois que o
REA passou a subir, o Planner foi de 0,2 M para 2,4 M de tokens de entrada por execução, com zero chamadas ao REA.

A ponte (ponte_mcp.py) passa cada linha do protocolo por aqui. Quando a resposta a um tools/list passa de LIMITE_BYTES:

    a descrição de cada ferramenta fica na primeira frase (até FRASE_MAX caracteres)
    o esquema de entrada fica nos nomes, nos tipos, nos enums e no required (sem descrições, exemplos e aninhados)
    o esquema de saída sai
    entra a ferramenta DESCREVER, que a ponte responde sozinha com a descrição e o esquema completos de uma ferramenta

O servidor continua validando a entrada completa, e a chamada segue igual. O servidor que já tem uma ferramenta
DESCREVER fica com a dele (a ponte não a acrescenta nem intercepta). É o mesmo desenho do --enxuto do MCP do
VVPost (vvpost-community #147), feito do lado de fora, para qualquer servidor: nenhuma regra é de um MCP. O do VVPost
fica de fora (SEM_ENXUTO), porque o --enxuto dele é um braço do benchmark. Liga e desliga pelo mecanismo
"enxuto_ponte" (ligado por padrão): o worker marca o servidor com enxuto=False quando ele vem desligado.
"""

from __future__ import annotations

import json
import re
from typing import Any

LIMITE_BYTES = 16_000  # o tools/list abaixo disso (uns 4 mil tokens) passa como veio
FRASE_MAX = 160
DESCREVER = "descrever_ferramenta"
SEM_ENXUTO = frozenset({"vvpost"})
# O fim da frase: a pontuação seguida de espaço e maiúscula, ou do fim ("v1.2", "e.g." e "Postgres 16.1" não cortam).
_FRASE = re.compile(r"(.+?[.!?])(?=\s+[A-ZÀ-Ý]|\s*$)", re.S)


def frase(texto: Any) -> str:
    t = " ".join(str(texto or "").split())
    m = _FRASE.match(t)
    t = m.group(1) if m else t
    return t if len(t) <= FRASE_MAX else t[: FRASE_MAX - 1].rstrip() + "…"


def _tipo(esquema: Any) -> dict:
    """Só o que o modelo precisa para montar a chamada: o tipo, o enum e o tipo dos itens."""
    if not isinstance(esquema, dict):
        return {}
    out = {k: esquema[k] for k in ("type", "enum") if k in esquema}
    if isinstance(esquema.get("items"), dict):
        out["items"] = {k: esquema["items"][k] for k in ("type", "enum") if k in esquema["items"]}
    if not out and isinstance(esquema.get("anyOf") or esquema.get("oneOf"), list):
        tipos = [o.get("type") for o in (esquema.get("anyOf") or esquema.get("oneOf")) if isinstance(o, dict) and o.get("type")]
        if tipos:
            out["type"] = tipos
    return out


def esquema_curto(esquema: Any) -> dict:
    if not isinstance(esquema, dict):
        return {"type": "object"}
    props = esquema.get("properties") if isinstance(esquema.get("properties"), dict) else {}
    out: dict[str, Any] = {"type": "object", "properties": {n: _tipo(p) for n, p in props.items()}}
    if isinstance(esquema.get("required"), list):
        out["required"] = esquema["required"]
    return out


def ferramenta_curta(f: dict) -> dict:
    return {"name": f.get("name"), "description": frase(f.get("description")), "inputSchema": esquema_curto(f.get("inputSchema"))}


FERRAMENTA_DESCREVER = {
    "name": DESCREVER,
    "description": ("A descrição e o esquema completos de uma ferramenta deste servidor; a lista traz só a primeira frase "
                    "e os tipos. Use antes de chamar uma ferramenta pela primeira vez."),
    "inputSchema": {"type": "object", "properties": {"nome": {"type": "string"}}, "required": ["nome"]},
}


class Enxuto:
    """O estado de uma conexão: os ids de tools/list pendentes e o catálogo completo, para DESCREVER."""

    def __init__(self) -> None:
        self.pendentes: set[str] = set()
        self.completo: dict[str, dict] = {}
        self.antes = 0
        self.depois = 0
        self.descricoes = 0

    def de_agente(self, linha: bytes) -> tuple[bytes | None, bytes | None]:
        """(a linha para o servidor, ou None; a resposta da ponte ao agente, ou None)."""
        if b'"tools/list"' not in linha and DESCREVER.encode() not in linha:
            return linha, None
        try:
            msg = json.loads(linha)
        except ValueError:
            return linha, None
        if not isinstance(msg, dict):
            return linha, None
        if msg.get("method") == "tools/list" and "id" in msg:
            self.pendentes.add(json.dumps(msg["id"]))
            return linha, None
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        # O servidor que já tem uma ferramenta com esse nome recebe a chamada dele: a ponte só responde a que ela pôs.
        if msg.get("method") == "tools/call" and params.get("name") == DESCREVER and "id" in msg and DESCREVER not in self.completo:
            self.descricoes += 1
            nome = str((params.get("arguments") or {}).get("nome") or "")
            f = self.completo.get(nome)
            texto = (json.dumps(f, ensure_ascii=False, indent=1) if f else
                     f"Não há ferramenta {nome!r} neste servidor. As que há: {', '.join(sorted(self.completo))}.")
            resp = {"jsonrpc": "2.0", "id": msg["id"], "result": {"content": [{"type": "text", "text": texto}], "isError": not f}}
            return None, (json.dumps(resp, ensure_ascii=False) + "\n").encode()
        return linha, None

    def de_servidor(self, linha: bytes) -> bytes:
        if not self.pendentes or b'"tools"' not in linha:
            return linha
        try:
            msg = json.loads(linha)
        except ValueError:
            return linha
        if not isinstance(msg, dict) or json.dumps(msg.get("id")) not in self.pendentes:
            return linha
        self.pendentes.discard(json.dumps(msg.get("id")))
        result = msg.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
            return linha
        ferramentas = [f for f in result["tools"] if isinstance(f, dict) and isinstance(f.get("name"), str)]
        self.completo.update({f["name"]: f for f in ferramentas})
        if len(linha) < LIMITE_BYTES:
            return linha
        curtas = [ferramenta_curta(f) for f in ferramentas]
        if DESCREVER not in self.completo:
            curtas.append(FERRAMENTA_DESCREVER)
        nova = (json.dumps({**msg, "result": {**result, "tools": curtas}}, ensure_ascii=False) + "\n").encode()
        self.antes += len(linha)
        self.depois += len(nova)
        return nova

    def medida(self) -> dict | None:
        if not self.antes:
            return None
        return {"antes": self.antes, "depois": self.depois, "descricoes": self.descricoes}


FERRAMENTAS = "ferramentas"
CHAMAR = "chamar"
LISTA_MAX = 60  # nomes por resposta de ferramentas(); o filtro acha o resto


class SobDemanda(Enxuto):
    """O MCP que o núcleo achou ocioso no repositório (nucleo_mcp.py, mcp_sob_demanda): o catálogo dele não entra no
    contexto. O agente vê três ferramentas da ponte, uns 300 tokens: FERRAMENTAS(filtro) lista os nomes com a primeira
    frase, DESCREVER traz o esquema completo e CHAMAR(nome, argumentos) vira o tools/call do servidor, com o mesmo id.
    Assim o item raro que precisa dele (a engenharia reversa no meio de um repositório que quase nunca a pede) ainda o
    tem, sem os ~76 mil tokens por turno do REA nos outros."""

    LISTA = [
        {"name": FERRAMENTAS,
         "description": ("Lista as ferramentas deste servidor, que ficam fora da lista para não custar em cada turno: o "
                         "nome e a primeira frase de cada uma. filtro (opcional) restringe pelo nome ou pela descrição."),
         "inputSchema": {"type": "object", "properties": {"filtro": {"type": "string"}}}},
        FERRAMENTA_DESCREVER,
        {"name": CHAMAR,
         "description": "Chama uma ferramenta deste servidor pelo nome, com os argumentos do esquema dela.",
         "inputSchema": {"type": "object", "properties": {"nome": {"type": "string"}, "argumentos": {"type": "object"}},
                         "required": ["nome"]}},
    ]

    def __init__(self) -> None:
        super().__init__()
        self.listas = 0
        self.reais = 0

    def _resposta(self, id_: Any, texto: str, erro: bool = False) -> bytes:
        resp = {"jsonrpc": "2.0", "id": id_, "result": {"content": [{"type": "text", "text": texto}], "isError": erro}}
        return (json.dumps(resp, ensure_ascii=False) + "\n").encode()

    def de_agente(self, linha: bytes) -> tuple[bytes | None, bytes | None]:
        if b'"tools/' not in linha:
            return linha, None
        try:
            msg = json.loads(linha)
        except ValueError:
            return linha, None
        if not isinstance(msg, dict) or "id" not in msg:
            return linha, None
        if msg.get("method") == "tools/list":
            self.pendentes.add(json.dumps(msg["id"]))
            return linha, None
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if msg.get("method") != "tools/call":
            return linha, None
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        nome = params.get("name")
        if nome == FERRAMENTAS:
            self.listas += 1
            filtro = str(args.get("filtro") or "").lower()
            achadas = [f for n, f in sorted(self.completo.items())
                       if not filtro or filtro in n.lower() or filtro in str(f.get("description") or "").lower()]
            linhas = [f"{f['name']}: {frase(f.get('description'))}" for f in achadas[:LISTA_MAX]]
            if len(achadas) > LISTA_MAX:
                linhas.append(f"... e mais {len(achadas) - LISTA_MAX}: use o filtro.")
            return None, self._resposta(msg["id"], "\n".join(linhas) or f"Nenhuma ferramenta com {filtro!r}.")
        if nome == DESCREVER:
            self.descricoes += 1
            f = self.completo.get(str(args.get("nome") or ""))
            return None, self._resposta(msg["id"], json.dumps(f, ensure_ascii=False, indent=1) if f else
                                        f"Não há ferramenta {args.get('nome')!r}: veja {FERRAMENTAS}().", not f)
        if nome == CHAMAR:
            alvo = str(args.get("nome") or "")
            if alvo not in self.completo:
                return None, self._resposta(msg["id"], f"Não há ferramenta {alvo!r}: veja {FERRAMENTAS}().", True)
            self.reais += 1
            real = {**msg, "params": {**params, "name": alvo, "arguments": args.get("argumentos") or {}}}
            return (json.dumps(real, ensure_ascii=False) + "\n").encode(), None
        return linha, None

    def de_servidor(self, linha: bytes) -> bytes:
        if not self.pendentes or b'"tools"' not in linha:
            return linha
        try:
            msg = json.loads(linha)
        except ValueError:
            return linha
        if not isinstance(msg, dict) or json.dumps(msg.get("id")) not in self.pendentes:
            return linha
        self.pendentes.discard(json.dumps(msg.get("id")))
        result = msg.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
            return linha
        self.completo.update({f["name"]: f for f in result["tools"] if isinstance(f, dict) and isinstance(f.get("name"), str)})
        nova = (json.dumps({**msg, "result": {**result, "tools": self.LISTA}}, ensure_ascii=False) + "\n").encode()
        self.antes += len(linha)
        self.depois += len(nova)
        return nova

    def medida(self) -> dict | None:
        if not self.antes:
            return None
        return {"antes": self.antes, "depois": self.depois, "descricoes": self.descricoes, "sob_demanda": True,
                "listas": self.listas, "chamadas": self.reais}


class Linhas:
    """Junta os pedaços do socket em linhas; o que sobra sem \\n fica para o próximo pedaço (ou para o fim)."""

    def __init__(self) -> None:
        self.buf = b""

    def pedaco(self, dados: bytes) -> list[bytes]:
        self.buf += dados
        *linhas, self.buf = self.buf.split(b"\n")
        return [l + b"\n" for l in linhas]

    def fim(self) -> bytes:
        resto, self.buf = self.buf, b""
        return resto

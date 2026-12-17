"""As ferramentas que cada passo carrega.

A definição de cada ferramenta vai em todo turno do agente, usada ou não. No benchmark de agentes do VVPost (26/10), o
Claude Code carregou 56 ferramentas e 60 execuções usaram 12; no TokenEconomizer (Microsoft Research), tirar as que não
são usadas foi o que mais economizou sozinho (13% a 18% do custo). Aqui o corte é pelo papel do passo, com uma lista
fixa: o que cada papel usa de fato. O que ficou de fora e era usado aparece no uso por ferramenta de cada execução
(observe.py grava as carregadas e as chamadas), que o orquestrador soma por repositório (GET /api/repos/<repo>/ferramentas).

    leitura   Planner e analista: lê, procura e roda comandos; o MCP do VVPost no perfil leitura
    escrita   Coder e Fixer: também edita; o MCP no perfil contrato
    diff      Revisor leve (item pequeno): só lê os arquivos do diff, sem shell

Com o mecanismo "ferramentas_evidencia", o orquestrador manda no passo a lista do registro (mecanismos.evidencia: as
ferramentas que as execuções do mesmo passo no repositório chamaram em ao menos 5% delas) e a lista do papel fica só com
essas e o NUCLEO do papel. Sem a lista (pouco registro, ou o mecanismo desligado), a do papel inteira.

As regras do esteira.yaml (desenvolver.ferramentas; o orquestrador manda a do passo em task["ferramentas"], {permitir,
bloquear}) passam por cima da tabela no MCP do VVPost (mcp_tools_regra): o --tools vira os itens de permitir (ou o perfil
do papel com os extras, quando permitir não vem) e cada item de bloquear com "-" na frente. Os itens relay: são da fila do
relay (o orquestrador confere), não do VVPost. Só com o mcp.js que conhece curingas e negação (steps.mcp_server).
"""

from __future__ import annotations

import threading

PAPEL = {"plan": "leitura", "analyze": "leitura", "critique": "leitura", "critique-leve": "diff", "code": "escrita", "fix": "escrita"}

# Claude Code (--tools): as embutidas que o passo pode usar. Fora ficam Cron, Worktree, PushNotification, Workflow,
# SendMessage, Monitor, Skill, NotebookEdit e as de tarefa e de agendamento, que um job sem pessoa nunca usa, e
# WebFetch e WebSearch, que o sandbox sem internet não deixa funcionar. ToolSearch fica quando há MCP: é por ela que o
# Claude Code carrega as ferramentas do MCP, que ele adia; sem ela, as definições delas iriam inteiras em todo turno.
CLAUDE = {
    "leitura": ("Bash", "Read", "Glob", "Grep"),
    "escrita": ("Bash", "Read", "Glob", "Grep", "Edit", "Write"),
    "diff": ("Read", "Grep"),
}

# O que o papel carrega mesmo quando o registro não mostra uso: sem elas o passo não consegue fazer o trabalho dele.
NUCLEO = {"leitura": ("Bash", "Read", "Grep"), "escrita": ("Bash", "Read", "Edit"), "diff": ("Read",)}

_local = threading.local()

# O perfil do --tools do MCP do VVPost (vvpost-community, docs/mcp.md).
MCP_PERFIL = {"leitura": "leitura", "escrita": "contrato", "diff": "leitura"}

# O que o papel carrega além do perfil. O perfil contrato não tem o contrato em lote, o CLI nem o documento do projeto, e
# o passo spec e o Coder precisam deles: o contêiner do agente não tem o `vvpost` do terminal (só o MCP o alcança, pelo
# vvpost_cli), o projeto em JSON só passa para .obk pelo backend_contract, e o vvpost.docs.json só sai do
# save_docs_project (teste do projeto do zero, 09/12: o spec não conseguiu nenhum dos três). Só entram os nomes que o
# mcp.js da imagem conhece: um nome desconhecido no --tools derruba o MCP.
MCP_EXTRAS = {"escrita": ("backend_contract", "vvpost_cli", "save_docs_project", "create_project")}

# OpenCode (config "tools"): as que saem. webfetch não funciona no sandbox; o papel de leitura não edita.
OPENCODE_FORA = {
    "leitura": ("webfetch", "edit", "write", "patch", "todowrite", "todoread"),
    "escrita": ("webfetch", "todowrite", "todoread"),
    "diff": ("webfetch", "edit", "write", "patch", "todowrite", "todoread", "bash", "glob", "list"),
}


def papel(step: str | None) -> str | None:
    return PAPEL.get(step or "")


def definir_evidencia(lista: list[str] | None) -> None:
    """A lista do registro para as execuções desta thread (steps.tools_step chama antes do agente); None limpa."""
    _local.evidencia = [str(x) for x in lista] if isinstance(lista, list) else None


def do_papel(p: str) -> tuple[str, ...]:
    """As embutidas do papel, com a evidência do registro quando há: as do papel que foram usadas, e o núcleo."""
    evid = getattr(_local, "evidencia", None)
    if evid is None:
        return CLAUDE[p]
    return tuple(t for t in CLAUDE[p] if t in NUCLEO[p] or t in evid)


def claude_tools(step: str | None, mcp: bool) -> str | None:
    """O valor do --tools do Claude Code para o passo, ou None (todas, como a CLI carrega)."""
    p = papel(step)
    if p is None:
        return None
    return ",".join((*do_papel(p), *(("ToolSearch",) if mcp else ())))


def opencode_tools(step: str | None) -> dict[str, bool]:
    p = papel(step)
    return {name: False for name in OPENCODE_FORA[p]} if p else {}


def mcp_perfil(step: str | None) -> str | None:
    p = papel(step)
    return MCP_PERFIL[p] if p else None


def mcp_tools(step: str | None, conhece) -> str | None:
    """O valor do --tools do MCP do VVPost: o perfil do papel e as ferramentas a mais dele que o mcp.js conhece."""
    p = papel(step)
    if p is None:
        return None
    return ",".join([MCP_PERFIL[p], *(n for n in MCP_EXTRAS.get(p, ()) if conhece(n))])


def _de_ferramenta(lista) -> list[str]:
    return [str(x) for x in lista or [] if not str(x).startswith("relay:")]


def _exato(item: str) -> bool:
    """Um nome de ferramenta sem curinga (nem perfil, nem plugin:): o mcp.js recusa o que não conhece e não sobe."""
    return "*" not in item and not item.startswith("plugin:") and item not in ("leitura", "contrato", "docs", "plugins", "tudo")


def mcp_tools_regra(step: str | None, conhece, regra: dict, do_papel_ligado: bool = True) -> str:
    """O --tools do MCP do VVPost com a regra do passo: permitir (ou, sem ele, o perfil do papel com os extras; sem papel ou
    com o mecanismo desligado, tudo) e cada bloquear com "-" na frente, que vence. O nome exato que o mcp.js não conhece
    sai (ele derrubaria o MCP); um permitir que fica vazio assim não vira a tabela: vira nada ("-*")."""
    p = papel(step)
    permitir = _de_ferramenta(regra.get("permitir"))
    if permitir:
        base = [x for x in permitir if not _exato(x) or conhece(x)] or ["-*"]
    elif p and do_papel_ligado:
        base = [MCP_PERFIL[p], *(n for n in MCP_EXTRAS.get(p, ()) if conhece(n))]
    else:
        base = ["*"]
    return ",".join(dict.fromkeys([*base, *("-" + x for x in _de_ferramenta(regra.get("bloquear")))]))

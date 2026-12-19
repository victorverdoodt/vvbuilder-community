"""As regras de ferramentas de cada etapa (esteira.yaml, desenvolver.ferramentas) e o papel de cada etapa no relay.

O Victor decidiu (Relay v2) que o papel de uma etapa é imposto no servidor, não só escondido do agente nem desfeito
depois: o Planner que roda pelo relay não escreve no repositório porque o orquestrador recusa a ação, não porque o
prompt pediu. Daí as duas metades deste módulo, ambas funções puras (sem banco), que o resto chama:

- As regras de ferramentas por etapa, no esteira.yaml:

      ferramentas:
        todos:    {bloquear: [install_plugins, app_settings]}
        plan:     {permitir: [leitura, "vvbuilder_pipeline_*"]}
        code:     {permitir: ["*"], bloquear: ["plugin:vvpost-prototipos/*"]}

  `validar` confere o formato; `regra_efetiva` dá a regra de um passo, {permitir: [..] | None, bloquear: [..]}, que o
  orquestrador manda ao worker no extra do passo como `ferramentas` (o worker monta o --tools do MCP do VVPost com ela,
  worker/vvbuilder_worker/ferramentas.py) e que a fila do relay confere em cada mcp_chamar (relay_fila.py).

- O papel da etapa no relay (`papel`, `instrucoes`, `acoes`, `formato_entrega`): o que POST /api/relay/pegar devolve ao
  chat e o que POST /api/relay/acoes deixa passar.

Os padrões: `*`; um nome de ferramenta com `*` em qualquer posição (`vvbuilder_*`, `*_docs*`); um perfil do VVPost
(`leitura`, `contrato`, `docs`, com as ferramentas de PERFIS); `plugin:<id>/*` ou `plugin:<id>/<comando>`; e
`relay:<tipo>` (ou `relay:*`), que só valem para as ações do relay. Os itens relay: de `permitir` mandam nos tipos de
ação do relay, e os outros, nas ferramentas: uma lista de `permitir` só com itens relay: não restringe as ferramentas
(vale a tabela de hoje), e uma só com ferramentas não muda os tipos (vale o padrão do papel). `bloquear` vence sempre.

O VVPost dá às ferramentas de um plugin o nome <namespace>_<comando> (vvpost-community, plugin-command-tools.ts e
commandToolName), e o namespace é do manifesto do plugin, que o orquestrador não lê. Do lado do relay, `plugin:<id>/...`
casa com o nome pelo namespace que o id dá: sem o prefixo "vvpost-" e com - trocado por _ (vvpost-vvbuilder dá
vvbuilder_*, o único plugin oficial com comandos hoje). O MCP do VVPost, que conhece os manifestos, resolve os padrões
plugin: pelo id de verdade no --tools.

As ferramentas de kit (os plugins de ferramenta, como o vvpost-ferramenta-blender, que põem uma camada na imagem do
worker) chegam ao passo pelo MCP kit (worker/vvbuilder_worker/kit_mcp.py: executar e ferramentas). O nome que conta para
elas é o do executável e o plugin que o traz, que o worker manda na publicação (relay_portao.kits_do_relay): `plugin:<id>/*`
libera ou bloqueia todas as do plugin, `plugin:<id>/<executável>` uma só (vv-blender), e `*` vale para todas. Um nome de
ferramenta ou um perfil não casa com kit. O MCP kit aplica a mesma regra no worker (kits.permitido).

Ferramenta de plugin só entra liberada (o Victor, 18/12: "pra qualquer plugin, poder ser operado via relay desde que esteja
liberado na esteira"): sem regra, ou com uma regra que não traz `*` nem `plugin:<id>` em permitir, nenhuma ferramenta de
kit aparece nem roda. As ferramentas do próprio VVPost seguem a tabela de hoje (o perfil do papel), e as de comando dos
plugins do VVPost já ficam fora do perfil (o --tools só as traz pelo nome ou por plugin:).
"""

from __future__ import annotations

import re
from fnmatch import fnmatchcase

CHAVES = ("todos", "plan", "spec", "code", "fix", "critique", "analyze", "conversa")
# Os limites de cada lista de padrões (o contrato com o VVPost e o plugin).
ITENS_MAX = 100
ITEM_MAX = 120
# O texto do papel que o chat recebe: curto, para caber no começo da conversa.
INSTRUCOES_MAX = 1200

TIPOS = ("listar", "ler", "buscar", "escrever", "trocar", "rodar", "mcp_listar", "mcp_esquema", "mcp_chamar")
# O que muda o repositório: os papéis que só leem não têm.
ESCRITA = ("escrever", "trocar")
SO_LEITURA = ("plan", "analyze", "critique")
# Os papéis cujo resultado é um JSON (o worker lê o objeto do passo), que vai em `resultado` no entregar.
COM_RESULTADO = ("critique", "analyze")

# As ferramentas de cada perfil do --tools do MCP do VVPost (vvpost-community, src/shared/mcp-tools.ts,
# MCP_TOOL_PROFILES). Para o casamento do lado do relay: no worker, o próprio MCP expande o perfil.
PERFIS = {
    "leitura": ("list_projects", "get_api_catalog", "get_source", "search_docs", "find_references", "get_schema",
                "generate_docs", "get_docs_project", "lint_project", "get_brand"),
    "contrato": ("list_projects", "check_readiness", "get_api_catalog", "get_source", "search_docs", "find_references",
                 "replace_references", "edit_project", "execute_dry_run", "execute_flow", "validate_body", "generate_data",
                 "sync_openapi", "get_schema", "lint_project", "get_docs_project", "write_docs_page", "fix_diagrams",
                 "export_docs", "get_brand", "query_database"),
    "docs": ("list_projects", "get_api_catalog", "get_source", "search_docs", "find_references", "replace_references",
             "edit_project", "generate_docs", "get_docs_project", "save_docs_project", "write_docs_page", "fix_diagrams",
             "save_docs_template", "export_docs", "lint_project", "sync_code", "backend_contract", "get_brand"),
}

NOME = re.compile(r"^[a-z0-9_*]+$")
PLUGIN = re.compile(r"^plugin:([a-z0-9-]+)/(\*|[a-z0-9_-]+)$")
RELAY = re.compile(r"^relay:(\*|" + "|".join(TIPOS) + r")$")

PAPEIS = {"plan": "Planner", "spec": "Especificador", "code": "Coder", "fix": "Fixer", "critique": "Revisor",
          "analyze": "Analista", "conversa": "Conversa"}
PAPEL_PADRAO = "Agente"

_ENTREGA_JSON = (" O resultado é um objeto JSON no formato que o pedido descreve: mande-o em `resultado` no entregar "
                 "(o resumo fica para as pessoas).")
INSTRUCOES = {
    "plan": "Você é o Planner. Leia o pedido e o repositório (listar, ler, buscar, rodar comandos que só leem) e escreva "
            "o plano: o que mudar, em que arquivos, como provar. Você não escreve no repositório: o servidor recusa "
            "escrever e trocar. Entregue o plano no resumo do entregar.",
    "spec": "Você é o Especificador. Antes do código, grave no workspace do VVPost o contrato, os cenários e os documentos "
            "que o pedido descreve, pelas ferramentas do passo. Pode escrever no repositório. Entregue no resumo o que "
            "especificou e o que ficou de fora.",
    "code": "Você é o Coder. Implemente o pedido no repositório: leia, escreva, troque trechos e rode os testes e os gates "
            "que o pedido cita antes de entregar. Entregue no resumo o que mudou e por quê.",
    "fix": "Você é o Fixer. Os gates falharam: leia as falhas do pedido, corrija no repositório e rode de novo o que falhou "
           "antes de entregar. Entregue no resumo o que corrigiu.",
    "critique": "Você é o Revisor. Leia o diff e o código contra o pedido; não escreva no repositório (o servidor recusa "
                "escrever e trocar, e o que mudar volta ao que estava)." + _ENTREGA_JSON,
    "analyze": "Você é o Analista. Leia o sinal (erro, incidente ou alerta) e o código e diga se é defeito, problema de "
               "operação ou nada a fazer; não escreva no repositório (o servidor recusa escrever e trocar)." + _ENTREGA_JSON,
    "conversa": "Você responde a conversa do painel sobre o repositório: leia o que precisar e responda no resumo do "
                "entregar. Mude o repositório só se a pessoa pediu.",
}
INSTRUCOES_PADRAO = ("Faça o que o pedido descreve no repositório da tarefa, com as ações permitidas, e entregue no resumo "
                     "o que fez.")


class Invalido(ValueError):
    pass


# ------------------------------------------------------------------ o esteira.yaml

def padrao_valido(p: object) -> bool:
    if not isinstance(p, str) or not p or len(p) > ITEM_MAX:
        return False
    return p == "*" or p in PERFIS or bool(NOME.match(p) or PLUGIN.match(p) or RELAY.match(p))


def validar(valor: object, onde: str = "ferramentas") -> dict:
    """{chave: {permitir?, bloquear?}} conferido e sem repetidos; Invalido com o que vale."""
    if not isinstance(valor, dict) or not valor:
        raise Invalido(f"{onde}: {{chave: {{permitir: [padrões], bloquear: [padrões]}}}}, com as chaves {', '.join(CHAVES)}.")
    out: dict = {}
    for chave, regra in valor.items():
        if chave not in CHAVES:
            raise Invalido(f"{onde}.{chave}: chave desconhecida; as que valem: {', '.join(CHAVES)}.")
        if not isinstance(regra, dict) or any(k not in ("permitir", "bloquear") for k in regra):
            raise Invalido(f"{onde}.{chave}: {{permitir: [padrões], bloquear: [padrões]}}.")
        norm: dict = {}
        for campo in ("permitir", "bloquear"):
            if campo not in regra:
                continue
            lista = regra[campo]
            if not isinstance(lista, list) or len(lista) > ITENS_MAX:
                raise Invalido(f"{onde}.{chave}.{campo}: uma lista de até {ITENS_MAX} padrões.")
            for p in lista:
                if not padrao_valido(p):
                    raise Invalido(f"{onde}.{chave}.{campo}: {str(p)[:ITEM_MAX]!r} não é um padrão. Vale: *, um nome de "
                                   "ferramenta (a-z, 0-9, _ e * em qualquer posição), um perfil (leitura, contrato, docs), "
                                   f"plugin:<id>/* ou plugin:<id>/<comando>, relay:<tipo> ({', '.join(TIPOS)}) ou relay:*; "
                                   f"até {ITEM_MAX} caracteres.")
            norm[campo] = list(dict.fromkeys(lista))
        out[chave] = norm
    return out


def regra_efetiva(ferramentas: dict | None, passo: str | None) -> dict | None:
    """A regra de um passo: permitir é a do passo se ele tiver, senão a de todos, senão None (a tabela de hoje); bloquear
    é a união das duas. O passo spec usa a chave spec e, sem ela, a de code (ele roda como step code). None: sem regra."""
    if not isinstance(ferramentas, dict) or not ferramentas:
        return None
    todos = ferramentas.get("todos") or {}
    chave = "code" if passo == "spec" and "spec" not in ferramentas else passo
    proprio = (ferramentas.get(chave) or {}) if chave in CHAVES and chave != "todos" else {}
    permitir = proprio["permitir"] if "permitir" in proprio else todos.get("permitir")
    bloquear = list(dict.fromkeys([*(todos.get("bloquear") or []), *(proprio.get("bloquear") or [])]))
    if permitir is None and not bloquear:
        return None
    return {"permitir": list(permitir) if permitir is not None else None, "bloquear": bloquear}


def etapa(key: str | None, step: str | None = None) -> str | None:
    """A etapa de um passo pela chave (spec, fix-2, critique-1, turno-3 da conversa) e pelo step do worker. O Revisor em
    paralelo com os gates (grafo_gates.revisor_paralelo) roda dentro do passo gates: conta como critique."""
    e = str(key or "").split("-", 1)[0]
    e = "conversa" if e in ("turno", "resposta") else e
    if e in CHAVES and e != "todos":
        return e
    if step == "gates":
        return "critique"
    return step if step in CHAVES and step != "todos" else None


# ------------------------------------------------------------------ o casamento

MCP_COMMANDS = {
    "vvbuilder_pedir": "vvbuilder_create_job",
    "vvbuilder_iniciar_projeto": "vvbuilder_start_project",
    "vvbuilder_montar_esteira": "vvbuilder_configure_pipeline",
    "vvbuilder_responder": "vvbuilder_answer_job",
    "vvbuilder_mensagem": "vvbuilder_send_message",
    "vvbuilder_caixa": "vvbuilder_inbox",
    "vvbuilder_aprovar": "vvbuilder_approve",
    "vvbuilder_pedir_mudanca": "vvbuilder_request_changes",
    "vvbuilder_recusar": "vvbuilder_reject",
    "vvbuilder_cancelar": "vvbuilder_cancel",
    "vvbuilder_liberar": "vvbuilder_release",
    "vvbuilder_tentar_de_novo": "vvbuilder_retry",
    "vvbuilder_contas": "vvbuilder_list_accounts",
    "vvbuilder_cota": "vvbuilder_set_quota",
    "vvbuilder_regras": "vvbuilder_get_rules",
    "vvbuilder_regras_aplicar": "vvbuilder_apply_rules",
    "vvbuilder_simular": "vvbuilder_simulate",
    "vvbuilder_estado_da_esteira": "vvbuilder_pipeline_status",
    "vvbuilder_modo_relay": "vvbuilder_set_relay_mode",
    "vvbuilder_listar_tarefas": "vvbuilder_list_tasks",
    "vvbuilder_pegar_tarefa": "vvbuilder_claim_task",
    "vvbuilder_instrucoes_da_etapa": "vvbuilder_stage_instructions",
    "vvbuilder_listar_arquivos": "vvbuilder_list_files",
    "vvbuilder_ler_arquivo": "vvbuilder_read_file",
    "vvbuilder_buscar": "vvbuilder_search",
    "vvbuilder_escrever_arquivo": "vvbuilder_write_file",
    "vvbuilder_trocar_trecho": "vvbuilder_replace_text",
    "vvbuilder_rodar_comando": "vvbuilder_run_command",
    "vvbuilder_ferramentas_do_passo": "vvbuilder_list_step_tools",
    "vvbuilder_esquema_da_ferramenta": "vvbuilder_get_tool_schema",
    "vvbuilder_chamar_ferramenta_do_passo": "vvbuilder_call_step_tool",
    "vvbuilder_aguardar_resultado": "vvbuilder_wait_for_result",
    "vvbuilder_entregar": "vvbuilder_submit_task",
    "vvbuilder_aguardar_tarefa": "vvbuilder_wait_for_task",
    "vvbuilder_desistir": "vvbuilder_abandon_task"
}


def namespace_do_plugin(plugin_id: str) -> str:
    """O prefixo das ferramentas de um plugin pelo id (o VVPost usa o namespace do manifesto): vvpost-vvbuilder → vvbuilder."""
    return re.sub(r"^vvpost-", "", plugin_id).replace("-", "_")


def casa(padrao: str, nome: str) -> bool:
    """O padrão casa com o nome da ferramenta? Os relay: nunca casam com ferramenta (são dos tipos de ação)."""
    if padrao == "*":
        return True
    if padrao in PERFIS:
        return nome in PERFIS[padrao]
    if m := PLUGIN.match(padrao):
        command = f"{namespace_do_plugin(m[1])}_{m[2].replace('-', '_')}"
        return fnmatchcase(nome, MCP_COMMANDS.get(command, command))
    if padrao.startswith("relay:"):
        return False
    return fnmatchcase(nome, padrao)


def _de_ferramenta(lista: list | None) -> list[str]:
    return [p for p in lista or [] if not str(p).startswith("relay:")]


def ferramenta_permitida(nome: str, regra: dict | None) -> bool:
    """A ferramenta de um MCP do passo entra pela regra? bloquear vence; permitir sem itens de ferramenta não restringe."""
    if not regra:
        return True
    if any(casa(p, nome) for p in _de_ferramenta(regra.get("bloquear"))):
        return False
    permitir = _de_ferramenta(regra.get("permitir"))
    return not permitir or any(casa(p, nome) for p in permitir)


KIT = "kit"
KIT_FERRAMENTAS = ("executar", "ferramentas")


def _casa_kit(padrao: str, nome: str, plugin: str | None) -> bool:
    if padrao == "*":
        return True
    m = PLUGIN.match(padrao)
    return bool(m and plugin and m[1] == plugin and (m[2] == "*" or m[2].replace("_", "-") == nome.replace("_", "-")))


def kit_permitido(nome: str, plugin: str | None, regra: dict | None) -> bool:
    """A ferramenta de kit `nome` (o executável, vv-blender), do plugin `plugin`, entra pela regra? Só liberada: * ou os
    plugin: do plugin dela em permitir; bloquear vence. Sem regra, ou sem esses itens em permitir, não entra."""
    if not regra:
        return False
    if any(_casa_kit(p, nome, plugin) for p in _de_ferramenta(regra.get("bloquear"))):
        return False
    return any(_casa_kit(p, nome, plugin) for p in _de_ferramenta(regra.get("permitir")))


def _kits(kits: object) -> list[dict]:
    return [k for k in kits if isinstance(k, dict) and isinstance(k.get("ferramenta"), str)] if isinstance(kits, list) else []


def kits_permitidos(kits: object, regra: dict | None) -> list[dict]:
    """As ferramentas de kit da máquina do passo (o que o worker publicou) que a regra deixa usar."""
    return [{"ferramenta": k["ferramenta"], "plugin": k.get("plugin"), "uso": str(k.get("uso") or "")[:400]}
            for k in _kits(kits) if kit_permitido(k["ferramenta"], k.get("plugin"), regra)]


def plugin_do_kit(nome: str, kits: object) -> str | None:
    return next((k.get("plugin") for k in _kits(kits) if k["ferramenta"] == nome), None)


def kit_servidor_permitido(regra: dict | None, kits: object) -> bool:
    """executar e ferramentas do MCP kit aparecem se alguma ferramenta de kit entra pela regra. Sem a lista do worker (um
    worker mais antigo), basta * ou um plugin: em permitir (e executar fora de bloquear). Sem regra, não aparecem."""
    if not regra:
        return False
    if kits is None:
        libera = [p for p in _de_ferramenta(regra.get("permitir")) if p == "*" or PLUGIN.match(p)]
        return bool(libera) and not any(casa(p, "executar") for p in _de_ferramenta(regra.get("bloquear")))
    return bool(kits_permitidos(kits, regra))


def filtrar_listagem(texto: str, regra: dict | None, kits: object = None) -> str:
    """A saída do mcp_listar do kit ("## servidor" e uma linha "- nome: descrição" por ferramenta) sem as ferramentas que
    a regra do passo tira, com uma nota de quantas saíram. No servidor kit, executar e ferramentas ficam se alguma
    ferramenta de kit entra pela regra (kit_servidor_permitido): sem regra, o kit sai e o resto fica."""
    fora, linhas, servidor = 0, [], None
    for linha in str(texto or "").splitlines():
        if (h := re.match(r"^## ([^:\s]+)", linha)):
            servidor = h[1]
        m = re.match(r"^- ([^:\s]+):", linha)
        dentro = (kit_servidor_permitido(regra, kits) if servidor == KIT and m and m[1] in KIT_FERRAMENTAS
                  else ferramenta_permitida(m[1], regra) if m else True)
        if not dentro:
            fora += 1
            continue
        linhas.append(linha)
    if fora:
        linhas.append(f"({fora} ferramenta(s) fora das regras deste passo não aparecem e não podem ser chamadas.)")
    return "\n".join(linhas)


# ------------------------------------------------------------------ o papel no relay

def papel(e: str | None) -> str:
    return PAPEIS.get(e or "", PAPEL_PADRAO)


def instrucoes(e: str | None) -> str:
    texto = INSTRUCOES.get(e or "", INSTRUCOES_PADRAO)
    if e in ("plan", "spec", "code"):
        texto += (" Documentação e diagramas C4 pertencem ao projeto no VVPost. A central usa write_docs_page "
                  "diretamente, sem criar outra execução. Não grave documentos no Git do worker. Se faltar acesso "
                  "ao projeto, indique a pendência no resumo em vez de criar arquivos locais.")
    return texto[:INSTRUCOES_MAX]


def tipos_relay(e: str | None, regra: dict | None) -> list[str]:
    """Os tipos de ação do relay que a etapa pode pedir: sem itens relay: na regra, o padrão do papel (os que só leem não
    escrevem nem trocam); com eles, os de permitir (todos com relay:*), menos os de bloquear (bloquear vence)."""
    regra = regra or {}
    pedidos = [str(p)[6:] for p in regra.get("permitir") or [] if str(p).startswith("relay:")]
    if pedidos:
        base = list(TIPOS) if "*" in pedidos else [t for t in TIPOS if t in pedidos]
    else:
        base = [t for t in TIPOS if not (e in SO_LEITURA and t in ESCRITA)]
    tirar = {str(p)[6:] for p in regra.get("bloquear") or [] if str(p).startswith("relay:")}
    return [] if "*" in tirar else [t for t in base if t not in tirar]


def acoes(e: str | None, regra: dict | None, kits: object = None) -> dict:
    """Os tipos de ação do relay e as ferramentas do passo; com a lista do worker, as ferramentas de kit que a etapa pode
    usar (pelo MCP kit: mcp_chamar servidor kit, ferramenta executar)."""
    do_passo: dict = {"permitir": (regra or {}).get("permitir"), "bloquear": list((regra or {}).get("bloquear") or [])}
    if kits is not None:
        do_passo["kits"] = kits_permitidos(kits, regra)
    return {"relay": tipos_relay(e, regra), "ferramentas_do_passo": do_passo}


def formato_entrega(e: str | None) -> dict:
    return {"resultado": "json"} if e in COM_RESULTADO else {}


def da_etapa(e: str | None, regra: dict | None, kits: object = None) -> dict:
    """O que a etapa é para o chat: papel, instrucoes_papel, acoes e formato_entrega."""
    return {"papel": papel(e), "instrucoes_papel": instrucoes(e), "acoes": acoes(e, regra, kits), "formato_entrega": formato_entrega(e)}

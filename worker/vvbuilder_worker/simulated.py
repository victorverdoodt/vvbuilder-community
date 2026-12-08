"""Agente simulado: deixa testar o VVBuilder inteira sem chave de API.

Só conhece a issue de demonstração do demo-api (GET /pedidos/{id}). O "coder" entrega o código, o
contrato no VVPost e um teste, mas com um defeito de propósito (devolve 200 com null para pedido
que não existe); o teste de contrato pega, e o "fixer" corrige. Assim o laço de correção também
aparece na demonstração.

Também conhece o incidente que essa rota causa em produção: um id com "%" inválido faz o
decodeURIComponent lançar URIError fora de qualquer try, o processo cai e o VVCloud abre o incidente.
Quando a issue traz o URIError (o diagnóstico do VVCloud), o "coder" trata o id inválido com 400.
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import Callable

PLAN = """## Plano

1. `src/pedidos.js`: função `buscarPedido(id)`.
2. `src/app.js`: rota `GET /pedidos/{id}` com o mesmo token das outras; 404 com `{ erro }` quando não existe.
3. Contrato no VVPost (`vvpost/connectors/pedidos.connector.vvpost.json`): endpoint `buscar`, com
   exemplos 200 e 404 (com schema) e os cenários `ok` (1001), `nao-encontrado` (9999) e `sem-token`.
4. Teste em `test/app.test.js` para o pedido encontrado.
5. Gates: `vvpost validate --lint`, `npm test` e os cenários pelo runner do tenant.
"""


def _edit(path: str, old: str, new: str) -> None:
    text = open(path, encoding="utf-8").read()
    if old not in text:
        raise RuntimeError(f"simulado: trecho não encontrado em {path}")
    open(path, "w", encoding="utf-8").write(text.replace(old, new, 1))


PLAN_INCIDENT = """## Plano (incidente do VVCloud)

1. Causa, pelos logs do incidente: `URIError: URI malformed` em `decodeURIComponent` na rota `GET /pedidos/{id}`.
   A exceção sai do handler, o Node encerra o processo e o Swarm reinicia a tarefa.
2. `src/app.js`: decodificar o id dentro de `try`; id malformado devolve 400 com `{ erro }`.
3. Teste em `test/app.test.js` com `/pedidos/%E0%A4` esperando 400 (e o servidor seguindo de pé).
4. Contrato no VVPost: exemplo 400 em `pedidos/buscar`.
"""


def _incident(issue: str) -> bool:
    return "URIError" in (issue or "")


def analyze(issue: str) -> dict:
    """Análise de erro de log: o URIError do demo-api é defeito; memória no limite (telemetria) é de operação; o resto, nada."""
    if "URIError" in issue:
        return {"bug": True, "title": "GET /pedidos/{id} derruba o processo com id inválido (URIError)",
                "body": "O `decodeURIComponent` do id lança `URIError` fora de qualquer try quando o id tem `%` inválido, e o "
                        "processo cai. Trate o id inválido com 400 `{ erro }` e cubra com teste e com o cenário `id-invalido` no contrato."}
    if "telemetria (memory" in issue:
        return {"bug": False, "ops": True, "title": "Memória do serviço no limite: aumentar o limite do contêiner",
                "body": "O contêiner passa de 90% do limite de memória há mais de 10 minutos, sem vazamento aparente no código. "
                        "Aumente `memoryMb` do serviço no Terraform do ambiente e confira na aba Incidentes que o alerta fecha."}
    return {"bug": False, "reason": "o erro do log não aponta para o código deste repositório (simulado)"}


def plan(repo: str, log: Callable[[str], None], issue: str = "") -> str:
    log("[simulado] lendo o repositório e o catálogo do VVPost…")
    conectores = os.path.join(repo, "vvpost", "connectors")
    if not any(os.path.exists(os.path.join(conectores, n)) for n in ("pedidos.connector.vvpost.json", "pedidos.connector.obk")):
        raise RuntimeError("O agente simulado só conhece o repositório demo-api.")
    if _incident(issue):
        log("[simulado] incidente do VVCloud: URIError em decodeURIComponent derrubou o processo")
        return PLAN_INCIDENT
    return PLAN


def code_incident(repo: str, log: Callable[[str], None]) -> str:
    app = os.path.join(repo, "src", "app.js")
    log("[simulado] src/app.js: id malformado devolve 400 em vez de derrubar o processo")
    _edit(app, "        const pedido = buscarPedido(decodeURIComponent(porId[1]))\n",
          "        let id\n"
          "        try {\n          id = decodeURIComponent(porId[1])\n        } catch {\n          return json(res, 400, { erro: 'id inválido' })\n        }\n"
          "        const pedido = buscarPedido(id)\n")
    log("[simulado] test/app.test.js: /pedidos/%E0%A4 → 400")
    with open(os.path.join(repo, "test", "app.test.js"), "a", encoding="utf-8") as f:
        f.write(
            "\ntest('id malformado devolve 400 sem derrubar o servidor', () =>\n  withServer(async (base) => {\n"
            "    const res = await fetch(`${base}/pedidos/%E0%A4`, auth)\n    assert.equal(res.status, 400)\n"
            "    assert.equal((await fetch(`${base}/pedidos/1001`, auth)).status, 200)\n  }))\n"
        )
    log("[simulado] vvpost: exemplo 400 em pedidos/buscar")
    path = os.path.join(repo, "vvpost", "connectors", "pedidos.connector.vvpost.json")
    connector = json.load(open(path, encoding="utf-8"))
    buscar = next(e for e in connector["endpoints"] if e["id"] == "buscar")
    erro_schema = {"type": "object", "required": ["erro"], "properties": {"erro": {"type": "string"}}}
    buscar["description"] = "Um pedido pelo id; 404 quando não existe; 400 quando o id vem malformado."
    buscar["examples"].append({"id": "id-invalido", "name": "Id malformado", "status": 400, "body": {"erro": "id inválido"}, "schema": erro_schema})
    with open(path, "w", encoding="utf-8") as f:
        json.dump(connector, f, indent=2, ensure_ascii=False)
        f.write("\n")
    _para_obk(repo, log)
    return "Id malformado em GET /pedidos/{id} devolve 400 (antes derrubava o processo), com teste e exemplo no contrato."


def code(repo: str, log: Callable[[str], None], issue: str = "") -> str:
    if _incident(issue):
        return code_incident(repo, log)
    log("[simulado] src/pedidos.js: buscarPedido")
    with open(os.path.join(repo, "src", "pedidos.js"), "a", encoding="utf-8") as f:
        f.write("\nexport function buscarPedido(id) {\n  return pedidos.find((p) => p.id === id) ?? null\n}\n")

    log("[simulado] src/app.js: GET /pedidos/{id}")
    app = os.path.join(repo, "src", "app.js")
    _edit(app, "import { listarPedidos } from './pedidos.js'", "import { buscarPedido, listarPedidos } from './pedidos.js'")
    _edit(
        app,
        "      if (req.method === 'GET' && url.pathname === '/pedidos') return json(res, 200, { itens: listarPedidos() })\n",
        "      if (req.method === 'GET' && url.pathname === '/pedidos') return json(res, 200, { itens: listarPedidos() })\n"
        "      const porId = url.pathname.match(/^\\/pedidos\\/([^/]+)$/)\n"
        "      if (req.method === 'GET' && porId) return json(res, 200, buscarPedido(decodeURIComponent(porId[1])))\n",
    )

    log("[simulado] vvpost: endpoint pedidos/buscar com exemplos e cenários")
    path = os.path.join(repo, "vvpost", "connectors", "pedidos.connector.vvpost.json")
    connector = json.load(open(path, encoding="utf-8"))
    listar = next(e for e in connector["endpoints"] if e["id"] == "listar")
    pedido_schema = listar["examples"][0]["schema"]["properties"]["itens"]["items"]
    erro_schema = {"type": "object", "required": ["erro"], "properties": {"erro": {"type": "string"}}}
    connector["endpoints"].append({
        "id": "buscar",
        "name": "Buscar pedido",
        "description": "Um pedido pelo id; 404 quando não existe.",
        "method": "GET",
        "path": "/pedidos/{id}",
        "examples": [
            {"id": "ok", "name": "Encontrado", "status": 200, "body": {"id": "1001", "cliente": "Ana", "total": 150.5, "status": "pago"}, "schema": pedido_schema},
            {"id": "nao-encontrado", "name": "Não existe", "status": 404, "body": {"erro": "pedido não encontrado"}, "schema": erro_schema},
        ],
        "scenarios": [
            {"id": "ok", "name": "Pedido existente", "overrides": {"pathParams": {"id": "1001"}}, "assertions": [
                {"target": "status", "operator": "equals", "expected": 200},
                {"target": "body.id", "operator": "equals", "expected": "1001"}]},
            {"id": "nao-encontrado", "name": "Pedido inexistente devolve 404", "overrides": {"pathParams": {"id": "9999"}}, "assertions": [
                {"target": "status", "operator": "equals", "expected": 404}]},
            {"id": "sem-token", "name": "Sem token devolve 401", "overrides": {"pathParams": {"id": "1001"}, "headers": None}, "assertions": [
                {"target": "status", "operator": "equals", "expected": 401}]},
        ],
    })
    with open(path, "w", encoding="utf-8") as f:
        json.dump(connector, f, indent=2, ensure_ascii=False)
        f.write("\n")
    _para_obk(repo, log)

    log("[simulado] test/app.test.js: pedido encontrado")
    with open(os.path.join(repo, "test", "app.test.js"), "a", encoding="utf-8") as f:
        f.write(
            "\ntest('busca um pedido pelo id', () =>\n  withServer(async (base) => {\n"
            "    const res = await fetch(`${base}/pedidos/1001`, auth)\n    assert.equal(res.status, 200)\n"
            "    assert.equal((await res.json()).cliente, 'Ana')\n  }))\n"
        )
    return "Rota GET /pedidos/{id}, contrato no VVPost (endpoint pedidos/buscar) e teste unitário."


def _para_obk(repo: str, log: Callable[[str], None]) -> None:
    """O VVPost community não abre mais o projeto em JSON: o simulado edita o conector da demo-api em JSON e o converte
    para .obk (vvpost migrate --obk), como uma pessoa faria. Sem o CLI (os testes do worker), fica em JSON."""
    cli = os.environ.get("VVPOST_CLI", "/opt/vvpost/out/main/cli.js")
    if not os.path.exists(cli):
        return
    r = subprocess.run(["node", cli, "migrate", "--workspace", "vvpost", "--obk"], cwd=repo, capture_output=True, text=True, timeout=120)
    log(f"[simulado] vvpost migrate --obk: {(r.stdout or r.stderr).strip().splitlines()[0] if (r.stdout or r.stderr).strip() else r.returncode}")


REVISOR_BLOQUEIA = "[revisor-bloqueia]"


def critique(issue: str, round_: int) -> dict:
    """Revisor simulado: aprova; com a marca REVISOR_BLOQUEIA na issue, bloqueia a primeira rodada (para a demonstração
    e os testes verem o achado voltar para o Fixer)."""
    if REVISOR_BLOQUEIA in (issue or "") and round_ == 0:
        return {"veredito": "mudar", "resumo": "A rota nova não registra o acesso como as vizinhas.",
                "achados": [{"gravidade": "bloqueante", "arquivo": "src/pedidos.js", "linha": 1,
                             "texto": "buscarPedido não registra a consulta; as outras funções do módulo registram."}]}
    return {"veredito": "aprovar", "resumo": "A mudança faz o que a issue pede e os testes provam.", "achados": []}


def fix(repo: str, failures: str, log: Callable[[str], None]) -> str:
    if "O Revisor" in failures:
        log("[simulado] corrigindo o achado do Revisor em src/pedidos.js")
        path = os.path.join(repo, "src", "pedidos.js")
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n// Consulta registrada (achado do Revisor).\n")
        return "Achado do Revisor corrigido."
    app = os.path.join(repo, "src", "app.js")
    text = open(app, encoding="utf-8").read()
    bug = "return json(res, 200, buscarPedido(decodeURIComponent(porId[1])))"
    if bug not in text:
        log("[simulado] nada que eu saiba corrigir nas falhas")
        return "Sem correção."
    log("[simulado] pedidos/buscar/nao-encontrado esperava 404: a rota devolvia 200 com null")
    _edit(
        app,
        "      if (req.method === 'GET' && porId) " + bug + "\n",
        "      if (req.method === 'GET' && porId) {\n"
        "        const pedido = buscarPedido(decodeURIComponent(porId[1]))\n"
        "        return pedido ? json(res, 200, pedido) : json(res, 404, { erro: 'pedido não encontrado' })\n"
        "      }\n",
    )
    return "Pedido inexistente agora devolve 404 com { erro }."


# ---------------------------------------------------------------- benchmark (orchestrator benchmark.py)
# O orquestrador manda ao simulado (e só a ele) a correção pronta do caso: os arquivos da base que o defeito mudou. Com
# "erra", ele faz uma mudança que não corrige, e a rodada mostra uma entrega errada (gates passam, o oráculo reprova).

def bench_plan(issue: str, log: Callable[[str], None]) -> str:
    log("[simulado] benchmark: lendo a issue do caso")
    first = (issue or "").strip().splitlines()[0][:200] if (issue or "").strip() else ""
    return f"## Plano (benchmark)\n\n1. Reproduzir o defeito: {first}\n2. Corrigir no código e cobrir com teste.\n3. Gates: `vvpost validate --lint`, `npm test` e os cenários.\n"


def bench_code(repo: str, sim: dict, step: str, log: Callable[[str], None]) -> str:
    if step != "code":
        log("[simulado] benchmark: nada a corrigir nas falhas")
        return "Sem correção."
    if sim.get("erra"):
        log("[simulado] benchmark: mudança que não corrige o defeito (caso marcado para errar)")
        with open(os.path.join(repo, "src", "app.js"), "a", encoding="utf-8") as f:
            f.write("\n// Revisado pelo agente simulado.\n")
        return "Revisei o código e não achei o defeito."
    for rel, content in (sim.get("files") or {}).items():
        log(f"[simulado] benchmark: corrigindo {rel}")
        with open(os.path.join(repo, rel), "w", encoding="utf-8") as f:
            f.write(content)
    return "Defeito corrigido."

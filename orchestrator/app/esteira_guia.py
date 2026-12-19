"""As regras para montar a esteira de um repositório (GET /api/esteira/regras): o formato do esteira.yaml na etapa
desenvolver, as etapas com o papel de cada uma, os perfis de ferramentas, os plugins instalados nos workers online com
o plugin:<id>/* de cada um, e a esteira que está valendo para o repositório.

Quem lê é o agente que inicia um projeto pelo MCP do VVPost (vvpost-vvbuilder, montar-esteira): sem esteira, ele
monta a esteira certa para o objetivo a partir daqui, simula (PUT /api/esteira?simular=true) e a pessoa aplica no
balão do VVPost (Victor, 18/12: "receber as regras da esteira, plugins e já montar a esteira certa pro objetivo").
Só lê: nada aqui grava.
"""

from __future__ import annotations

from . import db, esteira, leases, relay_regras

# O que o desenvolver aceita, com o que cada opção faz, para quem monta o arquivo (esteira_validacao._desenvolver).
OPCOES = {
    "agente": "o agente dos passos: um nome de agentes ou a CLI (acp-relay faz o relay operar)",
    "revisor": "o Revisor: um nome de agentes, a CLI, auto ou off",
    "revisor_passadas": "1, 2 ou auto",
    "correcoes": "rodadas de auto-correção dos gates (0 a 5)",
    "revisao": "humana, ou automatica com score_minimo",
    "score_minimo": "o score com que o código entra sem pessoa (com revisao automatica)",
    "sem_produto": "pedir, prototipar ou parar",
    "ferramentas": "por etapa (todos, plan, spec, code, fix, critique, analyze, conversa): {permitir, bloquear}; "
                   "bloquear vence; sem regra, vale a tabela de cada papel; ferramenta de plugin só entra com * ou "
                   "plugin:<id>/* (ou plugin:<id>/<ferramenta>) em permitir",
    "relay_resumo": "o modelo do resumo da execução que o chat do relay mostra",
    "modo": "codigo ou documentacao: o padrão dos pedidos que não dizem o modo",
}
FORMATO = ("versao: 1, repositorios: [{repo, etapas: [{desenvolver: {opções}}]}]. Um repositório da pasta do VVPost "
           "leva só a etapa desenvolver; os repositórios que ficam fora do arquivo não mudam. Simule com "
           "PUT /api/esteira?simular=true antes de aplicar.")
PLUGINS_MAX = 60


def _kits_online() -> list[tuple[str, list[dict]]]:
    rows = db.q(f"SELECT w.name, w.info->'kits' AS kits FROM workers w WHERE {leases.alive_sql('w.name')} ORDER BY w.name")
    return [(r["name"], [k for k in (r.get("kits") or []) if isinstance(k, dict) and k.get("ferramenta")]) for r in rows]


def plugins(ferramentas: dict | None) -> list[dict]:
    """Os plugins que têm ferramenta num worker online, cada um com o padrão que o libera e as etapas em que a regra do
    repositório já o libera. A ferramenta sem plugin (um kit da imagem) entra pelo próprio nome."""
    por: dict[str, dict] = {}
    for worker, kits in _kits_online():
        for k in kits:
            plugin = k.get("plugin") or None
            chave = plugin or f"kit:{k.get('kit') or k['ferramenta']}"
            p = por.setdefault(chave, {"plugin": plugin, "kit": k.get("kit"),
                                       "padrao": f"plugin:{plugin}/*" if plugin else k["ferramenta"],
                                       "ferramentas": {}, "workers": []})
            p["ferramentas"].setdefault(k["ferramenta"], {"ferramenta": k["ferramenta"], "uso": str(k.get("uso") or "")[:200]})
            if worker not in p["workers"]:
                p["workers"].append(worker)
    out = []
    for p in sorted(por.values(), key=lambda p: (p["plugin"] is None, p["plugin"] or p["padrao"])):
        nomes = list(p["ferramentas"])
        p["ferramentas"] = list(p["ferramentas"].values())
        p["liberado_em"] = [e for e in relay_regras.CHAVES if e != "todos" and any(
            relay_regras.kit_permitido(n, p["plugin"], relay_regras.regra_efetiva(ferramentas, e)) for n in nomes)]
        out.append(p)
    return out[:PLUGINS_MAX]


def guia(repo: str | None) -> dict:
    s = esteira.regras(repo)
    row = db.one("SELECT r.name, r.kind, r.esteira, c.name AS cliente FROM repos r LEFT JOIN clients c ON c.id = r.client_id WHERE r.name = %s",
                 repo) if repo else None
    ferramentas = s.get("ferramentas") if isinstance(s.get("ferramentas"), dict) else None
    etapas = [{"etapa": e, "papel": relay_regras.papel(e), "instrucoes": relay_regras.instrucoes(e),
               "so_leitura": e in relay_regras.SO_LEITURA, "regra": relay_regras.regra_efetiva(ferramentas, e)}
              for e in relay_regras.CHAVES if e != "todos"]
    atual = None
    if row is not None:
        regras_repo = (row.get("esteira") or {}).get("regras") or {}
        atual = {"repo": row["name"], "cliente": row.get("cliente"), "tem_esteira": bool(row.get("esteira")),
                 "pasta_vvpost": row.get("kind") == "vvpost",
                 "desenvolver": {k: regras_repo[k] for k in ("default_agent", "ferramentas", "modo", "max_fixes") if k in regras_repo}}
    return {"formato": FORMATO, "opcoes_desenvolver": OPCOES, "etapas": etapas,
            "perfis": {k: list(v) for k, v in relay_regras.PERFIS.items()},
            "padroes": "* (tudo), um perfil, um nome de ferramenta com curinga, plugin:<id>/* ou plugin:<id>/<ferramenta>, relay:<tipo> ou relay:*",
            "plugins": plugins(ferramentas), "repo": atual,
            "modo": s.get("modo") if s.get("modo") in ("codigo", "documentacao") else "codigo",
            "documentacao": "vvpost/docs/esteira-yaml.md"}


@esteira.router.get("/api/esteira/regras")
def get_regras(repo: str | None = None):
    return guia(repo or None)


from . import esteira_visual  # noqa: E402,F401 - registra rotas no mesmo router

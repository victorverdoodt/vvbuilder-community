"""O formato da resposta final dos passos que respondem com JSON (Revisor e Analista), como JSON Schema.

A CLI que aceita um schema obriga a resposta a segui-lo: o Codex com `exec --output-schema <arquivo>` e o Claude Code com
`-p --json-schema <schema>`. As outras (Gemini, OpenCode) seguem pelo texto do prompt e pelo last_json de sempre. O schema
é o modo estrito da OpenAI (o do Codex): todo campo em required, sem campo a mais, e o opcional como null.
"""

import json
import os

from . import guia, protocolo

_ACHADO = {
    "type": "object",
    "additionalProperties": False,
    "required": ["gravidade", "categoria", "classe", "arquivo", "linha", "texto", "confianca", "reaberto"],
    "properties": {
        "gravidade": {"type": "string", "enum": ["bloqueante", "importante", "menor"]},
        "categoria": {"type": "string", "enum": ["issue", "defeito", "seguranca", "confiabilidade", "api", "testes", "manutencao"]},
        # A classe do problema em poucas palavras ("nulo", "corrida", "limite", "acesso sem checagem"): agrupa os achados
        # para medir quais classes o Revisor acerta (ReviewBench) e quais o Fixer contesta.
        "classe": {"type": ["string", "null"]},
        "arquivo": {"type": "string"},
        "linha": {"type": "integer"},
        "texto": {"type": "string"},
        "confianca": {"type": "number"},
        # Bloqueante da revisão anterior que continua sem solução (a régua fixa: só ele, ou um de segurança, de perda de
        # dados ou do critério, bloqueia da segunda revisão em diante).
        "reaberto": {"type": "boolean"},
    },
}

# A conferência visual (revisao.visual): o que a imagem da evidência mostra contra o que o critério pede.
_VISUAL = {
    "type": ["object", "null"],
    "additionalProperties": False,
    "required": ["imagem_mostra", "criterio_pede", "bate"],
    "properties": {"imagem_mostra": {"type": "string"}, "criterio_pede": {"type": "string"}, "bate": {"type": ["boolean", "null"]}},
}

CRITIQUE = {
    "type": "object",
    "additionalProperties": False,
    "required": ["veredito", "resumo", "achados", "criterio_provado", "visual"],
    "properties": {
        "veredito": {"type": "string", "enum": ["aprovar", "mudar"]},
        "resumo": {"type": "string"},
        "achados": {"type": "array", "items": _ACHADO},
        # O diff e a evidência provam o critério de pronto? null quando o job não tem critério.
        "criterio_provado": {"type": ["boolean", "null"]},
        "visual": _VISUAL,
    },
}

_TEXTO_OU_NULL = {"type": ["string", "null"]}

ANALYZE = {
    "type": "object",
    "additionalProperties": False,
    "required": ["bug", "ops", "title", "body", "reason"],
    "properties": {"bug": {"type": "boolean"}, "ops": {"type": "boolean"}, "title": _TEXTO_OU_NULL, "body": _TEXTO_OU_NULL,
                   "reason": _TEXTO_OU_NULL},
}

# A verificação dos achados de segurança do Revisor (steps.verificar_seguranca): um veredito por achado, pelo número.
VERIFICAR = {
    "type": "object",
    "additionalProperties": False,
    "required": ["vereditos"],
    "properties": {
        "vereditos": {"type": "array", "items": {
            "type": "object",
            "additionalProperties": False,
            "required": ["id", "veredito", "motivo"],
            "properties": {"id": {"type": "integer"}, "veredito": {"type": "string", "enum": ["confirmado", "rejeitado"]},
                           "motivo": {"type": "string"}},
        }},
    },
}

POR_PASSO = {"critique": CRITIQUE, "analyze": ANALYZE, "verificar": VERIFICAR, "guia": guia.ESQUEMA}
# Os pacotes das arestas entre os agentes (protocolo.py, a cópia do orquestrador): o Planner → Coder e o gates → Fixer.
# Nenhum passo pede a resposta neles ainda (fase 1, em sombra); a fase 5 liga o --json-schema por par de CLIs.
POR_ARESTA = protocolo.ESQUEMAS


def de(step: str | None) -> dict | None:
    return POR_PASSO.get(step or "")


def arquivo(schema: dict, repo_dir: str, nome: str) -> str:
    """Grava o schema fora do repositório (ao lado dele, na pasta do job) e devolve o caminho, para o --output-schema."""
    path = os.path.abspath(os.path.join(repo_dir, "..", f"schema-{nome}.json"))
    with open(path, "w") as f:
        json.dump(schema, f)
    return path

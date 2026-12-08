"""Grava a spec OpenAPI do orquestrador em vvpost/openapi/vvbuilder.json: o contrato do VVBuilder no VVPost.

Só o motor: as rotas das extensões (nuvem, VVCloud) ficam fora, para a spec ser a mesma aqui e no vvbuilder-community.
O CI confere que o arquivo está em dia (--check); depois de mudar uma rota, rode este script e o `vvpost sync`.
    python scripts/openapi.py [--check]
"""

import json
import re
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "orchestrator"))

from app import extensoes  # noqa: E402

extensoes._tentou = True  # sem as extensões: a spec do motor
from app.main import app  # noqa: E402

SAIDA = RAIZ / "vvpost" / "openapi" / "vvbuilder.json"


def _ids(dados: dict) -> None:
    """operationId = nome da função da rota (add_repo, em vez do add_repo_api_repos_post do FastAPI); repetido ganha
    a área da rota no fim (listar_alertas). É o id do endpoint no VVPost: mudar o nome da função renomeia o endpoint no próximo sync."""
    ops = []
    for caminho, metodos in dados["paths"].items():
        for metodo, op in metodos.items():
            sufixo = re.sub(r"\W", "_", caminho) + "_" + metodo
            atual = op["operationId"]
            literais = [p for p in caminho.removeprefix("/api/").split("/") if p and not p.startswith("{")] or ["raiz"]
            area = re.sub(r"\W", "_", literais[0] if len(literais) == 1 else f"{literais[0]}_{literais[-1]}")
            ops.append((op, atual[: -len(sufixo)] if atual.endswith(sufixo) else atual, metodo, area))
    contagem: dict[str, int] = {}
    for _, nome, _, _ in ops:
        contagem[nome] = contagem.get(nome, 0) + 1
    finais = []
    for op, nome, _, area in ops:
        finais.append(nome if contagem[nome] == 1 else f"{nome}_{area}")
    repetidos = {f for f in finais if finais.count(f) > 1}
    for (op, _, _, _), final in zip(ops, finais):
        if final not in repetidos:  # senão fica o id do FastAPI, que já é único
            op["operationId"] = final


_EXEMPLOS = {r"^[\w.-]+/[\w.-]+$": "dono/repo"}


def _exemplos(no) -> None:
    """Texto com padrão e sem exemplo ganha um que passa no padrão (a primeira opção de ^(a|b)$, uma URL, dono/repo):
    o VVPost monta o corpo padrão de cada endpoint com ele, em vez de "string", que o próprio schema recusaria."""
    if isinstance(no, list):
        for x in no:
            _exemplos(x)
        return
    if not isinstance(no, dict):
        return
    padrao = no.get("pattern")
    if no.get("type") == "string" and padrao and "example" not in no and "default" not in no:
        opcoes = re.fullmatch(r"\^\(([^()]*)\)\$", padrao)
        if opcoes:
            no["example"] = next(o for o in opcoes.group(1).split("|") if o) if opcoes.group(1).strip("|") else ""
        elif padrao.startswith("^https?://"):
            no["example"] = "https://exemplo.com"
        elif padrao in _EXEMPLOS:
            no["example"] = _EXEMPLOS[padrao]
    for v in no.values():
        _exemplos(v)


def spec() -> str:
    dados = app.openapi()
    _ids(dados)
    _exemplos(dados.get("components", {}))
    dados["info"]["description"] = "A API do orquestrador do VVBuilder: jobs, repositórios, esteira e agentes."
    return json.dumps(dados, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    texto = spec()
    if "--check" in sys.argv:
        if not SAIDA.exists() or SAIDA.read_text(encoding="utf-8") != texto:
            print("vvpost/openapi/vvbuilder.json está atrás do código: rode python scripts/openapi.py e o vvpost sync")
            sys.exit(1)
        print("spec em dia")
    else:
        SAIDA.parent.mkdir(parents=True, exist_ok=True)
        SAIDA.write_text(texto, encoding="utf-8")
        print(f"spec gravada em {SAIDA.relative_to(RAIZ)}")

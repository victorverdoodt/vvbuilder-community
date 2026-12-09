#!/usr/bin/env python3
"""O Compose do modo local que o VVPost sobe sem o clone deste repositório (vvpost.containers do plugin vvpost-vvbuilder).

    python scripts/compose_vvpost.py v0.11.0 > vvbuilder-local.compose.yml

Sai do docker-compose.local.yml: as imagens fixadas na tag (no lugar de ${VVBUILDER_VERSAO:-latest}), sem os build,
sem as âncoras x-* e sem os serviços de perfil (o GitHub simulado monta uma pasta daqui). O VVPost só aceita o arquivo
assim: só imagens, e o único caminho da máquina montado é o socket do Docker. O release de cada versão leva o arquivo
(workflow versao), e o plugin copia o da versão que fixa. O --manifesto imprime o bloco containers do plugin.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import yaml

RAIZ = Path(__file__).resolve().parent.parent
ORIGEM = RAIZ / "docker-compose.local.yml"
VERSAO = "${VVBUILDER_VERSAO:-latest}"
# Os segredos que o setup.sh --local gera: o VVPost gera os mesmos, uma vez, no .env dele.
SEGREDOS = ["POSTGRES_PASSWORD", "WORKER_TOKEN", "DEMO_API_TOKEN", "VVBUILDER_SECRET_KEY"]

CABECALHO = """\
# VVBuilder no modo local, para o VVPost subir sem o clone do vvbuilder-community (gerado por
# scripts/compose_vvpost.py a partir do docker-compose.local.yml, na versão {tag}). O VVPost grava o .env ao lado,
# com os segredos gerados uma vez, a porta (VVBUILDER_PORT) e o grupo do socket do Docker (DOCKER_GID). As chaves
# dos agentes (ANTHROPIC_API_KEY...) podem ir no mesmo .env ou no painel.
"""


def _trocar_versao(valor, tag: str):
    if isinstance(valor, str):
        return valor.replace(VERSAO, tag)
    if isinstance(valor, dict):
        return {k: _trocar_versao(v, tag) for k, v in valor.items()}
    if isinstance(valor, list):
        return [_trocar_versao(v, tag) for v in valor]
    return valor


def gerar(tag: str, texto: str | None = None) -> dict:
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise ValueError(f"tag inválida: {tag} (vX.Y.Z)")
    doc = yaml.safe_load(texto if texto is not None else ORIGEM.read_text(encoding="utf-8"))
    doc = {k: v for k, v in doc.items() if not k.startswith("x-")}
    servicos = {}
    for nome, servico in doc["services"].items():
        if servico.get("profiles"):
            continue
        servico = {k: v for k, v in servico.items() if k != "build"}
        volumes = [v for v in servico.get("volumes", []) if not (isinstance(v, str) and v.startswith("./"))]
        if "volumes" in servico:
            servico["volumes"] = volumes
        # Só nesta máquina: o painel não tem login no modo local, então a porta não fica aberta para a rede.
        servico["ports"] = [f"127.0.0.1:{p}" if isinstance(p, str) and not re.match(r"\d+\.\d+\.\d+\.\d+:", p) else p for p in servico.get("ports", [])] or None
        if servico["ports"] is None:
            del servico["ports"]
        servicos[nome] = servico
    doc["services"] = servicos
    doc = _trocar_versao(doc, tag)
    imagens = sorted({s["image"] for s in doc["services"].values()})
    sobra = [i for i in imagens if "${" in i or i.endswith(":latest")]
    if sobra:
        raise ValueError(f"imagem sem versão fixa: {sobra}")
    return doc


def texto(tag: str) -> str:
    doc = gerar(tag)
    return CABECALHO.format(tag=tag) + "\n" + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120)


def manifesto(tag: str) -> dict:
    doc = gerar(tag)
    worker = doc["services"]["worker"]["image"]
    return {
        "project": doc["name"],
        "compose": "setup/compose.yml",
        "images": sorted({s["image"] for s in doc["services"].values()}),
        "secrets": SEGREDOS,
        "port": {"variable": "VVBUILDER_PORT", "default": 8090},
        "socketGroup": {"variable": "DOCKER_GID", "image": worker},
    }


def main(argv: list[str]) -> int:
    args = [a for a in argv if not a.startswith("--")]
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    if "--manifesto" in argv:
        print(json.dumps(manifesto(args[0]), indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(texto(args[0]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

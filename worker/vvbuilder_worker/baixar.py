"""Os downloads de um item de preparo, feitos pelo worker com o sha256 fixo, para a compilação rodar sem rede.

O preparo roda num contêiner sem rede (preparo.py). Uma build que baixa dependências de sha fixo (tarballs do GitHub, um
pacote do PyPI) declara os arquivos no item, e o worker os baixa antes, confere o sha256 e monta a pasta só leitura em
/baixados (VVBUILDER_BAIXADOS):

    "preparar": [{"nome": "recomp", "command": ["python3", "tools/recomp.py", "--offline"],
                  "baixar": [{"url": "https://codeload.github.com/o/r/tar.gz/<sha>", "sha256": "<64 hex>", "nome": "r.tar.gz"}]}]

O conteúdo é o que o sha256 diz, venha de onde vier: o arquivo que não confere não entra e o item falha. Os arquivos
ficam em <WORKER_DATA>/preparo/<repo>/baixados/<sha256> (baixa uma vez por máquina) e a pasta do item tem o nome pedido.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import urllib.request
from typing import Callable

MAX_BYTES = 2 * 1024 ** 3
SANDBOX_DIR = "/baixados"
NOME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,119}$")
SHA = re.compile(r"^[0-9a-f]{64}$")


def validar(lista, onde: str) -> str | None:
    """O erro do campo baixar, ou None."""
    if not isinstance(lista, list) or len(lista) > 30:
        return f"{onde}.baixar deve ser uma lista de até 30 arquivos"
    nomes = set()
    for i, a in enumerate(lista):
        if not isinstance(a, dict) or set(a) - {"url", "sha256", "nome"}:
            return f"{onde}.baixar[{i}]: {{url, sha256, nome}}"
        if not str(a.get("url") or "").startswith("https://"):
            return f"{onde}.baixar[{i}].url deve ser https://"
        if not SHA.match(str(a.get("sha256") or "")):
            return f"{onde}.baixar[{i}].sha256: 64 caracteres hexadecimais, em minúsculas"
        if not NOME.match(str(a.get("nome") or "")) or a["nome"] in nomes:
            return f"{onde}.baixar[{i}].nome: um nome de arquivo único, sem barra"
        nomes.add(a["nome"])
    return None


def _baixar(url: str, destino: str, sha: str) -> str | None:
    h, n, tmp = hashlib.sha256(), 0, destino + ".parcial"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "vvbuilder-preparo"}), timeout=120) as r, \
                open(tmp, "wb") as f:
            while bloco := r.read(1 << 20):
                n += len(bloco)
                if n > MAX_BYTES:
                    return f"{url}: maior que {MAX_BYTES >> 30} GB"
                h.update(bloco)
                f.write(bloco)
    except OSError as e:
        return f"{url}: {e}"
    finally:
        if h.hexdigest() != sha and os.path.exists(tmp):
            os.remove(tmp)
    if h.hexdigest() != sha:
        return f"{url}: sha256 {h.hexdigest()}, esperado {sha}"
    os.replace(tmp, destino)
    return None


def garantir(base: str, item: str, lista: list[dict], log: Callable[[str], None],
             baixar: Callable[[str, str, str], str | None] = _baixar) -> str | None:
    """Monta <base>/baixados/item-<item>/ com os arquivos pedidos (baixando o que falta). Devolve o erro, ou None."""
    loja = os.path.join(base, "baixados")
    pasta = os.path.join(loja, f"item-{item}")
    os.makedirs(loja, exist_ok=True)
    shutil.rmtree(pasta, ignore_errors=True)
    os.makedirs(pasta)
    for a in lista:
        arquivo = os.path.join(loja, a["sha256"])
        if not os.path.exists(arquivo):
            log(f"[preparo] {item}: baixando {a['nome']} ({a['url'][:200]})")
            if erro := baixar(a["url"], arquivo, a["sha256"]):
                return erro
        os.link(arquivo, os.path.join(pasta, a["nome"]))
    return None

"""O que uma extensão acrescenta ao worker, sem que o motor a importe (o par de app/extensoes.py no orquestrador).

Há dois tipos. As de dentro (DE_DENTRO): o oráculo de projeto (ext_oraculo.py) e a do VVCloud (ext_vvcloud.py),
importadas quando estão na imagem. A de um kit
(kits.py): o kit que traz código do worker (uma ferramenta como a de engenharia reversa, por exemplo) declara o pacote
no kit.json, e a imagem com o kit o guarda em /opt/vvbuilder-kits/<id>/<python>:

    "extensao": {"python": "python", "modulo": "vvbuilder_kit_ps1"}

carregar() importa as duas uma vez. Ao ser importada, a extensão se registra aqui; o motor só chama o que alguém
registrou:

    passos[nome]                     um passo novo: (task, log) -> resultado (release, deploy... do VVCloud)
    catalogo[nome]                   um servidor MCP no catálogo (mcps.py), no mesmo formato dele
    secoes[chave]                    uma chave do vvbuilder.json: validar(valor, arquivo) devolve o valor limpo ou levanta
                                     ValueError; o valor vai no preparo do passo (preparo.py), em "extras"
    rotas[prefixo]                   rota do portão (gateway.py) /<prefixo>/<token do job>/<rota>: atender(job, rota,
                                     corpo, metodo) -> (status, dict), com o token já conferido
    ambiente[variavel]               variável do sandbox com a URL do portão daquele prefixo, com o token do job
    antes_do_passo                   (task, inner, log) -> True quando ligou algo que muda os MCPs do passo
    mcps_do_passo                    (task) -> {nome: servidor} postos no passo
    depois_do_passo                  (task, inner, result, log) -> result
    ao_esquecer, ao_recolher, estados   o job saiu; o heartbeat (rodando, drenando); o estado para a carga
    servico_config, servico_modulos, servico_rotas, servico_versao
                                     o que a extensão põe no serviço do projeto (servico_projeto.py)

Kit cuja extensão não abre fica de fora, com o aviso no log e em `avisos`; o worker segue sem ele.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import sys
import threading
from typing import Any, Callable

DE_DENTRO = ("vvbuilder_worker.ext_oraculo", "vvbuilder_worker.ext_vvcloud")

Log = Callable[[str], None]
passos: dict[str, Callable[[dict, Log], Any]] = {}
catalogo: dict[str, dict] = {}
secoes: dict[str, Callable[[Any, str], Any]] = {}
rotas: dict[str, Callable[[int, str, bytes, str], tuple[int, dict]]] = {}
ambiente: dict[str, str] = {}
antes_do_passo: list[Callable[[dict, dict, Log], bool]] = []
mcps_do_passo: list[Callable[[dict], dict]] = []
depois_do_passo: list[Callable[[dict, dict, Any, Log], Any]] = []
ao_esquecer: list[Callable[[int], None]] = []
ao_recolher: list[Callable[..., Any]] = []
estados: dict[str, Callable[[], dict]] = {}
servico_config: dict[str, Callable[[dict], Any]] = {}
# (módulo, pasta para o PYTHONPATH do contêiner ou None quando está no pacote do worker)
servico_modulos: list[tuple[str, str | None]] = []
servico_rotas: dict[str, dict] = {}
servico_versao: list[Callable[[dict, str], Any]] = []
# A pasta do pacote do kit que está sendo importado: a extensão dele a passa em servico_modulos.
importando: str | None = None
carregadas: list[str] = []
avisos: list[str] = []
_tentou = False
_trava = threading.RLock()  # reentrante: a extensão que, ao ser importada, consulta o registro

_MODULO = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_PASTA = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def _dos_kits(pasta: str) -> list[tuple[str, str, str]]:
    """(id do kit, pasta do pacote, módulo) de cada kit da imagem que declara extensão."""
    from . import kits
    out = []
    for kit in kits.carregar(pasta):
        try:
            with open(os.path.join(pasta, kit["id"], "kit.json"), encoding="utf-8") as f:
                ext = (json.load(f) or {}).get("extensao")
        except (OSError, ValueError, AttributeError):
            continue
        if not isinstance(ext, dict):
            continue
        py, mod = str(ext.get("python") or "python"), str(ext.get("modulo") or "")
        if _PASTA.match(py) and _MODULO.match(mod):
            out.append((kit["id"], os.path.join(pasta, kit["id"], py), mod))
    return out


def carregar(pasta_kits: str | None = None) -> dict[str, Callable[[dict, Log], Any]]:
    """Importa as extensões de dentro e as dos kits uma vez e devolve os passos registrados."""
    global _tentou
    with _trava:
        if not _tentou:
            _tentou = True
            _importar(pasta_kits)
    return passos


def _importar(pasta_kits: str | None) -> None:
    for nome in DE_DENTRO:
        try:
            importlib.import_module(nome)
        except ModuleNotFoundError as e:
            if e.name != nome:
                raise
        else:
            carregadas.append(nome.rsplit(".", 1)[-1])
    from . import kits
    for kit, caminho, nome in _dos_kits(pasta_kits or kits.PASTA):
        if caminho not in sys.path:
            sys.path.insert(0, caminho)
        global importando
        importando = caminho
        try:
            importlib.import_module(nome)
        except Exception as e:  # noqa: BLE001 - um kit quebrado não derruba o worker
            avisos.append(f"kit {kit}: a extensão {nome} não abriu ({e})")
            print(f"[extensoes] kit {kit}: a extensão {nome} não abriu ({e})", flush=True)
        else:
            carregadas.append(nome)
        finally:
            importando = None


def rotas_do_portao() -> dict:
    carregar()
    return rotas


def ambiente_do_portao() -> dict:
    carregar()
    return ambiente


def no_antes_do_passo(task: dict, inner: dict, log: Log) -> bool:
    carregar()
    mudou = False
    for f in antes_do_passo:
        try:
            mudou = bool(f(task, inner, log)) or mudou
        except Exception as e:  # noqa: BLE001 - a extensão nunca derruba o passo
            log(f"[extensoes] antes do passo: {e}")
    return mudou


def no_passo_mcps(task: dict) -> dict[str, dict]:
    carregar()
    out: dict[str, dict] = {}
    for f in mcps_do_passo:
        try:
            for k, v in (f(task) or {}).items():
                out.setdefault(k, v)
        except Exception as e:  # noqa: BLE001
            print(f"[extensoes] MCPs do passo: {e}", flush=True)
    return out


def no_depois_do_passo(task: dict, inner: dict, result: Any, log: Log) -> Any:
    carregar()
    for f in depois_do_passo:
        try:
            result = f(task, inner, result, log)
        except Exception as e:  # noqa: BLE001
            log(f"[extensoes] depois do passo: {e}")
    return result


def no_esquecer(job_id: int) -> None:
    carregar()
    for f in ao_esquecer:
        try:
            f(job_id)
        except Exception:  # noqa: BLE001
            pass


def no_recolher(rodando: bool = True, drenando: bool = False) -> None:
    carregar()
    for f in ao_recolher:
        try:
            f(rodando=rodando, drenando=drenando)
        except Exception:  # noqa: BLE001
            pass


def no_estado() -> dict:
    carregar()
    out: dict = {}
    for nome, f in estados.items():
        try:
            out[nome] = f()
        except Exception as e:  # noqa: BLE001
            out[nome] = {"erro": str(e)}
    return out

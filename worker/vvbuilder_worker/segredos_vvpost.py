"""Segredos dos cenários pelo Secret Engine do VVPost da mesma máquina (modo local, sem o broker do Enterprise).

O VVPost aberto na máquina serve o cofre local do workspace pela API do HashiCorp Vault (KV v2) na porta 4460. Com
`containers` ligado no `.vvpost/secrets-engine.json`, ele aceita também o contêiner do worker, por
`host.docker.internal`, só para leitura e só com o token que ele grava em `.vvpost/secrets-engine.token`. O worker lê
dali, antes do `vvpost run`, os segredos que o ambiente dos cenários pede (`__REQUIRED_SECRET__`) e que a rodada não
gerou. O valor vai só para o arquivo de segredos do `vvpost run` (apagado no fim) e nunca para o log.

Configuração do worker: só `VVPOST_SECRETS_ENGINE_TOKEN` (sem ele, nada muda). O endereço é o do engine na porta padrão,
visto do contêiner; `ENDERECO` troca nos testes.
"""

from __future__ import annotations

import glob
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

ENDERECO = "http://host.docker.internal:4460"
PEDIDO = "__REQUIRED_SECRET__"
_NOME = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")
# Uma variável do .obk: "    NOME type=... value=__REQUIRED_SECRET__ ...".
_OBK = re.compile(r"^\s+([A-Za-z_][A-Za-z0-9_.-]*)\s.*\bvalue=" + PEDIDO + r"(\s|$)")
_AMBIENTE_OBK = re.compile(r"^environment\s+(\S+)")


def configurado() -> bool:
    return bool(os.environ.get("VVPOST_SECRETS_ENGINE_TOKEN", "").strip())


def pedidos(ws: str, env_id: str) -> list[str]:
    """Os nomes que o ambiente `env_id` do workspace marca como segredo (valor `__REQUIRED_SECRET__`), nos dois formatos."""
    nomes: set[str] = set()
    for path in glob.glob(os.path.join(ws, "environments", "*.env.json")):
        try:
            data = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("id") != env_id:
            continue
        for nome, var in (data.get("variables") or {}).items():
            if isinstance(var, dict) and var.get("value") == PEDIDO:
                nomes.add(nome)
    for path in glob.glob(os.path.join(ws, "environments", "*.env.obk")):
        try:
            linhas = open(path, encoding="utf-8").read().splitlines()
        except OSError:
            continue
        ambiente = next((m.group(1) for l in linhas if (m := _AMBIENTE_OBK.match(l))), None)
        if ambiente != env_id:
            continue
        nomes.update(m.group(1) for l in linhas if (m := _OBK.match(l)))
    return sorted(n for n in nomes if _NOME.match(n))


def _ler(base: str, token: str, nome: str, timeout: float) -> str | None:
    req = urllib.request.Request(f"{base}/v1/secret/data/{urllib.parse.quote(nome, safe='')}",
                                 headers={"X-Vault-Token": token, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - URL da configuração do worker
            data = (json.load(r).get("data") or {}).get("data") or {}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise
    # Um valor de texto vira {"value": ...}; um objeto JSON guardado no cofre volta como o próprio objeto.
    if set(data) == {"value"} and isinstance(data["value"], str):
        return data["value"]
    return json.dumps(data, separators=(",", ":"))


def buscar(ws: str, env_id: str, log: Callable[[str], None], ja: list[str] | tuple[str, ...] = (), timeout: float = 5.0) -> dict[str, str]:
    """Os segredos que o ambiente `env_id` pede, menos os de `ja` (que a rodada gerou), lidos do VVPost. Sem o token,
    {}; um erro de rede também dá {} e não derruba o gate (o `vvpost doctor` mostra o que ficou sem valor)."""
    if not configurado():
        return {}
    faltam = [n for n in pedidos(ws, env_id) if n not in set(ja)]
    if not faltam:
        return {}
    base = ENDERECO.rstrip("/")
    token = os.environ["VVPOST_SECRETS_ENGINE_TOKEN"].strip()
    lidos: dict[str, str] = {}
    sem: list[str] = []
    for nome in faltam:
        try:
            valor = _ler(base, token, nome, timeout)
        except (OSError, ValueError) as e:
            code = getattr(e, "code", None)
            motivo = f"HTTP {code}" if code else type(e).__name__
            log(f"[segredos] o Secret Engine do VVPost em {base} não respondeu ({motivo}): os cenários seguem sem {', '.join(faltam)}")
            return {}
        if valor:
            lidos[nome] = valor
        else:
            sem.append(nome)
    log(f"[segredos] do VVPost: {', '.join(lidos) or 'nenhum'}" + (f"; sem valor no cofre: {', '.join(sem)}" if sem else ""))
    return lidos


def juntar(task: dict, ws: str, env_id: str, gerados: dict[str, str], mascara: set[str], log: Callable[[str], None]) -> dict[str, str]:
    """Os segredos do `vvpost run` do gate: os do VVPost por baixo e os que a rodada gerou por cima. No sandbox o worker
    já leu antes do passo (main.py, `_segredos_vvpost`), fora do alcance do agente; no modo processo, lê aqui. Os valores
    lidos entram na máscara do log da aplicação."""
    vindos = task.get("_segredos_vvpost")
    if vindos is None and not os.environ.get("VVBUILDER_INSIDE_SANDBOX"):
        vindos = buscar(ws, env_id, log, ja=[k for k, v in gerados.items() if v])
    if not vindos:
        return gerados
    mascara.update(v for v in vindos.values() if v)
    return {**vindos, **{k: v for k, v in gerados.items() if v}}

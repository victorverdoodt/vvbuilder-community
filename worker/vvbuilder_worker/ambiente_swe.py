"""O ambiente do projeto de uma instância do SWE-bench, para o agente rodar os testes (ambiente_mcp.py, pela rota
/ambiente do portão).

O sandbox do job não tem as dependências do projeto na versão certa (Django 3.0 com Python 3.6, SymPy, Astropy...). A
imagem da instância do harness oficial tem: o repositório em /testbed, no commit base, com o ambiente conda "testbed"
pronto. Cada chamada sobe um contêiner novo dessa imagem, sem rede, aplica o diff que o job tem agora (o mesmo de
swe.diff, a predição) e roda o comando. Nada do contêiner volta para a pasta do job: o agente muda o código na pasta,
e o ambiente só roda. Um contêiner por chamada, como o harness faz na nota: o que passa aqui passa lá.

O braço puro (benchmark_swe.PURO) é um job do worker como a esteira: a mesma rota e a mesma ferramenta nos dois braços.

O cliente MCP da CLI desiste de uma chamada em 60 s (o -32001 "Request timed out" do piloto, no teste do Django e no
primeiro pull da imagem). Por isso a rota espera até ESPERA_S: o comando que passa disso segue rodando, a resposta traz o
id dele, e a ferramenta aguardar_ambiente(id) espera mais ESPERA_S de cada vez, até o resultado.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time

from . import swe

NAMESPACE = "swebench"  # o do harness oficial no Docker Hub
TIMEOUT_MAX = 1800
SAIDA_MAX = 30_000
MEMORIA, CPUS = "4g", "2"
ESPERA_S = 45  # abaixo dos 60 s do cliente MCP
GUARDA_S = 2 * 3600  # o resultado que ninguém buscou sai depois disso
# id -> {"job", "inicio", "pronto" (Event), "out"}: os comandos que passaram da espera de uma chamada.
_execucoes: dict[str, dict] = {}
# job -> (instância, commit base), registrado no worker quando o passo do job é preparado (steps.prepare_for_sandbox).
_jobs: dict[int, tuple[str, str]] = {}
_puxando: dict[str, threading.Lock] = {}
_lock = threading.Lock()


def imagem(instancia: str) -> str:
    """O nome da imagem da instância no Docker Hub do harness (swebench TestSpec.instance_image_key com namespace)."""
    return f"{NAMESPACE}/sweb.eval.x86_64.{instancia.lower().replace('__', '_1776_')}:latest"


def registrar(job_id: int, instancia: str, base: str) -> None:
    with _lock:
        _jobs[int(job_id)] = (instancia, base)


def _garantir_imagem(img: str) -> None:
    with _lock:
        trava = _puxando.setdefault(img, threading.Lock())
    with trava:  # duas chamadas ao mesmo tempo puxam uma vez
        if subprocess.run(["docker", "image", "inspect", img], capture_output=True, timeout=60).returncode == 0:
            return
        r = subprocess.run(["docker", "pull", "-q", img], capture_output=True, text=True, timeout=3600)
        if r.returncode != 0:
            raise RuntimeError(f"a imagem do ambiente {img} não baixou: {r.stderr.strip()[-500:]}")


def _cortar(texto: str) -> str:
    if len(texto) <= SAIDA_MAX:
        return texto
    meio = len(texto) - SAIDA_MAX
    return texto[: SAIDA_MAX // 3] + f"\n[... {meio} caracteres do meio cortados ...]\n" + texto[-(2 * SAIDA_MAX // 3):]


def rodar_em(repo: str, base: str, instancia: str, comando: str, timeout: int = 600) -> dict:
    """O comando no ambiente da instância, com o diff de repo contra base aplicado em /testbed."""
    comando = (comando or "").strip()
    if not comando:
        return {"erro": "comando vazio"}
    timeout = max(10, min(int(timeout or 600), TIMEOUT_MAX))
    img = imagem(instancia)
    _garantir_imagem(img)
    patch = swe.diff(repo, base)
    nome = f"vvb-swe-{os.getpid()}-{threading.get_ident()}-{int(time.time() * 1000)}"
    # O diff entra pela entrada padrão; git apply e, se não aplicar, o patch com folga, como o harness.
    script = ("set -o pipefail; cd /testbed && cat > /tmp/vvb.diff && "
              "if [ -s /tmp/vvb.diff ]; then git apply --whitespace=nowarn /tmp/vvb.diff 2>/dev/null || patch --batch --fuzz=5 -p1 -i /tmp/vvb.diff >/dev/null "
              "|| { echo 'o diff do job não aplicou no /testbed'; exit 97; }; fi; "
              "source /opt/miniconda3/bin/activate && conda activate testbed && exec bash -c " + json.dumps(comando))
    cmd = ["docker", "run", "--rm", "-i", "--name", nome, "--network", "none", "--memory", MEMORIA, "--cpus", CPUS,
           "--pids-limit", "1024", img, "bash", "-lc", script]
    inicio = time.time()
    try:
        r = subprocess.run(cmd, input=patch, capture_output=True, text=True, timeout=timeout)
        code, saida = r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired as e:
        subprocess.run(["docker", "rm", "-f", nome], capture_output=True, timeout=60)
        code, saida = 124, ((e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")) + f"\n[passou de {timeout} s]"
    return {"codigo": code, "saida": _cortar(saida), "segundos": round(time.time() - inicio, 1), "diff_aplicado": bool(patch.strip())}


def _esperar(ident: str, espera: float) -> dict:
    e = _execucoes[ident]
    e["pronto"].wait(espera)
    if e["out"] is None:
        return {"pendente": ident, "segundos": round(time.time() - e["inicio"], 1)}
    _execucoes.pop(ident, None)
    return e["out"]


def _rodar(e: dict, args: tuple) -> None:
    try:
        e["out"] = rodar_em(*args)
    except Exception as ex:  # noqa: BLE001 - o agente lê o erro e segue
        e["out"] = {"erro": f"o ambiente falhou: {ex}"[:2000]}
    e["pronto"].set()


def atender(job_id: int, corpo: bytes, espera: float = ESPERA_S) -> tuple[int, dict]:
    """A rota /ambiente do portão: o job vem do token, a pasta e a instância do registro do worker. {"comando"} começa um
    comando; {"id"} espera mais pelo que passou da espera da chamada anterior."""
    alvo = _jobs.get(int(job_id))
    if alvo is None:
        return 404, {"erro": "este job não é uma instância do SWE-bench (sem ambiente do projeto)"}
    try:
        pedido = json.loads(corpo or b"{}")
    except ValueError:
        return 400, {"erro": "corpo inválido"}
    with _lock:
        for k in [k for k, e in _execucoes.items() if time.time() - e["inicio"] > GUARDA_S]:
            _execucoes.pop(k, None)
    if pedido.get("id"):
        e = _execucoes.get(str(pedido["id"]))
        if e is None or e["job"] != int(job_id):
            return 404, {"erro": f"execução {pedido['id']} desconhecida (já entregue ou de outro job)"}
        return 200, _esperar(str(pedido["id"]), espera)
    from . import steps
    repo = steps.workdir_path({"job": {"id": job_id}})
    if not os.path.isdir(repo):
        return 404, {"erro": "a pasta do job não está nesta máquina"}
    ident = f"amb-{int(job_id)}-{int(time.time() * 1000)}-{threading.get_ident() % 10000}"
    e = {"job": int(job_id), "inicio": time.time(), "pronto": threading.Event(), "out": None}
    with _lock:
        _execucoes[ident] = e
    args = (repo, alvo[1], alvo[0], str(pedido.get("comando") or ""), int(pedido.get("timeout") or 600))
    threading.Thread(target=_rodar, args=(e, args), daemon=True, name=ident).start()
    return 200, _esperar(ident, espera)

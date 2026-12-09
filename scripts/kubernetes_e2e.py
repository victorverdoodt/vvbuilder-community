"""O deploy no Kubernetes contra um cluster de verdade (o kind do CI): a troca da imagem pela API com o token da conta de
serviço e a CA do cluster, o rollout até pronto, o rollout que passa do prazo (imagem que não existe) e o 403 fora do
namespace do papel. O cluster já tem o scripts/kubernetes_e2e.yaml aplicado.

    K8S_SERVER=https://127.0.0.1:6443 K8S_TOKEN=... K8S_CA_FILE=ca.crt python scripts/kubernetes_e2e.py
"""

from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "orchestrator"))

from app import kubernetes  # noqa: E402

NS, DEP = "vvbuilder-e2e", "api"


def esperar(c: dict, quer: str, limite_s: float) -> str:
    fim = time.monotonic() + limite_s
    while True:
        estado, texto = kubernetes.rollout(kubernetes.ler(c, NS, DEP))
        print(f"  rollout: {estado} ({texto})", flush=True)
        if estado == quer:
            return texto
        if estado != "andando" or time.monotonic() > fim:
            raise SystemExit(f"esperava {quer}, veio {estado}: {texto}")
        time.sleep(3)


def main() -> None:
    with open(os.environ["K8S_CA_FILE"]) as f:
        c = {"server": os.environ["K8S_SERVER"], "token": os.environ["K8S_TOKEN"], "ca": f.read()}
    print("versão:", kubernetes.call(c, "GET", "/version").get("gitVersion"))
    esperar(c, "pronto", 120)

    nome, antes = kubernetes.trocar_imagem(c, NS, DEP, None, "registry.k8s.io/pause:3.10")
    print(f"contêiner {nome}: {antes} → registry.k8s.io/pause:3.10")
    assert antes == "registry.k8s.io/pause:3.9", antes
    esperar(c, "pronto", 120)
    assert kubernetes.imagem_atual(c, NS, DEP, "api") == "registry.k8s.io/pause:3.10"

    kubernetes.trocar_imagem(c, NS, DEP, "api", "registry.k8s.io/pause:nao-existe-vvbuilder")
    print("imagem que não existe: o rollout tem de passar do prazo (progressDeadlineSeconds 30)")
    esperar(c, "falhou", 150)
    d = kubernetes.ler(c, NS, DEP)
    assert int(d["status"].get("availableReplicas") or 0) >= 1, "as réplicas antigas deviam seguir no ar"

    try:
        kubernetes.trocar_imagem(c, "default", DEP, None, "x")
        raise SystemExit("o patch fora do namespace do papel devia ser recusado")
    except kubernetes.KubernetesError as e:
        assert e.status == 403, e
        print("fora do namespace:", e.status)
    print("ok: troca, rollout pronto, rollout vencido e 403")


if __name__ == "__main__":
    main()

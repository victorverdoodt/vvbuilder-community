#!/usr/bin/env python3
"""A nota do SWE-bench: exporta as predições da rodada (um arquivo por braço), roda o harness oficial (um contêiner
Docker por instância, FAIL_TO_PASS e PASS_TO_PASS) e devolve ao orquestrador o relatório de cada instância inteiro, com
o log do teste (POST /api/benchmarks/{id}/avaliacao). Patch vazio não vai ao harness: volta como não resolvido.

    pip install "swebench~=4.0"   (a 5 tirou o --cache_level do run_evaluation)
    SWE_CACHE=/mnt/e/vvbuilder-swebench python3 scripts/swebench/avaliar.py --rodada 12 [--workers 4] [--braco <nome>]

Disco: as predições, os logs e os relatórios ficam em SWE_CACHE (no PC, o disco E:). As imagens do harness ficam onde o
Docker guarda as dele: no Docker Desktop, Settings > Resources > Advanced > Disk image location (o E:). --cache env
mantém só as imagens de ambiente entre as instâncias e apaga a de cada instância depois da nota.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import comum  # noqa: E402

LOG_MAX = 2_000_000  # o mesmo teto do orquestrador (benchmark_swe.Avaliado.log)


def versao_harness() -> str:
    try:
        from importlib.metadata import version
        return f"swebench {version('swebench')}"
    except Exception:  # noqa: BLE001
        return "swebench"


def conferir_harness() -> None:
    """A 5.x do swebench mudou o run_evaluation (sem --cache_level): falha aqui, antes de rodar instância."""
    v = versao_harness().split()[-1]
    if v[:1].isdigit() and int(v.split(".")[0]) >= 5:
        sys.exit(f"swebench {v}: este script usa a 4.x (pip install \"swebench~=4.0\")")


def avaliar_braco(rodada: int, nome: str, preds: list[dict], a: argparse.Namespace) -> list[dict]:
    pasta = Path(a.pasta) / f"rodada-{rodada}"
    pasta.mkdir(parents=True, exist_ok=True)
    com_patch = [p for p in preds if (p["model_patch"] or "").strip()]
    out = [{"instance_id": p["instance_id"], "model_name_or_path": nome, "resolved": False, "erro": "patch vazio"}
           for p in preds if not (p["model_patch"] or "").strip()]
    if not com_patch:
        return out
    arq = pasta / f"{nome}.jsonl"
    arq.write_text("".join(json.dumps(p, ensure_ascii=False) + "\n" for p in com_patch))
    run_id = f"vvb{rodada}-{nome}"[:120]
    cmd = [sys.executable, "-m", "swebench.harness.run_evaluation", "--dataset_name", a.dataset, "--split", "test",
           "--predictions_path", str(arq), "--instance_ids", *[p["instance_id"] for p in com_patch],
           "--max_workers", str(a.workers), "--run_id", run_id, "--cache_level", a.cache, "--timeout", str(a.timeout)]
    print(f"== {nome}: {len(com_patch)} instância(s) no harness", flush=True)
    subprocess.run(cmd, cwd=pasta, check=False)
    logs = pasta / "logs" / "run_evaluation" / run_id / nome
    for p in com_patch:
        d = logs / p["instance_id"]
        rel = d / "report.json"
        log = (d / "test_output.txt").read_text(errors="replace")[-LOG_MAX:] if (d / "test_output.txt").exists() else None
        if not rel.exists():
            erro = (d / "run_instance.log").read_text(errors="replace")[-20000:] if (d / "run_instance.log").exists() else "sem relatório do harness"
            out.append({"instance_id": p["instance_id"], "model_name_or_path": nome, "resolved": False, "erro": erro, "log": log})
            continue
        r = json.loads(rel.read_text()).get(p["instance_id"]) or {}
        out.append({"instance_id": p["instance_id"], "model_name_or_path": nome, "resolved": bool(r.get("resolved")),
                    "patch_applied": r.get("patch_successfully_applied"), "tests_status": r.get("tests_status"), "log": log})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rodada", type=int, required=True)
    ap.add_argument("--braco", help="só este braço (o model_name_or_path das predições)")
    ap.add_argument("--dataset", default=comum.CONJUNTO_HF, help="o conjunto no harness (o Verified Mini tem o mesmo esquema do Verified)")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--cache", default="env", choices=("none", "base", "env", "instance"))
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--pasta", default=str(comum.CACHE / "harness"))
    ap.add_argument("--sem-envio", action="store_true")
    a = ap.parse_args()
    conferir_harness()
    por_braco: dict[str, list[dict]] = defaultdict(list)
    for p in comum.api("GET", f"/api/benchmarks/{a.rodada}/predicoes"):
        por_braco[p["model_name_or_path"]].append(p)
    if a.braco:
        por_braco = {a.braco: por_braco.get(a.braco, [])}
    harness = versao_harness()
    for nome, preds in sorted(por_braco.items()):
        avaliados = avaliar_braco(a.rodada, nome, preds, a)
        resolvidos = sum(1 for x in avaliados if x["resolved"])
        print(f"{nome}: {resolvidos}/{len(avaliados)} resolvida(s)", flush=True)
        if not a.sem_envio and avaliados:
            r = comum.api("POST", f"/api/benchmarks/{a.rodada}/avaliacao", {"harness": harness, "avaliados": avaliados}, timeout=600)
            if r.get("fora"):
                print(f"  sem combinação na rodada: {', '.join(r['fora'])}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

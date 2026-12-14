"""O catálogo das formas de entrar de cada CLI, como os workers informam (worker/vvbuilder_worker/autenticacao.py).

As CLIs são plugins do worker (worker/vvbuilder_worker/clis.py): o orquestrador não conhece nenhuma pelo nome. Cada
worker manda no heartbeat, em "autenticacao", o catálogo das CLIs que tem (os manifestos dos kits): por CLI, o rótulo,
se aceita várias contas de login e as formas (login, chave ou direta), com o que cada forma pede. O painel monta a tela
de contas com isto, e a validação da conta cadastrada (contas.py) confere a forma e os campos contra ele.
"""

from __future__ import annotations

from fastapi import APIRouter

from . import db

router = APIRouter()

# Um worker que não aparece há mais que isto sai do catálogo (a CLI dele pode ter sido tirada).
DIAS = 30


def catalogo(workers: list[dict] | None = None) -> dict[str, dict]:
    """Por CLI: o catálogo de formas (o do worker mais recente que a tem) e as máquinas em que ela está instalada e pronta."""
    if workers is None:
        workers = db.q(f"""SELECT name, info, last_seen, last_seen > now() - interval '60 seconds' AS online FROM workers
                           WHERE last_seen > now() - interval '{DIAS} days' ORDER BY last_seen DESC""")
    out: dict[str, dict] = {}
    for w in workers:
        info = w.get("info") or {}
        caps = {c.get("id"): c for c in info.get("capabilities") or [] if isinstance(c, dict)}
        for cid, cat in (info.get("autenticacao") or {}).items():
            if not isinstance(cat, dict):
                continue
            c = out.setdefault(cid, {**cat, "id": cid, "maquinas": []})
            cap = caps.get(cid) or {}
            c["maquinas"].append({"nome": w["name"], "online": bool(w.get("online")), "instalada": bool(cap.get("installed")),
                                  "pronta": bool(cap.get("installed") and cap.get("configured")), "contas": cap.get("contas") or []})
    return out


def metodo(cat: dict, cli: str | None, mid: str | None) -> dict | None:
    return next((m for m in (cat.get(cli or "") or {}).get("metodos") or [] if m.get("id") == mid), None)


def segredos_declarados(cat: dict | None = None) -> set[str]:
    """As variáveis secretas das formas de todas as CLIs: as que o cofre aceita com o escopo de uma conta."""
    try:
        cat = catalogo() if cat is None else cat
    except Exception:  # noqa: BLE001 - sem o banco, só as de agent_keys.VARS
        return set()
    return {s.get("var") for c in cat.values() for m in c.get("metodos") or [] for s in m.get("segredos") or [] if s.get("var")}


@router.get("/api/contas/metodos")
def listar() -> dict:
    """As CLIs dos workers, com as formas de entrar de cada uma, para o assistente de nova conta do painel."""
    return {"clis": catalogo()}

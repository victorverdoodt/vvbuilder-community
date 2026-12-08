"""Os modelos que a CLI instalada conhece, para o roteador do orquestrador só escolher um deles (agents.Agent.capability)."""

from __future__ import annotations

import re
import subprocess

# "provedor/modelo" numa linha de `opencode models`.
MODEL_LINE = re.compile(r"^[\w.-]+/[\w.:@/-]+$")


def opencode_models() -> list[str] | None:
    """Os modelos que este OpenCode conhece (`opencode models`): o roteador do orquestrador só escolhe um deles, porque
    o OpenCode recusa na hora o modelo que não conhece (job #180: deepseek/deepseek-reasoner caía em 4 s com
    "Unexpected server error"). None quando a lista não sai; aí o orquestrador confia no nome."""
    try:
        out = subprocess.run(["opencode", "models"], capture_output=True, text=True, timeout=60)
    except Exception:
        return None
    models = sorted({l.strip() for l in (out.stdout or "").splitlines() if MODEL_LINE.match(l.strip())})
    return models[:1000] if out.returncode == 0 and models else None

"""O compose passa as variáveis opcionais como ${VAR:-}, isto é, vazias. Todo módulo do orquestrador tem de importar
com todas elas vazias (o int('') de VVBUILDER_EVIDENCIA_REPETICOES derrubou o orquestrador do operador em loop)."""

import os
import pkgutil
import re
import subprocess
import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]
# O Compose que leva o serviço: o da nuvem; no community (sem ele), o local, que é o único.
COMPOSE = RAIZ / "docker-compose.yml" if (RAIZ / "docker-compose.yml").exists() else RAIZ / "docker-compose.local.yml"


def vazias() -> dict:
    texto = COMPOSE.read_text(encoding="utf-8")
    return {n: "" for n in re.findall(r"\$\{([A-Z0-9_]+):-\}", texto)}


class ImportaComVariaveisVazias(unittest.TestCase):
    def test_todos_os_modulos(self):
        nomes = sorted(m.name for m in pkgutil.iter_modules([str(RAIZ / "orchestrator" / "app")]))
        self.assertIn("graph", nomes)
        env = {**os.environ, **vazias()}
        self.assertIn("VVBUILDER_PROJETO_PARALELO_MAX", env)
        codigo = "import importlib\nfor n in %r:\n    importlib.import_module('app.' + n)\n" % nomes
        r = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ / "orchestrator", env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])


# Lidas pelo código mas não ajustáveis pelo .env: o instalador das máquinas, o sandbox ou os testes as definem (ou só aparecem
# num comentário). Toda outra VVBUILDER_* lida pelo orchestrator tem de estar no environment do serviço "orchestrator" do compose:
# o operador.env do vvinfra chega ao contêiner só por essa lista (o VVBUILDER_PASSOS_DA_MEMORIA ficou de fora e não valeu).
INTERNAS = {"VVBUILDER_ARCH", "VVBUILDER_IMAGE", "VVBUILDER_NAME", "VVBUILDER_NETWORK", "VVBUILDER_URL", "VVBUILDER_PAIRING", "VVBUILDER_SANDBOX_ATTACH", "VVBUILDER_SANDBOX_GATEWAY_HOST", "VVBUILDER_SANDBOX_IMAGE", "VVBUILDER_SANDBOX_VOLUME", "VVBUILDER_EXTERNAL_IMAGES", "VVBUILDER_PKI_DIR", "VVBUILDER_MTLS_PORT"}


def do_servico() -> str:
    texto = COMPOSE.read_text(encoding="utf-8")
    return re.split(r"\n  [a-z][\w-]*:\n", texto.split("\n  orchestrator:\n", 1)[1], maxsplit=1)[0]


def lidas() -> dict:
    achadas = {}
    for f in sorted((RAIZ / "orchestrator" / "app").glob("*.py")):
        for n in re.findall(r"VVBUILDER_[A-Z0-9_]+", f.read_text(encoding="utf-8")):
            achadas.setdefault(n, f.name)
    return achadas


class ComposeRepassa(unittest.TestCase):
    def test_toda_variavel_lida_chega_ao_conteiner(self):
        servico = set(re.findall(r"^      (VVBUILDER_[A-Z0-9_]+):", do_servico(), re.M))
        from app import config
        so_da_nuvem = {v.nome for v in config._TODAS if v.nuvem and not config.NUVEM}  # no community, nuvem.py não existe
        faltam = {n: f for n, f in lidas().items() if n not in servico and n not in INTERNAS and n not in so_da_nuvem}
        self.assertEqual(faltam, {}, "ponha no environment do orchestrator no docker-compose.yml (ou em INTERNAS)")

    def test_vazia_vale_o_padrao(self):
        # ${VAR:-} chega vazia: get("VAR", "padrão") daria "" em vez do padrão; o certo é get("VAR") or "padrão".
        do_compose = set(vazias())
        ruins = []
        for f in sorted((RAIZ / "orchestrator" / "app").glob("*.py")):
            for n in re.findall(r'environ\.get\("([A-Z0-9_]+)",\s*"[^"]+"\)', f.read_text(encoding="utf-8")):
                if n in do_compose:
                    ruins.append(f"{f.name}: {n}")
        self.assertEqual(ruins, [])


if __name__ == "__main__":
    unittest.main()

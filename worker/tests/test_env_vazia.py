"""O compose passa as variáveis opcionais como ${VAR:-}, isto é, vazias. Todo módulo do worker tem de importar
com todas elas vazias (como o int('') que derrubou o orquestrador do operador)."""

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
        nomes = sorted(m.name for m in pkgutil.iter_modules([str(RAIZ / "worker" / "vvbuilder_worker")]))
        self.assertIn("sandbox", nomes)
        env = {**os.environ, **vazias()}
        self.assertIn("VVBUILDER_SANDBOX_LIMITES", env)
        codigo = "import importlib\nfor n in %r:\n    importlib.import_module('vvbuilder_worker.' + n)\n" % nomes
        r = subprocess.run([sys.executable, "-c", codigo], cwd=RAIZ / "worker", env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])


# Lidas pelo código mas não ajustáveis pelo .env: o instalador das máquinas, o sandbox ou os testes as definem (ou só aparecem
# num comentário). Toda outra VVBUILDER_* lida pelo worker tem de estar no environment do serviço "worker" do compose:
# o operador.env do vvinfra chega ao contêiner só por essa lista (o VVBUILDER_PASSOS_DA_MEMORIA ficou de fora e não valeu).
INTERNAS = {"VVBUILDER_ARCH", "VVBUILDER_BAIXADOS", "VVBUILDER_BUILD_CACHE", "VVBUILDER_CADERNO", "VVBUILDER_CONFIG_CLI", "VVBUILDER_ENTRADA", "VVBUILDER_GATEWAY_BASE", "VVBUILDER_GATEWAY_ORIGINS", "VVBUILDER_GATEWAY_PORT", "VVBUILDER_IN", "VVBUILDER_OUT", "VVBUILDER_INSIDE_SANDBOX", "VVBUILDER_ORACULO_URL", "VVBUILDER_PAIRING", "VVBUILDER_PREPARO", "VVBUILDER_PREPARO_SAIDA", "VVBUILDER_SAMPLES", "VVBUILDER_SANDBOX_DATA_HOST", "VVBUILDER_TENANT_PONTE_PORT", "VVBUILDER_URL", "VVBUILDER_VAGAS", "VVBUILDER_VISAO_RAIZ", "VVBUILDER_VISAO_URL", "VVBUILDER_CODIGO_RAIZ", "VVBUILDER_CODIGO_URL", "VVBUILDER_WEB_URL", "VVBUILDER_AMBIENTE_URL", "VVBUILDER_VERIFICAR_RAIZ", "VVBUILDER_KIT_RAIZ", "VVBUILDER_KIT_REGRA", "VVBUILDER_MCP_PRAZOS", "VVBUILDER_NAVEGADOR_RAIZ", "VVBUILDER_WORKER_IMAGE", "VVBUILDER_ARQUIVOS_DO_GERENTE", "VVBUILDER_REVISOR_PASSADAS", "VVBUILDER_MIDIA_RAIZ", "VVBUILDER_AUDIO_RAIZ", "VVBUILDER_AUDIO_URL", "VVBUILDER_CANAL_URL", "VVBUILDER_RELAY_URL", "VVBUILDER_CANAL_RAIZ", "VVBUILDER_WORKSPACE"}


def do_servico() -> str:
    texto = COMPOSE.read_text(encoding="utf-8")
    return re.split(r"\n  [a-z][\w-]*:\n", texto.split("\n  worker:\n", 1)[1], maxsplit=1)[0]


def lidas() -> dict:
    achadas = {}
    for f in sorted((RAIZ / "worker" / "vvbuilder_worker").glob("*.py")):
        for n in re.findall(r"VVBUILDER_[A-Z0-9_]+", f.read_text(encoding="utf-8")):
            achadas.setdefault(n, f.name)
    return achadas


class ComposeRepassa(unittest.TestCase):
    def test_toda_variavel_lida_chega_ao_conteiner(self):
        servico = set(re.findall(r"^      (VVBUILDER_[A-Z0-9_]+):", do_servico(), re.M))
        faltam = {n: f for n, f in lidas().items() if n not in servico and n not in INTERNAS}
        self.assertEqual(faltam, {}, "ponha no environment do worker no docker-compose.yml (ou em INTERNAS)")

    def test_vazia_vale_o_padrao(self):
        # ${VAR:-} chega vazia: get("VAR", "padrão") daria "" em vez do padrão; o certo é get("VAR") or "padrão".
        do_compose = set(vazias())
        ruins = []
        for f in sorted((RAIZ / "worker" / "vvbuilder_worker").glob("*.py")):
            for n in re.findall(r'environ\.get\("([A-Z0-9_]+)",\s*"[^"]+"\)', f.read_text(encoding="utf-8")):
                if n in do_compose:
                    ruins.append(f"{f.name}: {n}")
        self.assertEqual(ruins, [])


if __name__ == "__main__":
    unittest.main()

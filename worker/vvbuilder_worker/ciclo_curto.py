"""O ciclo curto do Fixer: o {{ciclo_curto}} do fix.md vira os testes ligados ao que ele corrige, para ele repetir só
esses enquanto corrige e rodar a suíte inteira uma vez no fim (os gates rodam tudo de novo depois dele).

O caso é o DW3: cada rodada do Fixer rodava a suíte inteira (com o emulador) a cada tentativa, e a rodada levava de 12 a
39 min. Os testes ligados são os grupos de `test.grupos` do vvbuilder.json (manifest.py) cujo `depende` casa com um
arquivo citado nas falhas (o achado do Revisor, a linha do pytest); sem nenhum citado, com um arquivo do diff do item.
Sem grupos, o bloco cita os arquivos de teste das falhas.
"""

from __future__ import annotations

import fnmatch
import re
import shlex
from typing import Callable

MARK = "{{ciclo_curto}}"
MAX_GRUPOS = 6
# Um caminho relativo com extensão (src/m2/clone.c, tests/test_m2.py:41), sem URL nem caminho absoluto.
CAMINHO = re.compile(r"(?<![\w/.:-])((?:[\w.-]+/)*[\w-][\w.-]*\.[A-Za-z0-9]{1,6})(?=[:\s,;)'\"`]|$)")
TESTE = re.compile(r"(^|/)(tests?|spec|__tests__)/|(^|/)test_[^/]*$|_test\.[^/]+$|\.(test|spec)\.[^/]+$")


def citados(texto: str) -> list[str]:
    """Os caminhos de arquivo citados no texto das falhas, na ordem, sem repetir."""
    return list(dict.fromkeys(m.group(1) for m in CAMINHO.finditer(texto or "") if "://" not in m.group(1)))


def afetados(grupos: list[dict], arquivos: list[str]) -> list[dict]:
    return [g for g in grupos if any(fnmatch.fnmatchcase(a, d) for a in arquivos for d in g.get("depende") or [])]


def _comando(g: dict) -> str:
    step = g["step"]
    texto = " ".join(shlex.quote(c) for c in step.command)
    # As variáveis com {{...}} (a porta, o Postgres dos gates) não existem fora dos gates: o Fixer sobe o que precisar.
    env = [k for k, v in (step.env or {}).items() if "{{" in v]
    return texto + (f" (precisa de {', '.join(env)}, que os gates preenchem)" if env else "")


def bloco(repo: str, failures: str, diff: list[str], grupos: list[dict]) -> str:
    """O texto do ciclo curto para o prompt do Fixer."""
    nas_falhas = citados(failures)
    escolhidos = afetados(grupos, nas_falhas) or afetados(grupos, diff)
    regra = ("Enquanto corrige, rode só os testes ligados ao que você corrige; a suíte inteira, uma vez, no fim, antes de "
             "terminar. Os gates rodam tudo de novo depois de você.")
    if escolhidos:
        linhas = "\n".join(f"- {g['nome']}: `{_comando(g)}`" for g in escolhidos[:MAX_GRUPOS])
        resto = len(grupos) - len(escolhidos[:MAX_GRUPOS])
        return (f"{regra}\n\nOs grupos de teste (test.grupos do vvbuilder.json) ligados aos arquivos "
                f"{'das falhas' if afetados(grupos, nas_falhas) else 'que o item mudou'}:\n{linhas}"
                + (f"\n(Os outros {resto} grupo(s) ficam para a rodada inteira do fim.)" if resto > 0 else ""))
    testes = [a for a in nas_falhas if TESTE.search(a)]
    if testes:
        return (f"{regra}\n\nOs arquivos de teste citados nas falhas: {', '.join(testes[:10])}. Rode só eles (e, no "
                "pytest, `-k` com o nome do teste que falhou) até passarem.")
    return f"{regra} Comece pelos testes dos arquivos citados nas falhas e dos que o item mudou."


def com_ciclo_curto(prompt: str, repo: str, failures: str, git: Callable[..., str], grupos: Callable[[], list[dict]]) -> str:
    if MARK not in prompt:
        return prompt
    try:
        diff = [a for a in git(["diff", "--cached", "--name-only", "HEAD"], repo).splitlines() if a.strip()]
    except RuntimeError:
        diff = []
    try:
        gs = grupos()
    except Exception:  # noqa: BLE001 - o vvbuilder.json inválido aparece nos gates; aqui só fica sem os grupos
        gs = []
    return prompt.replace(MARK, bloco(repo, failures, diff, gs))

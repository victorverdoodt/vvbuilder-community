"""A falha de um gate que é do ambiente, não do código do job: o passo para com "infraestrutura: ..." e o Fixer não roda.

Três famílias: o worker (pasta só leitura, navegador que não instala, disco cheio), a imagem do worker quebrada (shebang
em CRLF, binário que falta) e o ambiente dos cenários do contrato (o ambiente que não existe no workspace, a conexão
recusada numa porta que não é a da aplicação do job, a URL que não resolve). Esta última veio do teste de aceite da
central (14/12): o Fixer gastou uns US$ 11 em rodadas que não tinham o que corrigir no código.
"""

from __future__ import annotations

import os
import re
import subprocess
from typing import Any

# O gate falhou por causa do ambiente do worker, não do código do job: pasta só leitura, navegador do Playwright que não
# instala ou não existe, disco cheio. O Fixer não tem o que corrigir no repositório (job #184 gastou duas correções
# com "EROFS: read-only file system, mkdir '/opt/pw-browsers/__dirlock'").
INFRA = re.compile(r"\bEROFS\b|read-only file system|Failed to install browsers|Executable doesn't exist at|"
                   r"\bENOSPC\b|no space left on device", re.I)


class InfraFailed(RuntimeError):
    """O passo para com "infraestrutura: ...": o job falha (retomável no painel) em vez de chamar o Fixer."""


# A imagem do worker quebrada (DW3, 05/11: a imagem construída no Windows saiu com CRLF, e os gates-10 do 421 caíram com
# "/usr/bin/env: 'python3\r'" e sem /usr/local/bin/pcsx-redux; o Fixer não mudou nada e o fix_exige_diff mandou replanejar).
# Só conta quando o repositório não explica: nenhum arquivo versionado com shebang em CRLF, nenhum caminho da imagem no repo.
CRLF_SHEBANG = re.compile(r"/usr/bin/env: '?[\w.+-]+\r'?|bad interpreter: [^\n]*\r|\^M: bad interpreter")
BINARIO_DA_IMAGEM = re.compile(r"No such file or directory:? '?(/usr/(?:local/)?(?:s?bin|lib)/[\w.+/-]+|/opt/[\w.+/-]+)")


def _crlf_no_repo(repo: str | None) -> bool:
    """Algum arquivo do repositório (versionado ou novo) começa com shebang em CRLF: o erro é do código, não da imagem."""
    if not repo:
        return False
    try:
        r = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=repo,
                           capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return True  # sem conferir, fica com o Fixer, como antes
    if r.returncode != 0:
        return True
    for nome in r.stdout.decode("utf-8", "replace").split("\0"):
        try:
            with open(os.path.join(repo, nome), "rb") as f:
                inicio = f.read(300)
        except OSError:
            continue
        if inicio.startswith(b"#!") and inicio.split(b"\n", 1)[0].endswith(b"\r"):
            return True
    return False


def imagem_quebrada(line: str, repo: str | None) -> bool:
    """A linha mostra a imagem do worker quebrada: shebang em CRLF que o repositório não tem, ou um binário da imagem
    (/usr/local/bin, /opt...) que falta."""
    if CRLF_SHEBANG.search(line):
        return not _crlf_no_repo(repo)
    return bool(BINARIO_DA_IMAGEM.search(line))


def infra_failure(gates: dict[str, Any], repo: str | None = None) -> str | None:
    """O gate que falhou pelo ambiente e a linha que mostra isso, ou None."""
    for name, g in gates.items():
        if g.get("ok"):
            continue
        # Por "\n", não splitlines: o "\r" do shebang em CRLF faz parte da linha que mostra a imagem quebrada.
        for line in reversed(str(g.get("output") or "").split("\n")):
            if INFRA.search(line) or imagem_quebrada(line, repo) or (name == "contract_run" and ambiente_dos_cenarios(line, g.get("porta"))):
                return f"{name}: {line.strip()[:300]!r}" if "\r" in line else f"{name}: {line.strip()[:300]}"
    return None


# O ambiente dos cenários do contrato (o `vvpost run` do Gate 3), nas duas línguas do CLI.
AMBIENTE_INEXISTENTE = re.compile(r"\b(?:environment|ambiente) \"?[\w.-]+\"? (?:doesn't exist|does not exist|não existe)", re.I)
URL_INVALIDA = re.compile(r"\bINVALID_URL\b|URL inválida|Invalid URL", re.I)
RECUSADA = re.compile(r"ECONNREFUSED|CONNECTION_REFUSED|conexão recusada|connection refused", re.I)
_PORTA = re.compile(r"(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[?::1\]?|host\.docker\.internal)[:\]](\d{2,5})\b")


def ambiente_dos_cenarios(line: str, porta: Any = None) -> bool:
    """A linha mostra que os cenários não alcançaram a aplicação por causa do ambiente: o ambiente não existe, a URL não
    resolve ({{VAR}} sem valor) ou a conexão foi recusada numa porta local que não é a da aplicação do job (a porta fixa do
    ambiente). A recusa na porta da aplicação é dela (caiu, não subiu a rota): fica com o Fixer."""
    if AMBIENTE_INEXISTENTE.search(line) or URL_INVALIDA.search(line):
        return True
    if not RECUSADA.search(line):
        return False
    portas = {int(p) for p in _PORTA.findall(line)}
    return bool(portas) and isinstance(porta, int) and porta not in portas

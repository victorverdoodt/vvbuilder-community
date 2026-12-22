"""Build e execução do código do cliente na prévia por Compose e no teste do Dockerfile, fora do kernel do host.

O worker fala com o Docker da máquina, mas nada do código do cliente roda nele direto:

- o build (os RUN do Dockerfile) acontece num BuildKit descartável, um contêiner por build com o runtime isolado
  (runsc, o gVisor, ou o de VVBUILDER_SANDBOX_RUNTIME quando ele não é o runc). As capabilities dele são as do
  kernel do sandbox, não as do host; sem rede, sem montagem do host, com limite de memória, CPU e processos, removido ao fim;
- as imagens base vêm do Docker da máquina (pull fora do build) e entram no BuildKit como contexto nomeado; o RUN segue
  sem rede, a menos que a imagem do worker tenha /etc/vvbuilder/allow-build-network;
- a imagem pronta volta ao Docker da máquina só como dado (docker load), e todo contêiner da prévia (a aplicação, os
  auxiliares e o proxy) roda com o mesmo runtime.

Sem o runtime registrado no Docker da máquina, a prévia e o teste do Dockerfile falham com o aviso (nunca caem no runc
calados). O arquivo /etc/vvbuilder/preview-on-host na imagem do worker volta ao comportamento antigo (build no Docker
da máquina e contêineres no runtime padrão), só para quem roda o próprio código, como no Docker Desktop sem gVisor.
"""
import json
import os
import re
import subprocess
import time
import uuid
from pathlib import Path

# O runtime isolado do sandbox dos jobs, quando ele tem um (kata, por exemplo); sem ele, o gVisor.
_DO_SANDBOX = os.environ.get("VVBUILDER_SANDBOX_RUNTIME", "").strip()
RUNTIME = _DO_SANDBOX if _DO_SANDBOX not in ("", "runc") else "runsc"
# Só para quem roda o próprio código num Docker sem gVisor: a imagem do worker (ou a montagem do plugin) com este
# arquivo volta ao build no Docker da máquina e aos contêineres no runtime padrão, como /etc/vvbuilder/allow-build-network.
NO_HOST = Path("/etc/vvbuilder/preview-on-host")
# O BuildKit fixado pelo digest: o worker confia nele, não no código que ele constrói.
BUILDKIT = "moby/buildkit:v0.26.3@sha256:5601811fde88bb9e8a577bfe804af82bccb712e1cd07ff94663bded5e628cf75"
LABEL = "vvbuilder.build"
BUILD_TIMEOUT_S = 300
REDE_NO_BUILD = Path("/etc/vvbuilder/allow-build-network")
_IMAGEM = re.compile(r"[a-z0-9][a-z0-9._/-]{0,200}(:[A-Za-z0-9_.-]{1,128})?(@sha256:[a-f0-9]{64})?")


def docker(*args, cwd=None, timeout=30):
    out = subprocess.run(["docker", *args], cwd=cwd, timeout=timeout, check=True,
                         stderr=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    return out.stdout.strip()


def isolado():
    return not NO_HOST.is_file()


def runtime_args():
    """O --runtime de todo contêiner que roda código do cliente (vazio no modo host)."""
    return ["--runtime=" + RUNTIME] if isolado() else []


def exigir():
    """Confere que o Docker da máquina tem o runtime isolado. Nunca cai no runc sem avisar."""
    if not isolado():
        return
    try:
        runtimes = json.loads(docker("info", "--format", "{{json .Runtimes}}") or "{}")
    except (ValueError, TypeError):
        runtimes = {}
    if RUNTIME not in runtimes:
        raise ValueError(f"O Docker desta máquina não tem o runtime {RUNTIME}. A prévia e o teste do Dockerfile rodam o "
                         "código do projeto isolados no gVisor: instale o runsc no Docker da máquina (runsc install) ou, "
                         "só para código próprio, crie /etc/vvbuilder/preview-on-host na imagem do worker.")


def _linhas(texto):
    """As instruções do Dockerfile, com as continuações de linha juntas e sem comentários."""
    atual = ""
    for linha in texto.splitlines():
        if not atual and linha.lstrip().startswith("#"):
            continue
        if linha.rstrip().endswith("\\"):
            atual += linha.rstrip()[:-1] + " "
            continue
        yield atual + linha
        atual = ""
    if atual:
        yield atual


def bases(texto):
    """As imagens que o Dockerfile usa (FROM e COPY --from=), fora os estágios dele e o scratch."""
    estagios, imagens = set(), []
    for linha in _linhas(texto):
        m = re.match(r"(?i)\s*FROM\s+(.*)", linha)
        if m:
            partes = m.group(1).split()
            if not partes or partes[0].startswith("--") or len(partes) not in (1, 3) or (len(partes) == 3 and partes[1].lower() != "as"):
                raise ValueError("Use FROM imagem [AS nome], sem opções")
            ref = partes[0]
            if ref.lower() not in estagios and ref != "scratch":
                if not _IMAGEM.fullmatch(ref):
                    raise ValueError("Imagem base inválida no FROM: " + ref[:80])
                imagens.append(ref)
            if len(partes) == 3:
                estagios.add(partes[2].lower())
            continue
        for ref in re.findall(r"--from=(\S+)", linha):
            if ref.lower() in estagios or ref.isdigit():
                continue
            if not _IMAGEM.fullmatch(ref):
                raise ValueError("Imagem inválida no --from: " + ref[:80])
            imagens.append(ref)
    return list(dict.fromkeys(imagens))


def garantir_imagem(ref, timeout=BUILD_TIMEOUT_S):
    """A imagem no Docker da máquina: baixada fora do build, por quem confia no registro."""
    try:
        docker("image", "inspect", "--format", "{{.Id}}", ref)
    except subprocess.CalledProcessError:
        docker("pull", "--quiet", ref, timeout=timeout)


def _cano(origem, destino, timeout):
    """origem | destino, com o erro da origem guardado para a mensagem."""
    a = subprocess.Popen(origem, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    b = subprocess.Popen(destino, stdin=a.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    a.stdout.close()
    try:
        _, erro = a.communicate(timeout=timeout)
        b.wait(timeout=max(5, timeout))
    except subprocess.TimeoutExpired:
        a.kill()
        b.kill()
        raise
    if a.returncode or b.returncode:
        raise subprocess.CalledProcessError(a.returncode or b.returncode, destino, stderr=erro)
    return erro.decode("utf8", "replace")


def _resumo(erro):
    from .preview import sanitize
    linhas = [l for l in erro.splitlines() if "ERROR" in l or "error:" in l or re.match(r"#\d+ \d+\.\d+ ", l)]
    return sanitize("\n".join(linhas[-12:]))


def construir(root, tag, labels=()):
    """docker build do contexto em root, com o código do cliente rodando no runtime isolado; a imagem sai com tag."""
    rede = REDE_NO_BUILD.is_file()
    if not isolado():
        docker("build", "--network=" + ("default" if rede else "none"), "--quiet", "--tag", tag, *labels, ".",
               cwd=root, timeout=BUILD_TIMEOUT_S)
        return
    exigir()
    imagens = bases((Path(root) / "Dockerfile").read_text("utf8"))
    for ref in imagens:
        garantir_imagem(ref)
    garantir_imagem(BUILDKIT)
    nome = "vvb-build-" + uuid.uuid4().hex[:20]
    limite = int(time.time()) + BUILD_TIMEOUT_S + 300
    # --cap-add=ALL e o seccomp desligado valem dentro do gVisor (o BuildKit cria os contêineres dos RUN, e o runc lá
    # dentro precisa do keyctl, que o perfil padrão do Docker bloqueia desde o runsc 20261222); o host não vê essas
    # capabilities, e o filtro do próprio gVisor contra o kernel da máquina continua.
    docker("run", "-d", "--name", nome, "--label", f"{LABEL}={nome}", "--label", f"{LABEL}.until={limite}",
           *runtime_args(), "--network=" + ("bridge" if rede else "none"), "--cap-add=ALL",
           "--security-opt=seccomp=unconfined", "--security-opt=no-new-privileges", "--memory=2g", "--cpus=2", "--pids-limit=1024",
           "--log-driver=none", BUILDKIT, timeout=120)
    try:
        for _ in range(60):
            try:
                docker("exec", nome, "buildctl", "debug", "workers", timeout=10)
                break
            except subprocess.CalledProcessError:
                time.sleep(0.5)
        else:
            raise ValueError("O BuildKit isolado não ficou pronto")
        docker("exec", nome, "mkdir", "-p", "/ctx", *(f"/base/{i}" for i in range(len(imagens))))
        # docker cp não serve: no gVisor a raiz do contêiner fica na memória do sandbox, fora do disco do host.
        args = []
        for i, ref in enumerate(imagens):
            _cano(["docker", "save", ref], ["docker", "exec", "-i", nome, "tar", "-x", "-C", f"/base/{i}"], BUILD_TIMEOUT_S)
            digest = json.loads(docker("exec", nome, "cat", f"/base/{i}/index.json"))["manifests"][0]["digest"]
            args += ["--oci-layout", f"b{i}=/base/{i}", "--opt", f"context:{ref}=oci-layout://b{i}@{digest}"]
        _cano(["tar", "-C", str(root), "-c", "."], ["docker", "exec", "-i", nome, "tar", "-x", "-C", "/ctx"], 120)
        for i in range(0, len(labels) - 1, 2):
            if labels[i] == "--label":
                args += ["--opt", "label:" + labels[i + 1]]
        if not rede:
            args += ["--opt", "force-network-mode=none"]
        comando = ["docker", "exec", nome, "buildctl", "build", "--frontend", "dockerfile.v0", "--local", "context=/ctx",
                   "--local", "dockerfile=/ctx", *args, "--output", "type=docker,name=" + tag]
        try:
            _cano(comando, ["docker", "load"], BUILD_TIMEOUT_S)
        except subprocess.CalledProcessError as e:
            raise ValueError("O build falhou\n" + _resumo((e.stderr or b"").decode("utf8", "replace"))) from None
    finally:
        remover(nome)


def remover(nome):
    try:
        docker("rm", "-fv", nome, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pass


def expirar():
    """Os BuildKits que sobraram de um worker que caiu no meio do build."""
    try:
        linhas = docker("ps", "-a", "--filter", f"label={LABEL}", "--format",
                        '{{.Names}} {{.Label "' + LABEL + '.until"}}').splitlines()
    except (OSError, subprocess.SubprocessError):
        return
    for linha in linhas:
        partes = linha.split()
        if len(partes) == 2 and partes[0].startswith("vvb-build-") and partes[1].isdigit() and int(partes[1]) <= time.time():
            remover(partes[0])

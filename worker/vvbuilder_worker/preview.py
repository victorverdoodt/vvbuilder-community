"""Prévias do projeto e testes descartáveis de Compose, controlados pelo worker de fora do sandbox."""
import hashlib
import ipaddress
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

from .verification import docker, snapshot, context, build
from . import previa_isolada, security_review

LABEL = "vvbuilder.preview"
OWNER = hashlib.sha256(json.dumps([os.getenv("WORKER_NAME", "worker"), os.getenv("VVBUILDER_SANDBOX_VOLUME", "")]).encode()).hexdigest()[:16]
LOCKS = [threading.Lock() for _ in range(32)]
ERRORS = (OSError, subprocess.SubprocessError, ValueError, UnicodeError)
ACTIONS = {"start", "status", "logs", "follow", "restart", "stop", "destroy"}


def project(task):
    scope = [OWNER, (task.get("client") or {}).get("name"), task["repo"]["name"]]
    return "vvb-dev-" + hashlib.sha256(json.dumps(scope).encode()).hexdigest()[:24]


def lock(name):
    return LOCKS[int(name[-4:], 16) % len(LOCKS)]


def check(ok, message="Compose inválido ou opção não permitida"):
    if not ok:
        raise ValueError(message)


def plan(root):
    files = [root / f for f in ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")
             if (root / f).is_file()]
    if not files:
        return {"app": {"build": "."}}
    import yaml
    check(len(files) == 1 and files[0].stat().st_size <= 65536)
    text = files[0].read_text("utf8")
    try:
        depth = 0
        for token in yaml.scan(text):
            check(not isinstance(token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken, yaml.tokens.TagToken)))
            if type(token).__name__.endswith("StartToken"):
                depth += 1
            elif type(token).__name__.endswith("EndToken"):
                depth -= 1
            check(depth < 20)
        data = yaml.safe_load(text)
    except (yaml.YAMLError, RecursionError):
        raise ValueError("YAML inválido") from None
    check(isinstance(data, dict) and set(data) == {"services"})
    services = data["services"]
    check(isinstance(services, dict) and 1 <= len(services) <= 6)
    ordered = {}
    for key, spec in services.items():
        check(isinstance(key, str) and re.fullmatch("[a-z][a-z0-9-]{0,30}", key))
        check(isinstance(spec, dict) and not set(spec) - {"build", "image", "environment", "depends_on", "command", "expose"})
        if "build" in spec:
            check(spec["build"] == "." and "image" not in spec)
        else:
            check(spec.get("image") in ("redis:7-alpine", "postgres:16-alpine", "alpine:3", "python:3.12-slim"))
        deps = spec.get("depends_on", [])
        check(isinstance(deps, list) and all(isinstance(d, str) and d in services for d in deps))
        env = spec.get("environment", {})
        check(isinstance(env, dict) and len(env) <= 40)
        for k, value in env.items():
            check(isinstance(k, str) and re.fullmatch("[A-Za-z_][A-Za-z_0-9]{0,63}", k)
                  and isinstance(value, (str, int)) and len(str(value)) <= 512 and "$" not in str(value)
                  and "\0" not in str(value) and not re.search("password|secret|token|key", k, re.I))
        cmd = spec.get("command", [])
        check(isinstance(cmd, list) and len(cmd) <= 32 and all(isinstance(x, str) and len(x) <= 512 and "\0" not in x for x in cmd))
        ports = spec.get("expose", [])
        check(isinstance(ports, list) and len(ports) <= 1 and all(re.fullmatch("[0-9]{1,5}", str(x)) and 1 <= int(x) <= 65535 for x in ports))
    check(sum("build" in spec for spec in services.values()) == 1, "Use exatamente um serviço com build: .")
    while len(ordered) < len(services):
        ready = {k: v for k, v in services.items() if k not in ordered and set(v.get("depends_on", [])) <= ordered.keys()}
        check(ready, "Dependência circular")
        ordered.update(ready)
    return ordered


def resources(name):
    filters = ["--filter", f"label={LABEL}={name}", "--filter", f"label={LABEL}.owner={OWNER}"]
    return docker("ps", "-aq", *filters).split(), docker("network", "ls", "-q", *filters).split(), docker("image", "ls", "-q", *filters).split()


def destroy(name):
    containers, networks, images = resources(name)
    if containers:
        docker("rm", "-fv", *containers)
    if networks:
        docker("network", "rm", *networks)
    for ident in set(images):
        docker("image", "rm", ident)


def expire():
    rows = docker("network", "ls", "--filter", f"label={LABEL}.owner={OWNER}", "--format", "{{.ID}}").split()
    for network in rows:
        try:
            labels = json.loads(docker("network", "inspect", "-f", "{{json .Labels}}", network))
            name = labels.get(LABEL, "")
            if re.fullmatch("vvb-dev-[a-f0-9]{24}", name) and int(labels[LABEL + ".until"]) <= time.time():
                with lock(name):
                    if network in resources(name)[1]:
                        destroy(name)
        except ERRORS + (KeyError, TypeError, AttributeError):
            continue  # a rede pode ter sumido junto com o projeto anterior


def clean_loop():
    while True:
        try:
            expire()
            previa_isolada.expirar()
        except ERRORS:
            pass
        time.sleep(60)


def describe(ids):
    lines = []
    for ident in ids:
        service = docker("inspect", "-f", '{{index .Config.Labels "vvbuilder.preview.service"}}', ident)
        status = docker("inspect", "-f", "{{.State.Status}}{{if .State.Health}}/{{.State.Health.Status}}{{end}}", ident)
        ports = docker("port", ident)
        links = ["http://127.0.0.1:" + p for p in re.findall(r"127\.0\.0\.1:(\d+)", ports)]
        lines.append(f"{service} [{ident[:8]}] · {status} " + " ".join(links))
    return "\n".join(lines)


def sanitize(text):
    lines = []
    for line in text.splitlines()[-30:]:
        clean = "".join(c for c in line if c.isprintable())[:300]
        if re.search(r"(?i)pass(word)?|secret|token|authorization|cookie|api.?key|bearer|://[^/ ]+@|[a-z0-9_+/=-]{32,}", clean):
            clean = "[ocultado]"
        lines.append(clean)
    return "\n".join(lines)


def logs(ids, follow, log):
    end = time.monotonic() + (20 if follow else 0)
    output, previous = [], {}
    while True:
        for ident in ids:
            res = subprocess.run(["docker", "logs", "--tail", "30", ident], timeout=8, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, check=True)
            lines = sanitize(res.stdout[-16384:].decode("utf8", "replace")).splitlines()
            old = previous.get(ident, [])
            overlap = max(i for i in range(min(len(old), len(lines)) + 1) if not i or old[-i:] == lines[:i])
            previous[ident] = lines
            for line in lines[overlap:]:
                msg = f"[{ident[:8]}] {line}"
                output.append(msg)
                log(msg)
        if time.monotonic() >= end or len(output) >= 120:
            return "\n".join(output)[-6000:] or "Sem registros."
        time.sleep(1)


# Só este proxy fixo fica nas duas redes. Os serviços do projeto ficam na rede interna.
PROXY = """
import asyncio, sys
async def relay(reader, writer):
    try:
        while data := await asyncio.wait_for(reader.read(65536), 60):
            writer.write(data)
            await writer.drain()
    finally:
        writer.close()
async def serve(reader, writer):
    try:
        r, w = await asyncio.wait_for(asyncio.open_connection(sys.argv[1], int(sys.argv[2])), 5)
        await asyncio.gather(relay(reader, w), relay(r, writer))
    except Exception:
        writer.close()
async def run():
    server = await asyncio.start_server(serve, '0.0.0.0', 8080)
    await server.serve_forever()
asyncio.run(run())
"""


def internal_network(name, labels):
    """A rede interna com sub-rede fixa e um endereço fixo por serviço.

    No gVisor o DNS embutido do Docker (127.0.0.11) não responde, e o endereço muda a cada parada: cada serviço ganha
    --ip fixo e os nomes dos outros por --add-host, que valem em qualquer runtime e sobrevivem ao stop/start.
    O Docker escolhe a sub-rede livre; a rede é recriada com ela explícita, que o --ip exige."""
    docker("network", "create", "--internal", *labels, name)
    subnet = docker("network", "inspect", "-f", "{{(index .IPAM.Config 0).Subnet}}", name)
    docker("network", "rm", name)
    docker("network", "create", "--internal", "--subnet", subnet, *labels, name)
    net = ipaddress.ip_network(subnet)
    check(net.version == 4 and net.num_addresses >= 32, "Sub-rede da prévia inesperada")
    return [str(net.network_address + 10 + i) for i in range(8)]


def publish(name, labels, app, port, address):
    docker("network", "create", *labels, name + "-http")
    # As duas redes antes de iniciar: o gVisor não ganha interface nova com o contêiner rodando.
    proxy = docker("create", *labels, "--label", f"{LABEL}.service=preview",
                   "--network", name + "-http", *previa_isolada.runtime_args(), "--cap-drop=ALL", "--security-opt=no-new-privileges",
                   "--user=65532:65532", "--read-only", "--memory=96m", "--pids-limit=64",
                   "--cpus=0.5", "--log-driver=json-file", "--log-opt=max-size=1m", "-p", "127.0.0.1::8080",
                   "python:3.12-slim", "python", "-I", "-c", PROXY, app, str(port), timeout=120)
    docker("network", "connect", "--ip", address, name, proxy)
    docker("start", proxy, timeout=60)
    check("127.0.0.1:" in docker("port", proxy), "Docker não publicou a porta local")


def launch(name, repo, revision, port, ttl, log):
    labels = ["--label", f"{LABEL}={name}", "--label", f"{LABEL}.owner={OWNER}",
              "--label", f"{LABEL}.until={int(time.time()) + ttl}"]
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        context(repo, revision, root)
        services = plan(root)
        previa_isolada.exigir()
        check(not resources(name)[1], "Ambiente já existe. Destrua antes de reconstruir.")
        ips = internal_network(name, labels)
        hosts = [f"--add-host={service}:{ips[i]}" for i, service in enumerate(services)]
        try:
            log("Build do Dockerfile")
            build(root, name, labels)
            for i, (service, spec) in enumerate(services.items()):
                log("Iniciando " + service)
                image = spec.get("image", name)
                args = ["run", "-d", "--name", name + "-" + service, *labels, "--label", f"{LABEL}.service={service}",
                        "--network", name, "--network-alias", service, "--ip", ips[i], *hosts, *previa_isolada.runtime_args(), "--cap-drop=ALL", "--security-opt=no-new-privileges",
                        "--pids-limit=128", "--memory=512m", "--cpus=1", "--log-driver=json-file",
                        "--log-opt=max-size=1m", "--log-opt=max-file=2"]
                if "build" in spec:
                    args += ["--user=65532:65532", "--health-interval=2s", "--health-timeout=3s", "--health-retries=15"]
                    if port:
                        target = int((spec.get("expose") or [port])[0])
                        hostname = ips[i]
                elif image == "postgres:16-alpine":
                    args += ["--user=70:70", "--tmpfs", "/var/lib/postgresql/data:uid=70,gid=70,mode=0700",
                             "-e", "POSTGRES_HOST_AUTH_METHOD=trust"]
                else:
                    args += ["--user=65532:65532", "--tmpfs", "/data:uid=65532,gid=65532"]
                for k, value in spec.get("environment", {}).items():
                    args.extend(["-e", f"{k}={value}"])
                ident = docker(*args, image, *spec.get("command", []), timeout=120)
                if "build" in spec:
                    app = ident
            for _ in range(35):
                status = docker("inspect", "-f", "{{.State.Running}}/{{.State.Health.Status}}", app)
                if status == "true/healthy":
                    ids = resources(name)[0]
                    check(len(ids) == len(services) and all(docker("inspect", "-f", "{{.State.Running}}", i) == "true" for i in ids),
                          "Serviço auxiliar interrompido")
                    if port:
                        publish(name, labels, hostname, target, ips[-1])
                    return describe(resources(name)[0])
                if status != "true/starting":
                    break
                time.sleep(1)
            log(describe(resources(name)[0]))
            tail = logs(resources(name)[0], False, log)
            raise ValueError("HEALTHCHECK falhou. Últimos registros filtrados\n" + tail[-1200:])
        except Exception:
            destroy(name)
            raise


def operate(task, repo, log):
    name = project(task)
    op = task["preview"]["action"]
    with lock(name):
        try:
            check(op in ACTIONS)
            ids = resources(name)[0]
            if op == "start":
                if ids:
                    stopped = [i for i in ids if docker("inspect", "-f", "{{.State.Running}}", i) == "false"]
                    if stopped:
                        docker("start", *stopped, timeout=60)
                    return True, describe(ids)
                revision = snapshot(repo)
                policy = (task.get("required_checks") or {}).get("security")
                if policy:
                    for control in policy["controls"]:
                        proof = security_review.recheck(repo, revision, control, policy.get("threshold", "all"))
                        check(proof["status"] == "passed", control + " " + security_review.rotulo(proof["status"]))
                port, ttl = task["preview"]["port"], task["preview"]["minutes"]
                check(1 <= port <= 65535 and 5 <= ttl <= 1440)
                return True, launch(name, repo, revision, port, ttl * 60, log)
            if op == "destroy":
                destroy(name)
                return True, "Ambiente removido."
            if not ids:
                return False, "Nenhum ambiente neste worker para o projeto."
            if op in ("logs", "follow"):
                return True, describe(ids) + "\n" + logs(ids, op == "follow", log)
            if op in ("restart", "stop"):
                docker(op, "-t", "5", *ids, timeout=90)
            return True, describe(ids)
        except ValueError as e:
            return False, str(e)[:1400]
        except subprocess.CalledProcessError as e:
            stage = e.cmd[1] if len(e.cmd) > 1 and e.cmd[0] == "docker" else "workspace"
            return False, f"Falha em {stage} (código {e.returncode}). Confira o contexto, as imagens e as dependências locais."
        except ERRORS:
            return False, "Falha no Docker. Confira Dockerfile, imagens, HEALTHCHECK e disponibilidade do worker."

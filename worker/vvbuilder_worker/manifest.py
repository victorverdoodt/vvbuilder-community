"""O vvbuilder.json do repositório: como os gates testam e sobem a aplicação de qualquer stack.

Sem o arquivo, vale o padrão Node (npm test, npm start com PORT e /health). Com ele, o repositório diz
os comandos, o caminho de saúde, os serviços de que precisa (um Postgres descartável por rodada) e as
variáveis de cada processo. As variáveis aceitam:

  {{port}}                      a porta livre da aplicação nesta rodada
  {{postgres.host}} .port .user .password .database
  {{postgres.npgsql}}           a connection string no formato do Npgsql (.NET)
  {{postgres.url}}              postgres://user:senha@host:porta/banco
  {{secret.<nome>}}             um valor aleatório gerado por rodada (ex.: a senha do admin semeado), com maiúscula,
                                minúscula, dígito e símbolo, para passar na política de senha da aplicação

`test.grupos` divide os testes em grupos com o que cada um exercita (`depende`), para o cache dos gates
(cache_gates.py) pular os que já passaram com os mesmos arquivos. `test.paralelo` (1 a 8, padrão 1) roda até tantos
grupos juntos. `maximo_no_worker` (1 a 8) num grupo limita quantos jobs do mesmo worker o rodam ao mesmo tempo (vagas.py).
`lote: true` num grupo o tira dos gates de cada item quando o projeto usa o trem de merge (trem.py): ele roda uma vez
por lote de PRs, na integração.

`preparar` lista o que o worker prepara uma vez a partir da branch principal (preparo.py), fora do job, e monta só
leitura em /preparo/<nome> nos passos: o projeto do Ghidra já analisado, a build da principal. `ccache: true` liga o
cache de compilação (o do preparo, confiável, e um dos agentes); `ccache: {"basedir": "/build-cache"}` liga com outro
CCACHE_BASEDIR, o mesmo no preparo, nos agentes e nos gates; `"debug": true` grava o que entrou na chave de cada
compilação dos dois lados (preparo.py). `oraculo` liga o serviço do oráculo de projeto
(oraculo.py): o Ghidra do preparo e o emulador, que os agentes consultam pelo MCP oraculo.

`contract.secrets` leva valores para os segredos dos cenários do VVPost (ex.: a senha do login). `forma` declara o teto
de tamanho por arquivo e o mapa das áreas (forma.py), conferidos antes dos testes. `gates_gravam` lista os arquivos
versionados que os gates podem gravar no item (gravados_gates.py); o resto do que eles gravam volta ao que o agente deixou.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import string
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from . import forma as forma_mod
from . import workspace as workspace_mod
from .util import child_env

FILE = "vvbuilder.json"
Log = Callable[[str], None]
_VAR = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")


class ManifestError(Exception):
    pass


@dataclass
class Step:
    command: list[str]
    env: dict[str, str] = field(default_factory=dict)
    timeout: int = 600


@dataclass
class Manifest:
    test: Step | None
    app: Step | None  # None: o repositório não sobe aplicação (biblioteca, vídeo, CLI); sem cenários contra ela
    health: str
    start_timeout: int
    services: dict[str, dict[str, Any]]
    contract_secrets: dict[str, str]
    setup: list[Step]
    source: str  # "vvbuilder.json" ou "padrão Node"
    forma: forma_mod.Forma | None = None
    # test.grupos: {"nome", "step", "depende", "raw"} (raw entra na chave do cache).
    grupos: list[dict] = field(default_factory=list)
    # test.paralelo: quantos grupos rodam ao mesmo tempo (1 a 8; padrão 1, um a um). Só ligue com grupos que não
    # disputam porta, banco ou pasta de build.
    grupos_paralelo: int = 1
    # Os grupos "lote" que os gates do item deixaram para o trem de merge (trem.py): a suíte do item vai grupo a grupo.
    adiados: list[str] = field(default_factory=list)
    # preparar: {"nome", "step", "depende", "raw"}; ccache: o cache de compilação compartilhado (preparo.py).
    preparar: list[dict] = field(default_factory=list)
    ccache: bool = False
    # ccache.basedir: o CCACHE_BASEDIR do preparo, dos agentes e dos gates; None, a pasta da fonte de cada um.
    ccache_basedir: str | None = None
    # ccache.debug: o CCACHE_DEBUG no preparo e nos gates, para comparar o que entrou na chave de cada lado (preparo.py).
    ccache_debug: bool = False
    # oraculo: {"ghidra": {...}, "emulador": {...}} do serviço do oráculo de projeto (oraculo.py), ou None.
    oraculo: dict | None = None
    # smoke: a evidência barata antes da suíte (esteira nova smoke_antes): {"step", "evidencia" (glob dos JSONs que ele
    # grava), "campo" e "falha_se" (os valores do campo que mandam o item ao Fixer, padrão nao_alcancado), "parado_s" e
    # "progresso" (o smoke que não progride falha antes do teto, passo_gates.smoke_do_gate)}, ou None.
    smoke: dict | None = None
    # sandbox: "job" (o padrão, um sandbox por job) ou "workspace" (modo local: caches, navegadores e o banco do
    # repositório ficam de pé entre os jobs, workspace.py).
    sandbox: str = "job"


def ler_smoke(raw: Any, onde: str, base: dict | None = None) -> dict:
    """O smoke (esteira nova smoke_antes): o do vvbuilder.json, ou o de um item do backlog (onde diz qual) por cima do
    dele (base): o item troca o comando e o env, e herda o resto que não disser."""
    if not isinstance(raw, dict):
        raise ManifestError(f"{onde}: smoke deve ser um objeto com command (a evidência barata que roda antes dos testes)")
    base = base or {}
    cmd = raw.get("command", base["step"].command if base.get("step") else None)
    if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) for c in cmd):
        raise ManifestError(f"{onde}: smoke.command deve ser uma lista de textos (o comando e os argumentos, sem shell)")
    env = raw.get("env", base["step"].env if base.get("step") else {})
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
        raise ManifestError(f"{onde}: smoke.env deve mapear nomes para textos")
    timeout = raw.get("timeoutSeconds", base["step"].timeout if base.get("step") else 300)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 3600:
        raise ManifestError(f"{onde}: smoke.timeoutSeconds deve ser um inteiro de 1 a 3600")
    evid = raw.get("evidencia", base.get("evidencia", []))
    evid = [evid] if isinstance(evid, str) else evid
    if not isinstance(evid, list) or not all(isinstance(x, str) and x and not x.startswith("/") and ".." not in x for x in evid):
        raise ManifestError(f"{onde}: smoke.evidencia lista os JSONs (globs relativos) que o smoke grava")
    falha = raw.get("falha_se", base.get("falha_se", ["nao_alcancado"]))
    if not isinstance(falha, list) or not all(isinstance(x, str) and x for x in falha):
        raise ManifestError(f"{onde}: smoke.falha_se lista os valores do campo que mandam o item ao Fixer")
    campo = raw.get("campo", base.get("campo", "resultado"))
    if not isinstance(campo, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,60}", campo):
        raise ManifestError(f"{onde}: smoke.campo é o nome do campo do JSON (letras, números e _)")
    # O smoke parado (DW3, 05/11: o do 423 ficou 644 s sem jogada nova até o teto de 900 s): sem linha da saída que case
    # com "progresso" (uma regex; sem ela, qualquer linha) em parado_s, o worker o para e ele falha na hora.
    parado = raw.get("parado_s", base.get("parado_s"))
    if parado is not None and (isinstance(parado, bool) or not isinstance(parado, int) or not 10 <= parado <= 3600):
        raise ManifestError(f"{onde}: smoke.parado_s deve ser um inteiro de 10 a 3600 (segundos sem progresso)")
    progresso = raw.get("progresso", base.get("progresso"))
    if progresso is not None:
        try:
            if not isinstance(progresso, str) or not 0 < len(progresso) <= 300:
                raise ValueError("texto de 1 a 300 caracteres")
            re.compile(progresso)
        except (re.error, ValueError) as e:
            raise ManifestError(f"{onde}: smoke.progresso é a regex da linha da saída que conta como progresso ({e})") from None
    return {"step": Step(cmd, env, timeout), "evidencia": evid, "campo": campo, "falha_se": falha,
            **({"parado_s": parado} if parado is not None else {}), **({"progresso": progresso} if progresso is not None else {})}


def node_default(repo: str) -> Manifest:
    pkg = os.path.join(repo, "package.json")
    has_test = os.path.exists(pkg) and bool(json.load(open(pkg)).get("scripts", {}).get("test"))
    return Manifest(
        test=Step(["npm", "test", "--silent"]) if has_test else None,
        app=Step(["npm", "start", "--silent"], {"PORT": "{{port}}", "HOST": "0.0.0.0"}),
        health="/health", start_timeout=30, services={}, contract_secrets={}, setup=[], source="padrão Node")


def load(repo: str) -> Manifest:
    path = os.path.join(repo, FILE)
    if not os.path.exists(path):
        return node_default(repo)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise ManifestError(f"{FILE} inválido: {e}") from None
    if not isinstance(data, dict):
        raise ManifestError(f"{FILE} deve ser um objeto")

    def step(raw: Any, where: str, default_timeout: int = 600) -> Step:
        if not isinstance(raw, dict) or not isinstance(raw.get("command"), list) or not raw["command"] or not all(isinstance(c, str) for c in raw["command"]):
            raise ManifestError(f"{FILE}: {where}.command deve ser uma lista de textos (o comando e os argumentos, sem shell)")
        env = raw.get("env") or {}
        if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
            raise ManifestError(f"{FILE}: {where}.env deve mapear nomes para textos")
        return Step(raw["command"], env, int(raw.get("timeoutSeconds", default_timeout)))

    app = data.get("app")
    if app is not None and not isinstance(app, dict):
        raise ManifestError(f"{FILE}: app deve ser um objeto com command (o comando que sobe a aplicação)")
    services = data.get("services") or {}
    for name in services:
        if name != "postgres":
            raise ManifestError(f"{FILE}: serviço {name!r} não suportado (só postgres)")
    contract = data.get("contract") or {}
    try:
        forma = forma_mod.parse(data.get("forma"), FILE)
    except ValueError as e:
        raise ManifestError(str(e)) from None
    grupos, nomes = [], set()
    for i, g in enumerate(((data.get("test") or {}).get("grupos") or []) if isinstance(data.get("test"), dict) else []):
        onde = f"test.grupos[{i}]"
        if not isinstance(g, dict) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,60}", str(g.get("nome") or "")) or g["nome"] in nomes:
            raise ManifestError(f"{FILE}: {onde}.nome deve ser único, com letras, números, ponto, - e _")
        dep = g.get("depende")
        if not isinstance(dep, list) or not dep or not all(isinstance(d, str) and d and not d.startswith("/") and ".." not in d for d in dep):
            raise ManifestError(f"{FILE}: {onde}.depende deve listar os caminhos (globs relativos) que o grupo exercita")
        maximo = g.get("maximo_no_worker")
        if maximo is not None and (isinstance(maximo, bool) or not isinstance(maximo, int) or not 1 <= maximo <= 8):
            raise ManifestError(f"{FILE}: {onde}.maximo_no_worker deve ser um inteiro de 1 a 8 (quantos jobs do worker rodam o "
                                "grupo ao mesmo tempo)")
        lote = g.get("lote", False)
        if not isinstance(lote, bool):
            raise ManifestError(f"{FILE}: {onde}.lote deve ser true ou false (com o trem de merge, o grupo roda só no lote)")
        nomes.add(g["nome"])
        grupos.append({"nome": g["nome"], "step": step(g, onde, int((data.get("test") or {}).get("timeoutSeconds", 1200))),
                       "depende": dep, "raw": g, **({"maximo_no_worker": maximo} if maximo else {}), **({"lote": True} if lote else {})})
    paralelo = (data.get("test") or {}).get("paralelo", 1) if isinstance(data.get("test"), dict) else 1
    if isinstance(paralelo, bool) or not isinstance(paralelo, int) or not 1 <= paralelo <= 8:
        raise ManifestError(f"{FILE}: test.paralelo deve ser um inteiro de 1 a 8")
    preparar, nomes = [], set()
    raw_prep = data.get("preparar") or []
    if not isinstance(raw_prep, list):
        raise ManifestError(f"{FILE}: preparar deve ser uma lista")
    for i, g in enumerate(raw_prep):
        onde = f"preparar[{i}]"
        if not isinstance(g, dict) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,39}", str(g.get("nome") or "")) or g["nome"] in nomes \
                or g["nome"] in ("ccache", "fonte"):
            raise ManifestError(f"{FILE}: {onde}.nome deve ser único, em minúsculas, números, - e _ (nem ccache nem fonte)")
        dep = g.get("depende")
        if dep is not None and (not isinstance(dep, list) or not all(isinstance(d, str) and d and not d.startswith("/") and ".." not in d for d in dep)):
            raise ManifestError(f"{FILE}: {onde}.depende deve listar caminhos (globs relativos); sem ele, vale o commit inteiro")
        if not isinstance(g.get("bloqueia", True), bool):
            raise ManifestError(f"{FILE}: {onde}.bloqueia é true (o passo espera o preparo novo) ou false (roda em segundo plano)")
        if g.get("semear") not in (None, False, True, f"/build-cache/{g['nome']}"):
            raise ManifestError(f"{FILE}: {onde}.semear é true (ou \"/build-cache/{g['nome']}\"): copia a saída para "
                                f"/build-cache/{g['nome']} do job")
        if "baixar" in g:
            from . import baixar
            if erro := baixar.validar(g["baixar"], onde):
                raise ManifestError(f"{FILE}: {erro}")
        nomes.add(g["nome"])
        preparar.append({"nome": g["nome"], "step": step(g, onde, 3600), "depende": dep, "raw": g, "baixar": g.get("baixar") or [],
                         "semear": bool(g.get("semear"))})
    oraculo = data.get("oraculo")
    if oraculo is not None:
        # recomp: o C gerado de uma recompilação estática, no preparo (oraculo_recomp.py): "gerado" é o glob da pasta.
        campos = {"ghidra": ("preparo", "pasta", "projeto", "programa"), "emulador": ("bios", "iso"), "recomp": ("preparo", "gerado")}
        if not isinstance(oraculo, dict) or not oraculo or set(oraculo) - set(campos):
            raise ManifestError(f"{FILE}: oraculo deve ter ghidra, emulador e/ou recomp")
        for parte, chaves in campos.items():
            v = oraculo.get(parte)
            if v is None:
                continue
            # "pasta": "" é a raiz do preparo (o exemplo de vvpost/docs/vvbuilder-json.md); os outros campos não ficam vazios.
            if not isinstance(v, dict) or set(v) - set(chaves) or not all(
                    isinstance(x, str) and (x or k == "pasta") and not x.startswith("/") and ".." not in x for k, x in v.items()):
                raise ManifestError(f"{FILE}: oraculo.{parte} aceita {', '.join(chaves)}, como textos relativos (só a pasta pode ser vazia)")
        if "ghidra" in oraculo and not oraculo["ghidra"].get("projeto"):
            raise ManifestError(f"{FILE}: oraculo.ghidra.projeto é o nome do projeto do Ghidra (o .gpr)")
        if "emulador" in oraculo and not (oraculo["emulador"].get("bios") and oraculo["emulador"].get("iso")):
            raise ManifestError(f"{FILE}: oraculo.emulador precisa de bios e iso (arquivos da entrada)")
        if "recomp" in oraculo and not (oraculo["recomp"].get("preparo") and oraculo["recomp"].get("gerado")):
            raise ManifestError(f"{FILE}: oraculo.recomp precisa de preparo e gerado (o glob da pasta do C gerado)")
    gravam = data.get("gates_gravam")
    if gravam is not None and (not isinstance(gravam, list) or not all(isinstance(x, str) and x for x in gravam)):
        raise ManifestError(f"{FILE}: gates_gravam lista os arquivos (globs) que os gates podem gravar no item")
    ccache = data.get("ccache", False)
    if isinstance(ccache, dict):
        if set(ccache) - {"basedir", "debug"} or not isinstance(ccache.get("basedir", "/"), str) \
                or not isinstance(ccache.get("debug", False), bool) \
                or not str(ccache.get("basedir", "/")).startswith("/") or ".." in str(ccache.get("basedir", "")):
            raise ManifestError(f"{FILE}: ccache é true, false ou {{\"basedir\": \"/caminho/absoluto\", \"debug\": true}} (o ccache "
                                "aceita uma basedir só)")
        if str(ccache.get("basedir", "/")).rstrip("/") == "":
            # O ccache não reescreve caminho nenhum com "/" (0 acertos no DW3 com o cache confiável cheio).
            raise ManifestError(f"{FILE}: ccache.basedir \"/\" não reescreve caminho nenhum no ccache; use a pasta comum às "
                                "fontes (ex. /build-cache, com o build nesse caminho no preparo e no job)")
    elif not isinstance(ccache, bool):
        raise ManifestError(f"{FILE}: ccache deve ser true, false ou {{\"basedir\": ...}}")
    smoke = ler_smoke(data["smoke"], FILE) if data.get("smoke") is not None else None
    if data.get("sandbox", "job") not in ("job", "workspace"):
        raise ManifestError(f'{FILE}: sandbox é "job" (o padrão, um por job) ou "workspace" (modo local, o ambiente fica entre os jobs)')
    return Manifest(
        test=step(data["test"], "test", 1200) if data.get("test") else None,
        app=step(app, "app") if app else None,
        health=str((app or {}).get("health", "/health")),
        start_timeout=int((app or {}).get("startTimeoutSeconds", 120)),
        services={k: (v if isinstance(v, dict) else {}) for k, v in services.items()},
        contract_secrets={k: str(v) for k, v in (contract.get("secrets") or {}).items()},
        setup=[step(s, f"setup[{i}]", 1200) for i, s in enumerate(data.get("setup") or [])],
        source=FILE, forma=forma, grupos=grupos, grupos_paralelo=paralelo, preparar=preparar, ccache=bool(ccache),
        ccache_basedir=(ccache.get("basedir") or None) if isinstance(ccache, dict) else None,
        ccache_debug=bool(ccache.get("debug")) if isinstance(ccache, dict) else False,
        oraculo=oraculo, smoke=smoke, sandbox=str(data.get("sandbox", "job")))


def describe(repo: str, workspace: str, cli: str) -> str:
    """Os gates como o agente roda: os mesmos comandos do step_gates, para o Coder e o Fixer conferirem antes de terminar.
    As variáveis ({{port}}, {{postgres.*}}, {{secret.*}}) ficam como estão: quem as preenche é o gate."""
    # O contêiner do agente não tem o `vvpost` do terminal: ele chega ao CLI pelo MCP (vvpost_cli), que roda o mesmo
    # comando do gate (teste do projeto do zero, 09/12: o Coder procurava o CLI e não achava).
    lines = [f"- Contrato: `vvpost validate --workspace {workspace} --lint` (`node {cli}` no gate). No seu contêiner não há o "
             "`vvpost` do terminal: rode pelo MCP vvpost, `vvpost_cli { args: [\"validate\", \"--lint\"] }`"]
    try:
        spec = load(repo)
    except ManifestError as e:
        return "\n".join(lines + [f"- O {FILE} não abre ({e}): os gates vão falhar nele."])

    def shown(step: Step) -> str:
        env = " ".join(f"{k}={v}" for k, v in step.env.items() if k != "API_TOKEN")
        return f"`{(env + ' ') if env else ''}{' '.join(step.command)}`"

    if spec.forma:
        lines.append(forma_mod.descrever(spec.forma))
    for i, s in enumerate(spec.setup):
        lines.append(f"- Preparação {i + 1}: {shown(s)}")
    if spec.test:
        lines.append(f"- Testes do projeto: {shown(spec.test)}")
    else:
        lines.append("- Testes do projeto: o repositório não declara (sem gate de testes)")
    if spec.app:
        lines.append(f"- Cenários do contrato no VVPost contra a aplicação no ar ({shown(spec.app)}, saúde em `{spec.health}`)")
        if spec.source != FILE:
            # O MCP fica noutro contêiner: a API que o agente sobe no dele não é o localhost do MCP. O startApi sobe o
            # npm start ao lado do MCP, com o segredo do ambiente do job (steps.segredos_do_job).
            lines.append("  Rode os cenários antes de terminar pelo MCP, com a API do repositório no ar ao lado dele: "
                         "`execute_dry_run { connectorId, startApi: true }` e `execute_flow { flowId, startApi: true }` (o "
                         "ambiente do job é o padrão e os segredos dele já estão lá; nunca escreva o valor)")
    else:
        lines.append(f"- Sem aplicação no {FILE} (sem app): cenários em flows/ do workspace reprovam o gate, porque não há contra o "
                     "que rodar; o repositório que sobe algo declara app")
    if spec.services:
        lines.append(f"- Serviços que o gate sobe para a rodada: {', '.join(spec.services)} (as variáveis {{{{postgres.*}}}} são dele)")
    return "\n".join(lines)


def senha_forte() -> str:
    """Aleatório e com maiúscula, minúscula, dígito e símbolo: passa nas políticas de senha comuns (ASP.NET Identity,
    Keycloak, Django). O símbolo é "-", que não precisa de escape em connection string, URL, JSON nem shell."""
    letras = string.ascii_letters
    while True:
        valor = "".join(secrets.choice(letras + string.digits) for _ in range(20))
        if any(c.isupper() for c in valor) and any(c.islower() for c in valor) and any(c.isdigit() for c in valor):
            return valor[:10] + "-" + valor[10:]


class Context:
    """Os valores de uma rodada: porta, serviços e segredos gerados. Os segredos não vão para o log."""

    def __init__(self, port: int):
        self.values: dict[str, str] = {"port": str(port)}
        self.secret_values: set[str] = set()

    def render(self, text: str) -> str:
        def sub(m: re.Match[str]) -> str:
            key = m.group(1)
            if key.startswith("secret."):
                if key not in self.values:
                    self.values[key] = senha_forte()
                    self.secret_values.add(self.values[key])
                return self.values[key]
            if key not in self.values:
                raise ManifestError(f"{FILE}: variável {{{{{key}}}}} desconhecida (serviço não declarado?)")
            return self.values[key]
        return _VAR.sub(sub, text)

    def env(self, step: Step) -> dict[str, str]:
        return {k: self.render(v) for k, v in step.env.items()}

    def command(self, step: Step) -> list[str]:
        return [self.render(c) for c in step.command]

    def mask(self, text: str) -> str:
        for s in self.secret_values:
            text = text.replace(s, "***")
        return text


class Postgres:
    """Um cluster descartável (initdb + pg_ctl) numa pasta temporária, numa porta livre, só nesta rodada."""

    def __init__(self, database: str, log: Log, workspace: bool = False):
        self.database = database
        self.log = log
        self.dir = tempfile.mkdtemp(prefix="vvbuilder-pg-")
        self.port = _free_port()
        self.password = secrets.token_urlsafe(18)
        self.bin = _pg_bin()
        # "sandbox": "workspace" (workspace.py): o cluster do repositório, se nenhum outro gates o está usando.
        self.ws = None
        if workspace and os.environ.get(workspace_mod.ENV):
            ws = workspace_mod.BancoDoWorkspace(os.environ[workspace_mod.ENV], database, self.bin, self.port, log)
            if ws.tomar():
                self.ws = ws
            else:
                log("[gates] o Postgres do workspace está com outro job: esta rodada usa um descartável")

    def start(self) -> None:
        if self.ws is not None:
            shutil.rmtree(self.dir, ignore_errors=True)
            self.dir = self.ws.dir
            try:
                self.ws.start(self._run)
            except Exception:
                self.ws.stop()
                raise
            self.password = self.ws.password
            return
        pwfile = os.path.join(self.dir, "pw")
        with open(pwfile, "w") as f:
            f.write(self.password)
        data = os.path.join(self.dir, "data")
        self._run([os.path.join(self.bin, "initdb"), "-D", data, "-U", "postgres", "--pwfile", pwfile, "-A", "scram-sha-256", "-E", "UTF8", "--locale", "C"])
        os.remove(pwfile)
        opts = f"-p {self.port} -k {self.dir} -c listen_addresses=127.0.0.1 -c fsync=off -c full_page_writes=off"
        self._run([os.path.join(self.bin, "pg_ctl"), "-D", data, "-o", opts, "-l", os.path.join(self.dir, "pg.log"), "-w", "start"])
        self._run([os.path.join(self.bin, "createdb"), "-h", "127.0.0.1", "-p", str(self.port), "-U", "postgres", self.database],
                  {"PGPASSWORD": self.password})
        self.log(f"[gates] Postgres descartável na porta {self.port} (banco {self.database})")

    def stop(self) -> None:
        if self.ws is not None:
            self.ws.stop()
            return
        subprocess.run([os.path.join(self.bin, "pg_ctl"), "-D", os.path.join(self.dir, "data"), "-m", "immediate", "stop"],
                       capture_output=True, text=True)
        shutil.rmtree(self.dir, ignore_errors=True)

    def values(self) -> dict[str, str]:
        v = {"host": "127.0.0.1", "port": str(self.port), "user": "postgres", "password": self.password, "database": self.database}
        out = {f"postgres.{k}": x for k, x in v.items()}
        out["postgres.npgsql"] = f"Host=127.0.0.1;Port={self.port};Username=postgres;Password={self.password};Database={self.database}"
        out["postgres.url"] = f"postgres://postgres:{self.password}@127.0.0.1:{self.port}/{self.database}"
        return out

    def _run(self, cmd: list[str], env: dict[str, str] | None = None) -> None:
        r = subprocess.run(cmd, capture_output=True, text=True, env={**child_env(), **(env or {})})
        if r.returncode != 0:
            raise ManifestError(f"Postgres: {os.path.basename(cmd[0])} falhou: {(r.stderr or r.stdout).strip()[-800:]}")


def _pg_bin() -> str:
    if os.environ.get("PG_BIN"):
        return os.environ["PG_BIN"]
    found = shutil.which("initdb")
    if found:
        return os.path.dirname(found)
    # Debian instala os binários fora do PATH, por versão.
    base = "/usr/lib/postgresql"
    versions = sorted((d for d in os.listdir(base) if d.isdigit()), key=int) if os.path.isdir(base) else []
    if not versions:
        raise ManifestError("o vvbuilder.json pede postgres, mas este worker não tem o Postgres (initdb) instalado")
    return f"{base}/{versions[-1]}/bin"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_services(manifest: Manifest, ctx: Context, log: Log) -> list[Postgres]:
    started: list[Postgres] = []
    try:
        if "postgres" in manifest.services:
            pg = Postgres(str(manifest.services["postgres"].get("database", "app")), log, manifest.sandbox == "workspace")
            pg.start()
            started.append(pg)
            ctx.values.update(pg.values())
            ctx.secret_values.add(pg.password)
    except Exception:
        for s in started:
            s.stop()
        raise
    return started


def wait_health(url: str, alive: Callable[[], bool], timeout: int) -> bool:
    import urllib.request
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(url, timeout=2)
            return True
        except Exception:
            if not alive():
                return False
            time.sleep(0.5)
    return False

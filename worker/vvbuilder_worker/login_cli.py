"""Login da CLI: o agente usa a sessão que a própria CLI guarda (claude /login, codex login, copilot login...), sem chave.

Cada fornecedor deixa a assinatura pessoal valer só na CLI oficial dele, sem modificação, e proíbe que outro programa
pegue, guarde ou repasse o token da sessão (termos do Claude Code, do Gemini CLI e do Codex). Por isso, no modo login:

- o worker não lê o arquivo de login: a pasta dele (a do usuário, em WORKER_LOGIN_HOME) é montada no HOME do sandbox,
  para leitura e escrita, e a CLI renova o token ali mesmo. Uma cópia não serviria: a CLI giraria o token na cópia e
  derrubaria a sessão do usuário;
- o portão (gateway.py) não troca credencial nenhuma desse agente: as variáveis de chave e de endereço do portão saem do
  ambiente da CLI, e o sandbox alcança só os hosts do fornecedor (hosts());
- vale só no worker da própria máquina da pessoa (é a assinatura dela), nunca num worker que atende outras pessoas;
- a assinatura pessoal tem limite de uso: no máximo PARALELO passos desse agente ao mesmo tempo (vaga()).

As variáveis são da máquina, como WORKER_LANES: WORKER_LOGIN_CLI, WORKER_LOGIN_HOME e WORKER_LOGIN_CONTAS.

Várias contas da mesma CLI (plano de contas, cotas e regras, fase 3; como as instâncias do T3Code): WORKER_LOGIN_CONTAS
lista as contas além da padrão, "id=cli:pasta" separadas por vírgula ("claude-trabalho=claude-code:.vvbuilder/contas/
claude-trabalho"; a pasta é relativa ao WORKER_LOGIN_HOME, ou absoluta). A pasta é a de configuração da CLI naquela conta:
a pessoa entra uma vez com a variável apontando para ela (CLAUDE_CONFIG_DIR=<pasta> claude, e /login; CODEX_HOME=<pasta>
codex login). Cada pasta vai montada no sandbox em /vvbuilder-contas/<id>, e o passo cuja rota escolheu a conta
(task["job"]["conta"]) roda a CLI com a variável apontando para ela. Valem as CLIs de VARIAVEL_DA_CONTA.

Chave no cofre por conta ou por cliente (agent_keys.py, 09/12): uma conta de WORKER_LOGIN_CONTAS (ou uma conta só de chave)
pode ter a própria chave de API ("ANTHROPIC_API_KEY@<conta>"), e o cliente do job a dele ("...@cliente:<nome>"). Quando o
escopo do passo tem chave para a CLI, ela vale mais que o login: a CLI roda com o token do job e o portão põe a chave
do escopo, sem a pasta de login e sem a vaga do plano pessoal. Dentro do sandbox, a lista dos escopos (só nomes de
variáveis) chega em WORKER_ESCOPOS_SANDBOX.

WORKER_LOGIN_CLI diz quais agentes usam o login ("claude-code,codex,acp-copilot"). OpenCode com o Claude não entra:
a Anthropic proíbe a assinatura em ferramenta de terceiros (o roteador do orquestrador também recusa).
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import re
import threading
from dataclasses import dataclass
from typing import Iterator


@dataclass(frozen=True)
class Login:
    rotulo: str
    pasta: str                   # relativa ao HOME: o que a CLI guarda depois do login
    hosts: tuple[str, ...]       # o que a CLI alcança com o login (API e renovação do token)
    tira: tuple[str, ...]        # o que sai do ambiente da CLI: as chaves (o token do job) e o endereço do portão
    entrar: str                  # o comando que a pessoa roda uma vez, no terminal da máquina do worker
    risco: str = ""              # aviso do painel quando o fornecedor anda suspendendo contas por uso fora da CLI


def _dos_manifestos() -> tuple[dict[str, Login], dict[str, str], set[str]]:
    """O login de cada CLI vem do manifesto dela (clis.py, o kit): a pasta, os hosts, o que sai do ambiente, o comando para
    entrar, a variável que aponta a CLI para a pasta de uma conta e se essa variável é a pasta de cima ("raiz")."""
    from . import clis
    logins, variaveis, raiz = {}, {}, set()
    for cid, m in clis.todas().items():
        if not (lg := m.get("login")):
            continue
        logins[cid] = Login(m["rotulo"], lg["pasta"], tuple(lg["hosts"]), tuple(lg["tira"]), lg["entrar"] or cid, lg["risco"])
        if lg["variavel"]:
            variaveis[cid] = lg["variavel"]
            if lg["raiz"]:
                raiz.add(cid)
    return logins, variaveis, raiz


# Por CLI: o login, a variável que aponta a CLI para a pasta de uma conta (as CLIs que deixam escolher) e as CLIs em que
# essa variável é a pasta que contém a de login (GEMINI_CLI_HOME, XDG_DATA_HOME).
LOGINS, VARIAVEL_DA_CONTA, VARIAVEL_E_RAIZ = _dos_manifestos()
# Onde a pasta de cada conta fica no sandbox.
CONTAS_NO_SANDBOX = "/vvbuilder-contas"
ID_CONTA = re.compile(r"^[a-z][a-z0-9._-]{0,39}$")
# A conta do passo que roda nesta thread (task["job"]["conta"]; definir_conta), None é a padrão.
_conta: contextvars.ContextVar[str | None] = contextvars.ContextVar("conta", default=None)
# O cliente do job do passo (task["client"]["name"]), para a chave do cliente no cofre.
_cliente: contextvars.ContextVar[str | None] = contextvars.ContextVar("cliente", default=None)

# Passos ao mesmo tempo de um agente no login (a assinatura pessoal tem limite de uso; o 3º esperava a cota voltar).
PARALELO = 2
_vagas: dict[str, threading.BoundedSemaphore] = {}
_vagas_lock = threading.Lock()


def ligados() -> list[str]:
    """Os agentes que usam o login da CLI nesta máquina (WORKER_LOGIN_CLI), na ordem de LOGINS."""
    pedidos = {a.strip() for a in os.environ.get("WORKER_LOGIN_CLI", "").split(",") if a.strip()}
    return [a for a in LOGINS if a in pedidos]


def ligado(agent_id: str) -> bool:
    return agent_id in ligados()


def home() -> str:
    """O HOME do usuário onde ficam as pastas de login, como o Docker do host vê (montagem por caminho do host)."""
    return (os.environ.get("WORKER_LOGIN_HOME") or os.path.expanduser("~")).rstrip("/\\")


def pasta_no_host(agent_id: str) -> str:
    return f"{home()}/{LOGINS[agent_id].pasta}"


# As contas cadastradas no painel para esta máquina (contas.py do orquestrador, na resposta do heartbeat): id ->
# {"cli", "metodo", "forma", "pasta", "config"}. Só nomes e valores sem segredo; o segredo fica no cofre (agent_keys.py).
_painel: dict[str, dict] = {}
_painel_lock = threading.Lock()


def do_painel(lista) -> bool:
    """Guarda as contas que o painel mandou; devolve se mudou (o worker refaz as capabilities)."""
    global _painel
    novas: dict[str, dict] = {}
    for c in lista if isinstance(lista, list) else []:
        if isinstance(c, dict) and ID_CONTA.match(str(c.get("id") or "")) and isinstance(c.get("cli"), str):
            novas[c["id"]] = {"cli": c["cli"], "metodo": str(c.get("metodo") or ""), "forma": str(c.get("forma") or ""),
                              "pasta": str(c.get("pasta") or ""), "config": c.get("config") if isinstance(c.get("config"), dict) else {}}
    with _painel_lock:
        mudou, _painel = novas != _painel, novas
    return mudou


def painel() -> dict[str, dict]:
    with _painel_lock:
        return dict(_painel)


def _absoluta(pasta: str) -> str:
    absoluta = pasta.startswith("/") or re.match(r"^[A-Za-z]:[/\\]", pasta)
    return pasta.rstrip("/\\") if absoluta else f"{home()}/{pasta.strip('/')}"


def contas() -> dict[str, tuple[str, str]]:
    """As contas de login além da padrão: as do painel para esta máquina e as de WORKER_LOGIN_CONTAS. id -> (cli, pasta
    no host). Entrada ruim fica de fora; a do .env ganha da do painel com o mesmo id."""
    out: dict[str, tuple[str, str]] = {}
    for item in os.environ.get("WORKER_LOGIN_CONTAS", "").split(","):
        cid, _, resto = item.strip().partition("=")
        cli, _, pasta = resto.partition(":")
        # C:/Users/... no Windows: o primeiro ":" depois do id é o da CLI, o resto é a pasta
        cid, cli, pasta = cid.strip(), cli.strip(), pasta.strip()
        if not ID_CONTA.match(cid) or cli not in VARIAVEL_DA_CONTA or not pasta or cid in out:
            continue
        absoluta = pasta.startswith("/") or re.match(r"^[A-Za-z]:[/\\]", pasta)
        out[cid] = (cli, pasta.rstrip("/\\") if absoluta else f"{home()}/{pasta.strip('/')}")
    for cid, c in painel().items():
        if c["forma"] == "login" and c["cli"] in VARIAVEL_DA_CONTA and c["pasta"] and cid not in out:
            out[cid] = (c["cli"], _absoluta(c["pasta"]))
    return out


def no_passo() -> dict[str, tuple[str, str]]:
    """As contas que o passo pode usar, com a pasta como a CLI a vê: dentro do sandbox, /vvbuilder-contas/<id> (a lista
    chega em WORKER_LOGIN_CONTAS_SANDBOX, "id=cli"); fora, a pasta do host."""
    if os.environ.get("VVBUILDER_INSIDE_SANDBOX") != "1":
        return contas()
    out: dict[str, tuple[str, str]] = {}
    for item in os.environ.get("WORKER_LOGIN_CONTAS_SANDBOX", "").split(","):
        cid, _, cli = item.strip().partition("=")
        if ID_CONTA.match(cid) and cli in VARIAVEL_DA_CONTA:
            out[cid] = (cli, f"{CONTAS_NO_SANDBOX}/{cid}")
    return out


def escopos_com_chave() -> dict[str, list[str]]:
    """Escopo ("empresa", "cliente:acme") -> as variáveis com chave no cofre (agent_keys.py). No sandbox, a lista que o
    worker mandou em WORKER_ESCOPOS_SANDBOX ("empresa=ANTHROPIC_API_KEY;OPENAI_API_KEY,cliente:acme=...")."""
    if os.environ.get("VVBUILDER_INSIDE_SANDBOX") == "1":
        out: dict[str, list[str]] = {}
        for item in os.environ.get("WORKER_ESCOPOS_SANDBOX", "").split(","):
            esc, _, vars_ = item.strip().partition("=")
            if esc and vars_:
                out[esc] = [v for v in vars_.split(";") if v]
        return out
    from . import agent_keys  # aqui: o agent_keys carrega o machine e o limites
    out = {}
    for nome in agent_keys.escopadas():
        var, esc = agent_keys.separar(nome)
        if esc:
            out.setdefault(esc, []).append(var)
    return out


def capacidade_escopos(cap: dict, chaves: tuple[str, ...]) -> dict:
    """As chaves do cofre por conta ou por cliente que servem à CLI (agent_keys.py; só os nomes), na capability: a conta
    de chave entra em "contas" (o roteador manda cli:modelo@conta a este worker) e "sem_escopo" diz se a CLI roda sem
    elas (chave sem escopo ou login)."""
    if not chaves or not (escopos := {e: sorted(set(v) & set(chaves)) for e, v in escopos_com_chave().items() if set(v) & set(chaves)}):
        return cap
    cap["escopos"] = escopos
    cap["sem_escopo"] = bool(cap.get("configured"))
    cap["configured"] = True
    if de_conta := [e for e in escopos if not e.startswith("cliente:")]:
        cap["contas"] = sorted({*(cap.get("contas") or []), *de_conta})
    return cap


def sandbox_env() -> dict[str, str]:
    """O que o contêiner do job recebe para achar as contas montadas e os escopos com chave (sandbox._env_args)."""
    lista = ",".join(f"{cid}={cli}" for cid, (cli, _) in contas().items())
    escopos = ",".join(f"{e}={';'.join(sorted(v))}" for e, v in sorted(escopos_com_chave().items()))
    return {**({"WORKER_LOGIN_CONTAS_SANDBOX": lista} if lista else {}), **({"WORKER_ESCOPOS_SANDBOX": escopos} if escopos else {})}


def contas_de(agent_id: str) -> list[str]:
    return [cid for cid, (cli, _) in contas().items() if cli == agent_id]


def conta_da_tarefa(task: dict) -> str | None:
    """A conta do passo: a do revisor na revisão (task["reviewer"]["conta"]), senão a do job (task["job"]["conta"])."""
    if not isinstance(task, dict):
        return None
    if task.get("step") == "critique" and isinstance(task.get("reviewer"), dict):
        return task["reviewer"].get("conta")
    return (task.get("job") or {}).get("conta")


def definir_conta(conta: str | None, cliente: str | None = None) -> None:
    """A conta do passo desta thread: a que o roteador escolheu (task["job"]["conta"]), se ela existe nesta máquina (a
    pasta de login ou a chave no cofre); e o cliente do job, para a chave dele."""
    _conta.set(conta if conta and (conta in no_passo() or conta in escopos_com_chave()) else None)
    _cliente.set(cliente or None)


def cliente_da_tarefa(task: dict) -> str | None:
    c = task.get("client") if isinstance(task, dict) else None
    return c.get("name") if isinstance(c, dict) else None


def usa_chave(agent_id: str) -> str | None:
    """O escopo do passo cuja chave no cofre vale para a CLI (a conta, depois o cliente), ou None: aí vale o login."""
    if agent_id not in LOGINS:
        return None
    escopos = escopos_com_chave()
    variaveis = set(LOGINS[agent_id].tira)
    for esc in (_conta.get(), f"cliente:{c}" if (c := _cliente.get()) else None):
        if esc and variaveis & set(escopos.get(esc) or ()):
            return esc
    return None


def montagens(home_do_sandbox: str) -> list[str]:
    """As pastas de login no HOME do sandbox, para leitura e escrita (a CLI renova o token ali), e a de cada conta a
    mais em /vvbuilder-contas/<id>."""
    out: list[str] = []
    for a in ligados():
        out += ["--mount", f"type=bind,src={pasta_no_host(a)},dst={home_do_sandbox}/{LOGINS[a].pasta}"]
    for cid, (_, pasta) in contas().items():
        out += ["--mount", f"type=bind,src={pasta},dst={CONTAS_NO_SANDBOX}/{cid}"]
    return out


def preparar_home(home_do_sandbox: str) -> None:
    """O que a CLI espera no HOME do sandbox além da pasta montada.

    O Claude Code guarda a configuração em ~/.claude.json, fora da pasta ~/.claude que vem do usuário. Sem o arquivo, cada
    chamada avisa no log que ele falta e que há um backup em ~/.claude/backups (a pasta montada). O worker cria um mínimo,
    no HOME do job (disco do worker, nunca o do usuário), e a CLI completa o resto.
    """
    if not ligado("claude-code"):
        return
    arq = os.path.join(home_do_sandbox, ".claude.json")
    if not os.path.exists(arq):
        with open(arq, "w", encoding="utf-8") as f:
            f.write('{"hasCompletedOnboarding": true}\n')


def hosts() -> list[str]:
    """Os hosts que os sandboxes desta máquina alcançam por causa do login (só dos agentes ligados)."""
    out: list[str] = []
    for a in ligados():
        out += [h for h in LOGINS[a].hosts if h not in out]
    return out


_ambiente: contextvars.ContextVar[dict | None] = contextvars.ContextVar("ambiente_conta", default=None)


def ambiente_da_conta(conta: str | None) -> tuple[dict | None, list[str]]:
    """A conta de forma direta (autenticacao.py) do painel, pronta para o passo: ({"cli", "metodo", "env", "arquivos"},
    os hosts que o sandbox alcança). None quando a conta não é direta ou falta um segredo ou um campo. Fora do sandbox:
    o segredo sai do cofre (agent_keys.da_conta)."""
    c = painel().get(conta or "")
    if not c or c["forma"] != "direto":
        return None, []
    from . import agent_keys, autenticacao, clis
    m = autenticacao.metodo(clis.de(c["cli"]), c["metodo"])
    if not m:
        return None, []
    env, faltam = autenticacao.ambiente(m, c["config"], lambda v: agent_keys.da_conta(v, conta))
    if faltam:
        return None, []
    return ({"cli": c["cli"], "metodo": c["metodo"], "env": env, "arquivos": [x["var"] for x in m["segredos"] if x.get("arquivo")]},
            autenticacao.hosts(m, c["config"]))


def definir_ambiente(amb: dict | None) -> None:
    """O ambiente da conta direta do passo (o worker manda no pedido ao sandbox, sandbox.run)."""
    ok = isinstance(amb, dict) and isinstance(amb.get("cli"), str) and isinstance(amb.get("env"), dict)
    _ambiente.set(amb if ok else None)


def _env_direto(agent_id: str) -> dict[str, str | None] | None:
    amb = _ambiente.get()
    if amb is None and os.environ.get("VVBUILDER_INSIDE_SANDBOX") != "1" and _conta.get():
        amb = ambiente_da_conta(_conta.get())[0]
        _ambiente.set(amb)
    if not amb or amb["cli"] != agent_id:
        return None
    if amb.get("arquivos") and not amb.get("_pronto"):
        from . import autenticacao
        amb["env"] = autenticacao.materializar({"segredos": [{"var": v, "arquivo": True} for v in amb["arquivos"]]}, amb["env"])
        amb["_pronto"] = True
    from . import clis
    m = clis.de(agent_id) or {}
    tira = {*(m.get("chaves") or ()), *((m.get("login") or {}).get("tira") or ()), *(LOGINS[agent_id].tira if agent_id in LOGINS else ())}
    return {**{n: None for n in tira}, **{str(k): str(v) for k, v in amb["env"].items()}}


def env(agent_id: str) -> dict[str, str | None]:
    """O que muda no ambiente da CLI no modo login: None tira a variável (util.run). Com a conta do passo, a variável da
    CLI aponta para a pasta dela (no sandbox, /vvbuilder-contas/<id>; sem sandbox, a pasta do host)."""
    if (direto := _env_direto(agent_id)) is not None:
        return direto  # a forma direta da conta (Bedrock, Vertex, gateway...): o ambiente dela, sem o portão nem a pasta
    if usa_chave(agent_id):
        return {}  # a chave da conta ou do cliente no cofre: o token do job e o portão, sem a pasta de login
    out: dict[str, str | None] = {n: None for n in LOGINS[agent_id].tira} if ligado(agent_id) else {}
    cid = _conta.get()
    if cid and (c := no_passo().get(cid)) and c[0] == agent_id:
        out[VARIAVEL_DA_CONTA[agent_id]] = c[1]
    return out


def capacidade(agent_id: str) -> dict:
    """O que o painel mostra do login: o comando para entrar e, quando há, o aviso de risco; e as contas a mais desta CLI
    nesta máquina (WORKER_LOGIN_CONTAS), para o roteador mandar cli:modelo@conta."""
    diretas = [cid for cid, c in painel().items() if c["cli"] == agent_id and c["forma"] == "direto" and ambiente_da_conta(cid)[0]]
    extra = {"contas": c} if (c := sorted({*contas_de(agent_id), *diretas})) else {}
    if not ligado(agent_id):
        return extra
    lg = LOGINS[agent_id]
    existe = os.path.isdir(pasta_no_host(agent_id))
    return {**extra, "login_cli": True, "plano_pessoal": True, "entrar": lg.entrar, **({"risco": lg.risco} if lg.risco else {}),
            # A pasta pode não ser visível de dentro do contêiner do worker (ela é do host): aí o worker confia na montagem.
            **({"pasta": False} if os.path.isabs(home()) and os.path.isdir(home()) and not existe else {})}


class _Segura:
    """A vaga que um passo segura, e os pedidos de aprovação dele que esperam a pessoa (ceder, retomar)."""

    def __init__(self, sem: threading.BoundedSemaphore) -> None:
        self.sem = sem
        self.trava = threading.Lock()
        self.esperando: set[int] = set()
        self.fim = False


# A vaga de cada job com passo rodando no login (vaga(job=...)): o portão a cede enquanto a conversa espera a pessoa.
_seguras: dict[int, _Segura] = {}


@contextlib.contextmanager
def vaga(agent_id: str, conta: str | None = None, job: int | None = None) -> Iterator[None]:
    """Segura o passo enquanto já há PARALELO passos desse agente rodando na mesma conta (o limite do plano pessoal é de
    cada conta). Com o job, a vaga fica cedida enquanto um pedido de aprovação dele espera a pessoa (ceder)."""
    if not ligado(agent_id) or usa_chave(agent_id) or _env_direto(agent_id) is not None:
        yield
        return
    chave = f"{agent_id}@{conta}" if conta and conta in contas() else agent_id
    with _vagas_lock:
        sem = _vagas.setdefault(chave, threading.BoundedSemaphore(PARALELO))
    if not sem.acquire(blocking=False):
        print(f"[worker] {chave}: {PARALELO} passo(s) já rodam no login desta conta (o plano pessoal); "
              + (f"o job #{job} espera uma vaga" if job is not None else "o passo espera uma vaga"), flush=True)
        sem.acquire()
    segura = _Segura(sem)
    if job is not None:
        job = int(job)
        with _vagas_lock:
            _seguras[job] = segura
    try:
        yield
    finally:
        if job is not None:
            with _vagas_lock:
                if _seguras.get(job) is segura:
                    del _seguras[job]
        with segura.trava:
            segura.fim = True
            if not segura.esperando:
                sem.release()


def ceder(job: int, pedido: int) -> bool:
    """O pedido de aprovação do job espera a pessoa (permissao.py): a CLI fica parada, sem gastar o plano, e a vaga vai
    para outro passo até a resposta (até 30 min). Sem isso, duas conversas esperando a pessoa travavam todo passo do
    mesmo login. Devolve se cedeu agora."""
    with _vagas_lock:
        segura = _seguras.get(job)
    if segura is None:
        return False
    with segura.trava:
        if segura.fim or pedido in segura.esperando:
            return False
        segura.esperando.add(pedido)
        if len(segura.esperando) > 1:
            return False
        segura.sem.release()
        return True


def retomar(job: int, pedido: int) -> None:
    """A pessoa decidiu o pedido: sem outro pedido esperando, o passo pega uma vaga de novo antes de a CLI seguir (e
    espera a vez, se o login estiver cheio)."""
    with _vagas_lock:
        segura = _seguras.get(job)
    if segura is None:
        return
    with segura.trava:
        if pedido not in segura.esperando:
            return
        segura.esperando.discard(pedido)
        if not segura.esperando and not segura.fim:
            segura.sem.acquire()


def vaga_da_permissao(job: int, rota: str, resposta: tuple[int, bytes, str]) -> tuple[int, bytes, str]:
    """No repasse do portão (main.canal_do_portao): o pedido de aprovação aberto cede a vaga (ceder) até a pessoa decidir;
    com a decisão, o passo a pega de volta antes de a resposta chegar à CLI (retomar)."""
    status, corpo, _ = resposta
    if not rota.startswith("permissoes") or status >= 300:
        return resposta
    try:
        r = json.loads(corpo or b"{}")
    except ValueError:
        return resposta
    if isinstance(r, dict) and isinstance(r.get("id"), int):
        if r.get("estado") == "aberta":
            ceder(job, r["id"])
        else:
            retomar(job, r["id"])
    return resposta

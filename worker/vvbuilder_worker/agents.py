"""Adaptadores das CLIs de agente. O painel escolhe qual roda; o worker diz quais estão prontas.

Cada adaptador recebe o prompt (vindo do control plane), a pasta do repositório e a configuração
do MCP do VVPost (com as flags que a política do tenant permite), mais os MCPs externos que o modelo da execução pode
usar (mcps.py), e devolve o código de saída e o texto final do agente.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from typing import Callable

from . import acp, agente_parado, agente_remoto, argumento, esquemas, fatos, ferramentas, gateway, guarda, login_cli, mcps, modelos_cli, nota_viva, notas_gerente, observe, passagem, ponte_mcp
from .util import Cancelled, LimitReached, Pausado, Recusado, cancelled, child_env, pausa_pedida, run, tomar_retomada

HOME = os.path.expanduser("~")


@dataclass
class Agent:
    id: str
    label: str
    binary: str | None
    keys: tuple[str, ...]
    login_files: tuple[str, ...]

    def capability(self) -> dict:
        if self.binary is None:
            return {"id": self.id, "label": self.label, "installed": True, "configured": True, "version": "embutido", "note": "Sem chave: aplica um patch pronto no repositório de demonstração."}
        path = shutil.which(self.binary)
        version = None
        if path:
            try:
                out = subprocess.run([self.binary, "--version"], capture_output=True, text=True, timeout=20)
                version = (out.stdout or out.stderr).strip().splitlines()[0][:60] if (out.stdout or out.stderr) else None
            except Exception:
                version = None
        key = next((k for k in self.keys if os.environ.get(k)), None)
        login = next((f for f in self.login_files if os.path.exists(os.path.join(HOME, f))), None)
        if login_cli.ligado(self.id):  # o login da própria CLI, montado no sandbox (login_cli.py): a chave não entra
            key, login = None, login_cli.LOGINS[self.id].pasta
        note = f"credencial: {key}" if key else (f"login: ~/{login}" if login else f"cole {' ou '.join(self.keys)} abaixo ou defina no .env")
        # O nome das chaves presentes (nunca o valor): o roteador do orquestrador só manda ao OpenCode um modelo de
        # provedor que tem chave aqui (deepseek/... precisa de DEEPSEEK_API_KEY).
        cap = {"id": self.id, "label": self.label, "installed": bool(path), "configured": bool(key or login), "version": version, "note": note,
               "keys": [k for k in self.keys if os.environ.get(k) and not login_cli.ligado(self.id)], "login": bool(login),
               **login_cli.capacidade(self.id)}
        if self.id == "opencode" and path and (models := modelos_cli.opencode_models()):
            cap["models"] = models
        return cap


AGENTS: dict[str, Agent] = {
    "claude-code": Agent("claude-code", "Claude Code", "claude", ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"), (".claude/.credentials.json",)),
    "codex": Agent("codex", "Codex CLI", "codex", ("OPENAI_API_KEY", "CODEX_API_KEY"), (".codex/auth.json",)),
    "gemini": Agent("gemini", "Gemini CLI", "gemini", ("GEMINI_API_KEY", "GOOGLE_API_KEY"), (".gemini/oauth_creds.json",)),
    # OpenCode fala com vários provedores; vale a chave de qualquer um deles, a da assinatura (OPENCODE_API_KEY, Go/Zen) ou o
    # login de "opencode auth login".
    "opencode": Agent("opencode", "OpenCode", "opencode", ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "GOOGLE_GENERATIVE_AI_API_KEY",
                                                      "DEEPSEEK_API_KEY", "OPENCODE_API_KEY", "NVIDIA_API_KEY"),
                      (".local/share/opencode/auth.json",)),
    "simulado": Agent("simulado", "Simulado (demo, sem chave)", None, (), ()),
}
# As CLIs que falam ACP, configuradas na máquina (acp.py).
AGENTS.update(acp.agentes(Agent))


def capabilities() -> list[dict]:
    return [a.capability() for a in AGENTS.values()]


# Erro do provedor que passa sozinho: limite de requisições, sobrecarga, gateway, rede. Só vale com a CLI saindo com erro
# e só nas últimas linhas da saída (o fim da execução), para não confundir com um 503 que o próprio teste imprimiu.
TRANSIENT = re.compile(r"\b(429|500|502|503|504|529)\b|rate.?limit|too many requests|overloaded|resource.?exhausted|"
                       r"service unavailable|bad gateway|internal server error|ECONNRESET|ETIMEDOUT|ECONNREFUSED|EAI_AGAIN|"
                       r"socket hang up|fetch failed|network error|connection (?:reset|error|closed)", re.I)
# A cota acabou ou a chave é recusada: repetir não adianta.
PERMANENT = re.compile(r"insufficient_quota|exceeded your current quota|billing|credit balance|invalid.?api.?key|"
                       r"authentication|unauthorized|\b401\b|\b403\b", re.I)
# A CLI não conhece o modelo pedido (ou o provedor diz que ele não existe). O OpenCode, com um modelo fora do catálogo
# dele, só diz "Unexpected server error" (job #180). Só vale quando a CLI saiu com erro sem fazer nada (sem turno nem
# ferramenta), para não confundir com o que o trabalho imprimiu. Repetir com o mesmo modelo não adianta: o roteador do
# orquestrador tira só aquele modelo e tenta o próximo candidato.
MODEL_UNKNOWN = re.compile(r"ProviderModelNotFound|ModelNotFound|model[_ ]not[_ ]found|unknown model|invalid model|"
                           r"model\b.{0,80}\b(?:does not exist|not found|not supported|is not available)|"
                           r"Unexpected server error", re.I)
RETRIES = 1
RETRY_WAIT_S = 45.0
RETOMADA_PROVEDOR = ("\n\nA execução anterior deste passo caiu por um erro passageiro do provedor do modelo. O que ela já mudou está no "
            "repositório (veja `git status` e `git diff`): continue de onde parou.")
# O teto de turnos por execução vira continuação: a execução que chega nele retoma a sessão (ou abre uma nova com o
# prompt) com o que já mudou no repositório, até CONTINUACOES vezes, dentro do tempo e do orçamento do passo. O teto de
# custo continua parando o passo.
CONTINUACOES = 2
RETOMADA_TURNOS = ("A execução anterior deste passo chegou no teto de turnos por execução e foi parada. O que ela já mudou "
                   "está no repositório (veja `git status` e `git diff`): continue de onde parou, sem refazer o que já está "
                   "feito, e termine o passo.")
# O tempo de parede da execução (timeout) também vira continuação: a execução parada por tempo, que já tinha feito algo,
# retoma a sessão numa janela nova do mesmo tamanho, até CONTINUACOES_TEMPO vezes, com orçamento sobrando. Um passo de
# código vai a no máximo (1 + CONTINUACOES_TEMPO) vezes o timeout. 0 desliga (a execução parada por tempo sai com -9).
CONTINUACOES_TEMPO = 2
RETOMADA_TEMPO = ("A execução anterior deste passo chegou no tempo máximo por execução e foi parada (o processo que ela "
                  "tinha aberto também). O que ela já mudou está no repositório (veja `git status` e `git diff`): continue de "
                  "onde parou, sem refazer o que já está feito, e termine o passo. Prefira comandos curtos, com tempo limite "
                  "(`timeout 300 ...`), a um que roda sem fim.")
# O passo pausado para atualizar o worker (drenagem com pausa) volta na mesma sessão.
RETOMADA_PAUSA = ("A execução deste passo foi interrompida para atualizar a máquina e agora continua (o processo que ela "
                  "tinha aberto foi parado). O que ela já mudou está no repositório (veja `git status` e `git diff`): continue "
                  "de onde parou, sem refazer o que já está feito, e termine o passo.")


# A cota do provedor acabou (o OpenCode Go diz "Go usage limit exceeded" e repete a chamada em silêncio até o tempo do
# passo: as mortes por -9 do DW3 desde 08:31 de 03/11). Lida ao vivo, linha a linha: COTA_REPETICOES recusas sem uma
# ferramenta no meio param a CLI na hora, para não confundir com um arquivo que o agente leu e que cita a frase.
COTA = re.compile(r"usage limit (?:exceeded|reached)|insufficient[_ ]balance|insufficient_quota|exceeded your current quota|"
                  r"quota (?:exceeded|exhausted)|credit balance is too low|out of credits|billing hard limit", re.I)
COTA_REPETICOES = 3
# O modelo de reserva quando a cota acaba: "de=para" com prefixos, separados por vírgula; vale o primeiro par que casa.
# O padrão troca o DeepSeek da assinatura do OpenCode Go pela API do DeepSeek. Os nomes não batem um a um: a API direta
# só tem deepseek-flash e deepseek-v4-pro, então o flash do Go (deepseek-v4.1-flash, ...) vai para o deepseek-flash e o
# resto troca só o prefixo (opencode-go/deepseek-v4-pro -> deepseek/deepseek-v4-pro). "nenhuma" desliga.
RESERVA = os.environ.get("VVBUILDER_MODELO_RESERVA") or (
    "opencode-go/deepseek-v4.1-flash=deepseek/deepseek-flash,opencode-go/deepseek-v4-flash=deepseek/deepseek-flash,"
    "opencode-go/deepseek-=deepseek/deepseek-")


def reserva(model: str | None) -> str | None:
    """O modelo de reserva do mesmo provedor ou família, quando a cota do modelo acabou; None sem regra para ele."""
    for par in ("" if RESERVA.strip() == "nenhuma" else RESERVA).split(","):
        de, _, para = par.strip().partition("=")
        if model and de and para and model.startswith(de) and not model.startswith(para):
            return para + model[len(de):]
    return None


class VigiaCota:
    """Lê as linhas cruas da CLI (util.run, recusa) e diz quando o provedor recusou COTA_REPETICOES chamadas seguidas por
    cota, sem o agente usar uma ferramenta entre elas."""

    def __init__(self, stream) -> None:
        self.stream, self.vistas, self.ferramentas, self.trecho = stream, 0, None, ""

    def ver(self, line: str) -> str | None:
        m = COTA.search(line)
        if not m:
            return None
        feitas = getattr(self.stream, "tool_calls", 0)
        if feitas != self.ferramentas:
            self.vistas, self.ferramentas = 0, feitas
        self.vistas += 1
        self.trecho = " ".join(line[max(0, m.start() - 60):m.end() + 60].split())[:160]
        if self.vistas >= COTA_REPETICOES:
            return f"cota: o provedor recusou {self.vistas} chamadas seguidas ({self.trecho})"
        return None


def cota_esgotada(agent_id: str, model: str | None, trecho: str) -> "ProviderRefused":
    return ProviderRefused(f"provedor: {agent_id}{' (' + model + ')' if model else ''} recusou: cota esgotada ({trecho[:200]})")


class ProviderRefused(RuntimeError):
    """A cota acabou, a chave foi recusada ou o modelo não existe: a mensagem começa com "provedor:", e o roteador do
    orquestrador tenta o próximo candidato (roteador.py). Modelo que não existe diz "recusou o modelo"."""


# O limite de pedidos por minuto: passa sozinho, mesmo quando a saída da CLI também fala de chave ou autenticação (a
# NVIDIA, 08/11: o 429 virou "a cota acabou ou a chave foi recusada" e o passo caiu na hora, com o código certo).
RITMO_EXCEDIDO = re.compile(r"\b429\b|too many requests|rate.?limit", re.I)


def refused(code: int, tail: str) -> bool:
    """A CLI saiu com erro porque o provedor recusou a conta (cota, cobrança, chave): repetir com ela não adianta. O 429
    não é recusa da conta (a cota esgotada tem o COTA, que vem antes)."""
    if code <= 0:
        return False
    end = "\n".join(tail.splitlines()[-30:])
    return bool(PERMANENT.search(end)) and not RITMO_EXCEDIDO.search(end)


def model_unknown(code: int, tail: str, did_nothing: bool) -> bool:
    """A CLI saiu com erro, sem fazer nada, porque não conhece o modelo pedido."""
    if code <= 0 or not did_nothing:
        return False
    return bool(MODEL_UNKNOWN.search("\n".join(tail.splitlines()[-30:])))


def transient(code: int, tail: str) -> bool:
    """A CLI saiu com erro por causa do provedor (e não do trabalho do agente): vale tentar de novo."""
    if code <= 0:  # 0 deu certo; negativo é sinal (o worker parou por tempo ou cancelamento, ou o SIGTERM do step_code)
        return False
    end = "\n".join(tail.splitlines()[-30:])
    return bool(TRANSIENT.search(end)) and (not PERMANENT.search(end) or bool(RITMO_EXCEDIDO.search(end)))


RETOMADA_COTA = ("\n\nA execução anterior deste passo parou porque a cota do provedor do modelo acabou, e este passo segue "
                 "noutro modelo. O que ela já mudou está no repositório (veja `git status` e `git diff`): continue de onde parou.")


def run_agent(agent_id: str, prompt: str, repo_dir: str, mcp: dict | None, log: Callable[[str], None], timeout: float = 1800,
              model: str | None = None, info: dict | None = None, **kw) -> tuple[int, str]:
    """A execução do agente (_executar); quando a cota do provedor acaba e o modelo tem reserva (RESERVA, do mesmo provedor
    ou família), o passo segue nela uma vez, com o que já mudou, e info["modelo_reserva"] diz a troca."""
    if agent_id == "opencode":
        model = model or os.environ.get("OPENCODE_MODEL") or None
    try:
        return _executar(agent_id, prompt, repo_dir, mcp, log, timeout, model=model, info=info, **kw)
    except ProviderRefused as e:
        if "cota esgotada" not in str(e) or not (outro := reserva(model)):
            raise
        log(f"[worker] a cota de {model} acabou ({e}); o passo segue no modelo de reserva {outro}")
        if info is not None:
            info["modelo_reserva"] = {"de": model, "para": outro, "motivo": str(e)[:300]}
        # Sessão nova no outro modelo: o prompt inteiro, não o só-o-novo da sessão retomada.
        return _executar(agent_id, (kw.pop("completo", None) or prompt) + RETOMADA_COTA, repo_dir, mcp, log, timeout, model=outro, info=info,
                         **{**kw, "resume": None})


def _executar(agent_id: str, prompt: str, repo_dir: str, mcp: dict | None, log: Callable[[str], None], timeout: float = 1800,
              model: str | None = None, limits: dict | None = None, resume: str | None = None, info: dict | None = None,
              step: str | None = None, envelope: dict | None = None, schema: dict | None = None,
              externos: dict[str, dict] | None = None, continuar: bool = True, completo: str | None = None,
              puro: bool = False) -> tuple[int, str]:
    """Roda a CLI escolhida no repositório. mcp: {"command", "args"} do servidor MCP do VVPost, ou None. model: o modelo
    do agente da esteira (esteira.yaml); sem ele, o padrão da CLI. limits: {"max_turns", "budget_usd"} do passo (budget.py
    no orquestrador); passou deles, sai LimitReached. Cada execução vira um registro (observe.py): prompt, resposta,
    duração, as ferramentas e os tokens (e o custo, quando a CLI informa). Erro passageiro do provedor (429, 529,
    rede) roda de novo até RETRIES vezes, depois de RETRY_WAIT_S, no tempo que sobrou do passo. resume: a sessão de
    uma execução anterior do mesmo job, para continuar com o contexto dela (o Fixer continua o Coder); a sessão que não
    abre (outra máquina, outra pasta) vira uma execução nova. info, quando vem, recebe a sessão desta execução. step, quando
    vem, limita as ferramentas embutidas da CLI às do papel do passo (ferramentas.py); sem ele, a CLI carrega todas.
    envelope, quando vem (o mecanismo "guarda" ligado), liga a guarda contra o agente em círculo (guarda.py): a execução
    que passa dele para e retoma a sessão uma vez com uma nota; na segunda, segue até o teto de turnos. schema, quando vem
    (esquemas.py), é o JSON Schema da resposta final: o Codex (--output-schema) e o Claude Code (--json-schema) a obrigam a
    segui-lo; as outras CLIs seguem pelo texto do prompt. externos: os MCPs externos que o worker oferece (mcps.configurados);
    entram só os liberados para o modelo desta execução (hoje, só o DeepSeek). completo, quando vem, é o prompt inteiro de um
    prompt que só traz o novo para a sessão retomada (o Fixer com fix_delta): é ele que vai se a sessão não abrir."""
    if agent_id == "codex":
        model = model or _codex_model()
    elif agent_id == "opencode":
        model = model or os.environ.get("OPENCODE_MODEL") or None
    extras = mcps.para(model, externos) if externos else {}
    if extras:
        log(f"[worker] MCPs externos{' para ' + model if model else ''}: {', '.join(sorted(extras))}")
        # Também na sessão retomada: o servidor pode não existir quando ela começou (o Fixer continua o Coder de antes do
        # oráculo, no DW3, e nunca soube dele).
        prompt, completo = mcps.com_notas(prompt, completo, extras, externos)
    deadline = time.monotonic() + timeout
    attempt = 0
    continuacoes = 0
    por_tempo = 0
    original = completo or prompt
    so_o_novo = prompt if completo else None
    if not resume and (pausada := tomar_retomada()):
        # O passo foi pausado para atualizar o worker: continua da sessão em que estava (a que não abre vira nova, abaixo).
        log(f"[worker] o passo foi pausado para atualizar o worker: retomando a sessão {pausada}")
        resume, prompt = pausada, RETOMADA_PAUSA
    vigia = guarda.Guarda(None, envelope) if envelope is not None else None
    # esteira nova nota_viva; o braço puro do SWE-bench (puro) roda sem nada da esteira.
    viva = nota_viva.Vigia() if notas_gerente.viva() and not puro else None
    while True:
        try:
            code, out, tail, stream = _attempt(agent_id, prompt, repo_dir, mcp, log, max(deadline - time.monotonic(), 60), model, limits, resume, step,
                                               vigia, schema, extras, **({"viva": viva} if viva else {}))
        except LimitReached as e:
            if continuar and str(e).startswith(agente_parado.MOTIVO_PARADO) and por_tempo < CONTINUACOES_TEMPO:
                por_tempo += 1
                log(f"[worker] {e}: continuação {por_tempo} de {CONTINUACOES_TEMPO} por tempo")
                prompt, resume = agente_parado.retomada(getattr(e, "session", None), original, notas_gerente.notas_novas())
                limits = restante(limits, getattr(e, "custo", None))
                if info is not None:
                    info["continuacoes_tempo"] = por_tempo
                continue
            if viva is not None and str(e).startswith(nota_viva.MOTIVO):
                sessao = getattr(e, "session", None)
                log(f"[worker] {e}: retomando " + (f"a sessão {sessao}" if sessao else "numa sessão nova") + " com a nota")
                volta = nota_viva.retomada(notas_gerente.notas_novas())
                prompt, resume = (volta, sessao) if sessao else (f"{original}\n\n{volta}", None)
                limits, viva = restante(limits, getattr(e, "custo", None)), nota_viva.Vigia()
                continue
            if continuar and continuar_no_teto(e, continuacoes, deadline - time.monotonic(), limits):
                continuacoes += 1
                sessao = getattr(e, "session", None)
                log(f"[worker] {e}: continuação {continuacoes} de {CONTINUACOES}, "
                    + (f"retomando a sessão {sessao}" if sessao else "numa sessão nova com o prompt") + ", com o que já mudou no repositório")
                prompt = RETOMADA_TURNOS if sessao else f"{prompt}\n\n{RETOMADA_TURNOS}"
                if novas := notas_gerente.notas_novas():
                    prompt = f"{prompt}\n\n{novas}"
                    log("[worker] a continuação leva as notas novas do gerente")
                resume = sessao or None
                limits = restante(limits, getattr(e, "custo", None))
                if info is not None:
                    info["continuacoes"] = continuacoes
                continue
            if vigia is None or not str(e).startswith("espiral:"):
                raise
            # Uma retomada só: a próxima execução roda sem a guarda, até o teto de turnos do passo.
            log(f"[worker] {e}: retomando {'a sessão ' + vigia.session if vigia.session else 'numa sessão nova'} com uma nota, uma vez")
            # Com a sessão, o contexto já está lá e o prompt é só a nota; sem ela, o prompt inteiro de novo, com a nota.
            prompt = (vigia.nota or "").strip() if vigia.session else prompt + (vigia.nota or "")
            resume = vigia.session or resume
            vigia = None
            continue
        if resume and code != 0 and not stream.tool_calls and not getattr(stream, "turns", 0):
            # A sessão não abriu: a CLI saiu sem fazer nada. Segue numa sessão nova, com o prompt inteiro (a retomada
            # mandava só a nota, que sozinha não diz o que fazer).
            log(f"[worker] a sessão {resume} não abriu nesta máquina (saiu com {code}); seguindo numa sessão nova")
            resume = None
            if prompt == so_o_novo:
                prompt = original  # o inteiro já traz as falhas da rodada
            elif not prompt.startswith(original):
                prompt = f"{original}\n\n{prompt}"
            continue
        if continuar and parou_por_tempo(code, stream, deadline) and continuar_no_tempo(stream, por_tempo, limits):
            por_tempo += 1
            sessao = stream.session
            log(f"[worker] a execução chegou no tempo máximo ({int(timeout)} s) depois de {_passos(stream)} turno(s): continuação "
                f"{por_tempo} de {CONTINUACOES_TEMPO} por tempo, " + (f"retomando a sessão {sessao}" if sessao else "numa sessão nova com o prompt")
                + f", numa janela nova de {int(timeout)} s")
            prompt = RETOMADA_TEMPO if sessao else f"{original}\n\n{RETOMADA_TEMPO}"
            if novas := notas_gerente.notas_novas():
                prompt = f"{prompt}\n\n{novas}"
                log("[worker] a continuação leva as notas novas do gerente")
            resume = sessao or None
            limits = restante(limits, getattr(stream, "cost", None))
            deadline = time.monotonic() + timeout
            if info is not None:
                info["continuacoes_tempo"] = por_tempo
            continue
        if info is not None:
            info["session"] = stream.session
            try:
                info["comandos_ok"] = passagem.comandos_ok(stream.events)
            except Exception:  # noqa: BLE001 - a passagem só soma; sem ela, o passo segue
                pass
        if model and model_unknown(code, tail, not stream.tool_calls and not getattr(stream, "turns", 0)):
            raise ProviderRefused(f"provedor: {agent_id} ({model}) recusou o modelo: {tail.strip().splitlines()[-1][:200] if tail.strip() else 'sem saída'}")
        # A CLI que sai com 0 depois da recusa (o OpenCode com "Insufficient Balance" da API do DeepSeek, DW3 03/11: o
        # passo caía em segundos como falha do item) também é cota, quando não usou nenhuma ferramenta.
        if (code > 0 or not stream.tool_calls) and (m := COTA.search("\n".join(tail.splitlines()[-30:]))):
            raise cota_esgotada(agent_id, model, m.group(0))
        if refused(code, tail):
            raise ProviderRefused(f"provedor: {agent_id}{' (' + model + ')' if model else ''} recusou: a cota acabou ou a chave foi recusada")
        if attempt >= RETRIES or not transient(code, tail) or deadline - time.monotonic() < RETRY_WAIT_S + 120:
            return code, out
        attempt += 1
        log(f"[worker] a CLI saiu com {code} por erro passageiro do provedor; nova tentativa ({attempt} de {RETRIES}) em {int(RETRY_WAIT_S)} s")
        waited = time.monotonic() + RETRY_WAIT_S
        while time.monotonic() < waited:
            if cancelled():
                raise Cancelled("o job foi cancelado")
            if pausa_pedida():
                raise Pausado("o worker vai ser atualizado")
            time.sleep(0.5)
        if RETOMADA_PROVEDOR not in prompt:
            prompt += RETOMADA_PROVEDOR


def _passos(stream) -> int:
    return max(int(getattr(stream, "turns", 0) or 0), int(getattr(stream, "tool_calls", 0) or 0))


def parou_por_tempo(code: int, stream, deadline: float) -> bool:
    """O worker matou a CLI (SIGKILL) porque o tempo da execução acabou: não foi cancelamento (esse sai Cancelled) nem
    limite (LimitReached)."""
    return code == -signal.SIGKILL and time.monotonic() >= deadline - 1


def continuar_no_tempo(stream, feitas: int, limits: dict | None) -> bool:
    """O tempo de parede vira continuação quando a execução fez alguma coisa (sem nenhum turno, outra janela não muda
    nada), até CONTINUACOES_TEMPO vezes, com orçamento sobrando."""
    if feitas >= CONTINUACOES_TEMPO or not _passos(stream):
        return False
    budget = (limits or {}).get("budget_usd")
    custo = getattr(stream, "cost", None)
    return not (isinstance(budget, (int, float)) and isinstance(custo, (int, float)) and custo >= budget)


def continuar_no_teto(e: LimitReached, feitas: int, sobra_s: float, limits: dict | None) -> bool:
    """O teto de turnos (não o de custo nem a espiral) vira continuação, até CONTINUACOES vezes, com tempo para mais uma
    execução e orçamento sobrando."""
    texto = str(e)
    if not texto.startswith("limite:") or "turnos" not in texto or feitas >= CONTINUACOES or sobra_s < 180:
        return False
    budget = (limits or {}).get("budget_usd")
    custo = getattr(e, "custo", None)
    return not (isinstance(budget, (int, float)) and isinstance(custo, (int, float)) and custo >= budget)


def restante(limits: dict | None, custo: float | None) -> dict | None:
    """Os limites da próxima execução: o orçamento que restava menos o que a execução parada gastou."""
    if not limits or not isinstance(limits.get("budget_usd"), (int, float)) or not isinstance(custo, (int, float)):
        return limits
    return {**limits, "budget_usd": round(max(limits["budget_usd"] - custo, 0.01), 4)}


def _attempt(agent_id: str, prompt: str, repo_dir: str, mcp: dict | None, log: Callable[[str], None], timeout: float,
             model: str | None, limits: dict | None, resume: str | None, step: str | None = None,
             vigia: guarda.Guarda | None = None, schema: dict | None = None,
             extras: dict[str, dict] | None = None, viva: nota_viva.Vigia | None = None) -> tuple[int, str, str, observe.ClaudeStream | observe.CliStream]:
    stream = observe.stream_for(agent_id, model)
    assert stream is not None
    for v in (vigia, viva):
        if v is not None:
            v.stream = stream
    started = time.time()
    code, out, outcome = -1, "", None
    try:
        code, out, tail = _run_cli(agent_id, prompt, repo_dir, mcp, log, timeout, model, stream, limits or {}, resume, step,
                                   nota_viva.junto(vigia.check if vigia else None, viva.check if viva else None), schema, extras or {})
        if transient(code, tail):
            outcome = "erro passageiro do provedor"
        return code, out, tail, stream
    except Recusado as e:
        outcome = str(e)
        raise cota_esgotada(agent_id, model, str(e).split("(", 1)[-1].rstrip(")")) from e
    except Cancelled:
        outcome = "cancelado"
        raise
    except Pausado as e:
        outcome = "pausado para atualizar o worker"
        e.session = getattr(stream, "session", None)
        raise
    except LimitReached as e:
        outcome = str(e)
        # Para a continuação (run_agent): a sessão a retomar e o que esta execução já gastou.
        e.session = getattr(stream, "session", None)  # type: ignore[attr-defined]
        e.custo = getattr(stream, "cost", None)  # type: ignore[attr-defined]
        raise
    except Exception as e:
        outcome = f"erro: {e}"
        raise
    finally:
        record = stream.summary() if stream else {"model": model}
        # O que a execução mostrou do ambiente (fatos.py): o orquestrador conta por repositório e decide o que vira fato.
        try:
            record["fatos"] = fatos.observar(stream.events) if stream else None
        except Exception as e:  # um leitor de fatos com defeito nunca derruba o passo
            log(f"[worker] fatos do ambiente não lidos: {e}")
        # O que a guarda mede (guarda.py), com ela ligada ou não: é daqui que o orquestrador aprende o envelope.
        try:
            record["guarda"] = {k: v for k, v in guarda.metricas(stream.events).items() if not k.startswith("_")}
            if vigia is not None:
                vigia.session = stream.session
                record["guarda"]["parou"] = vigia.motivo
        except Exception as e:
            log(f"[worker] guarda não medida: {e}")
        # A passagem entre etapas (passagem.py): a medida dela, com e sem o bloco no prompt.
        try:
            record["passagem"] = {**passagem.medir(stream.events, started), "com_passagem": passagem.MARCA in prompt} if stream else None
        except Exception as e:  # noqa: BLE001
            log(f"[worker] passagem não medida: {e}")
        record["model"] = record.get("model") or model
        if resume:
            record["resumed"] = resume
        if outcome:
            record["outcome"] = outcome
        if isinstance(stream, observe.CliStream):
            log(f"[{agent_id}] {stream.end_line()}")
        observe.report({**record, "agent": agent_id, "started": started, "ended": time.time(), "exit_code": code,
                        "prompt": observe.clip(prompt, observe.PROMPT_MAX), "output": observe.clip(out, 20_000)})


def _codex_model() -> str | None:
    """O modelo do ~/.codex/config.toml, quando o passo não escolhe um: o --json do Codex não diz qual rodou."""
    try:
        import tomllib

        with open(os.path.join(HOME, ".codex", "config.toml"), "rb") as f:
            value = tomllib.load(f).get("model")
        return value if isinstance(value, str) and value else None
    except (OSError, ValueError, ImportError):
        return None


# Os arquivos de regras do repositório que o Gemini lê (context.fileName do settings.json).
GEMINI_CONTEXT_FILES = ["AGENTS.md", "CLAUDE.md", "GEMINI.md"]

MAX_TURNS = 80  # sem limite do orquestrador (orquestrador antigo), como sempre foi


def limit_guard(stream: observe.ClaudeStream | observe.CliStream, limits: dict) -> Callable[[], str | None]:
    """O teto do passo nas CLIs sem --max-turns: os turnos (ou as ferramentas, o que for maior: o Codex faz um turno só por
    execução) e o custo, quando a CLI o informa ao vivo (OpenCode). O do Codex e o do Gemini só se sabe no fim, pela
    estimativa do orquestrador, que confere o teto antes do passo seguinte."""
    max_turns = int(limits.get("max_turns") or MAX_TURNS)
    budget = limits.get("budget_usd")

    def check() -> str | None:
        steps = max(getattr(stream, "turns", 0), stream.tool_calls)
        if steps > max_turns:
            return f"limite: {steps} turnos, acima do teto de {max_turns} por execução"
        cost = getattr(stream, "cost", None)
        if isinstance(budget, (int, float)) and isinstance(cost, (int, float)) and cost > budget:
            return f"limite: US$ {cost:.2f} gastos, acima dos US$ {budget:.2f} que restavam do orçamento"
        return None
    return check


def _run_cli(agent_id: str, prompt: str, repo_dir: str, mcp: dict | None, log: Callable[[str], None], timeout: float, model: str | None,
             stream: observe.ClaudeStream | observe.CliStream | None, limits: dict, resume: str | None = None,
             step: str | None = None, espiral: Callable[[], str | None] | None = None, schema: dict | None = None,
             extras: dict[str, dict] | None = None) -> tuple[int, str, str]:
    # O MCP do VVPost e os externos que o modelo pode usar, cada um com o nome dele na configuração da CLI.
    servers = {**(extras or {}), **({"vvpost": mcp} if mcp else {})}
    args = (agent_id, prompt, repo_dir, log, timeout, model, stream, limits, resume, step, espiral, schema)
    if not (servers and (agente_remoto.remoto() or any(s.get("servico") for s in servers.values()))):
        return _cli(*args, servers)
    # Com o agente no contêiner dele, ou com um MCP no serviço do projeto, cada MCP roda no lugar dele e a CLI recebe a
    # ponte (ponte_mcp.py).
    for s in servers.values():
        mcps.lugar(s)
    ponte = ponte_mcp.Ponte(servers, agente_remoto.host_das_ferramentas(), repo_dir, log)
    try:
        return _cli(*args, ponte.config())
    finally:
        ponte.fechar()


def _cli(agent_id: str, prompt: str, repo_dir: str, log: Callable[[str], None], timeout: float, model: str | None,
         stream: observe.ClaudeStream | observe.CliStream | None, limits: dict, resume: str | None, step: str | None,
         espiral: Callable[[], str | None] | None, schema: dict | None, servers: dict[str, dict]) -> tuple[int, str, str]:
    assert stream is not None
    teto = limit_guard(stream, limits)
    vigia_cota = VigiaCota(stream)
    prompt = argumento.preparar(prompt, repo_dir, log)  # acima de argumento.MAX_BYTES (120 KB), num arquivo (o limite de um argumento é 128 KiB)

    ultimo = agente_parado.marcar(stream)

    def rodar(*a, **kw):  # no login da CLI (login_cli.py), sem as chaves do portão no ambiente dela
        return run(*a, recusa=vigia_cota.ver, agente=True, **{**kw, "env": {**(kw.get("env") or {}), **login_cli.env(agent_id)}})

    def guard() -> str | None:
        return teto() or (espiral and espiral()) or agente_parado.parado(ultimo[0])
    # Cada CLI escreve um evento JSON por linha: o log mostra o texto e as ferramentas enquanto o agente trabalha, e o
    # registro fica com os tokens (observe.py).
    if agent_id == "claude-code":
        # stream-json: o log mostra o texto e as ferramentas enquanto o agente trabalha, e o fim traz tokens e custo.
        # O teto do passo vai para a própria CLI: ela para no limite de turnos e de custo e diz qual foi (subtype).
        cmd = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions",
               "--max-turns", str(int(limits.get("max_turns") or MAX_TURNS))]
        if isinstance(limits.get("budget_usd"), (int, float)):
            cmd += ["--max-budget-usd", f"{max(limits['budget_usd'], 0.01):.2f}"]
        if model:
            cmd += ["--model", model]
        if resume:
            cmd += ["--resume", resume]
        if tools := ferramentas.claude_tools(step, bool(servers)):
            cmd += ["--tools", tools]
        if schema:
            # A resposta final vem pela ferramenta StructuredOutput, validada, e o result traz o JSON como texto.
            cmd += ["--json-schema", json.dumps(schema)]
        if servers:
            path = os.path.join(repo_dir, "..", "mcp.claude.json")
            with open(path, "w") as f:
                # timeout_s (mcps.py) é do Codex e do Gemini: o Claude Code espera a ferramenta sem teto curto.
                json.dump({"mcpServers": {n: {k: v for k, v in sv.items() if k != "timeout_s"} for n, sv in servers.items()}}, f)
            cmd += ["--mcp-config", os.path.abspath(path)]
        code, tail = rodar(cmd, repo_dir, log, timeout=timeout, prefix="[claude] ", on_line=stream.feed,
                           stop=lambda: (espiral and espiral()) or agente_parado.parado(ultimo[0]))
        subtype = (stream.result or {}).get("subtype")
        if subtype == "error_max_turns":
            raise LimitReached(f"limite: o Claude Code parou no teto de {limits.get('max_turns') or MAX_TURNS} turnos por execução")
        if subtype == "error_max_budget_usd":
            raise LimitReached(f"limite: o Claude Code parou no orçamento que restava (US$ {limits.get('budget_usd'):.2f})")
        return code, stream.text(), tail
    if agent_id == "codex":
        cmd = ["codex", "exec", *(["resume"] if resume else []), "--json", "--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check"]
        if model:
            cmd += ["-m", model]
        # O Codex lê só o AGENTS.md; o CLAUDE.md vale quando ele falta (repositórios que só têm o CLAUDE.md).
        cmd += ["-c", 'project_doc_fallback_filenames=["CLAUDE.md"]']
        if schema:
            cmd += ["--output-schema", esquemas.arquivo(schema, repo_dir, step or "resposta")]
        for name, server in servers.items():
            # Arrays JSON de strings também são arrays TOML válidos.
            cmd += ["-c", f"mcp_servers.{name}.command={json.dumps(server['command'])}", "-c", f"mcp_servers.{name}.args={json.dumps(server['args'])}"]
            if server.get("env"):
                table = ", ".join(f"{k} = {json.dumps(v)}" for k, v in server["env"].items())
                cmd += ["-c", f"mcp_servers.{name}.env={{{table}}}"]
            if server.get("timeout_s"):
                cmd += ["-c", f"mcp_servers.{name}.tool_timeout_sec={int(server['timeout_s'])}"]
        # A chave do ambiente dos filhos: dentro do sandbox (ou no modo processo) é o token do job no portão, nunca a real.
        child = child_env()
        env = {"CODEX_API_KEY": child.get("CODEX_API_KEY") or child.get("OPENAI_API_KEY", "")}
        code, tail = rodar(cmd + ([resume] if resume else []) + [prompt], repo_dir, log, env=env, timeout=timeout, prefix="[codex] ",
                         on_line=stream.feed, stop=guard)
        return code, stream.text(), tail
    if agent_id == "gemini":
        settings_dir = os.path.join(HOME, ".gemini")
        os.makedirs(settings_dir, exist_ok=True)
        settings_path = os.path.join(settings_dir, "settings.json")
        settings = {}
        if os.path.exists(settings_path):
            try:
                settings = json.load(open(settings_path))
            except ValueError:
                settings = {}
        # O Gemini lê o GEMINI.md; os repositórios têm AGENTS.md ou só CLAUDE.md: ele lê os três, nessa ordem.
        settings.setdefault("context", {})["fileName"] = GEMINI_CONTEXT_FILES
        # O arquivo fica entre execuções: sai o que uma anterior pôs e esta não usa (outro modelo, sem o VVPost).
        gemini_servers = settings.setdefault("mcpServers", {})
        for name in {"vvpost", *mcps.nomes()} - set(servers):
            gemini_servers.pop(name, None)
        gemini_servers.update({n: {**{k: v for k, v in sv.items() if k != "timeout_s"},
                                   **({"timeout": int(sv["timeout_s"]) * 1000} if sv.get("timeout_s") else {})}
                               for n, sv in servers.items()})
        with open(settings_path, "w") as f:
            json.dump(settings, f, indent=2)
        cmd = ["gemini", "-p", prompt, "--yolo", "--skip-trust", "--output-format", "stream-json", *(["-m", model] if model else []),
               *(["--resume", resume] if resume else [])]
        code, tail = rodar(cmd, repo_dir, log, timeout=timeout, prefix="[gemini] ", on_line=stream.feed, stop=guard)
        return code, stream.text(), tail
    if agent_id == "opencode":
        # Configuração só desta execução (OPENCODE_CONFIG), fora do repositório: ferramentas liberadas sem perguntar,
        # sem atualização automática nem compartilhamento, e o MCP do VVPost (e os externos) como servidor local.
        config: dict = {"$schema": "https://opencode.ai/config.json", "autoupdate": False, "share": "disabled",
                        "permission": {"edit": "allow", "bash": "allow", "webfetch": "allow"}}
        # No sandbox, cada provedor sai pelo portão (gateway.py); sem isso o OpenCode tenta a API direto e o sandbox recusa.
        if providers := gateway.opencode_providers(os.environ.get("VVBUILDER_GATEWAY_BASE")):
            config["provider"] = providers
        if tools := ferramentas.opencode_tools(step):
            config["tools"] = tools
        if servers:
            config["mcp"] = {name: {"type": "local", "command": [server["command"], *server["args"]], "environment": server.get("env") or {}, "enabled": True}
                             for name, server in servers.items()}
        path = os.path.abspath(os.path.join(repo_dir, "..", "opencode.vvbuilder.json"))
        with open(path, "w") as f:
            json.dump(config, f)
        cmd = ["opencode", "run", "--auto", "--format", "json"]
        if model:
            cmd += ["--model", model]
        if resume:
            cmd += ["--session", resume]
        code, tail = rodar(cmd + [prompt], repo_dir, log, env={"OPENCODE_CONFIG": path}, timeout=timeout, prefix="[opencode] ", on_line=stream.feed, stop=guard)
        return code, stream.text(), tail
    if agent_id.startswith(acp.PREFIXO):
        code, tail = rodar(acp.comando(agent_id, prompt, repo_dir, model, resume, servers), repo_dir, log, timeout=timeout, prefix=f"[{agent_id}] ",
                           on_line=stream.feed, stop=guard)
        return code, stream.text(), tail
    raise ValueError(f"Agente desconhecido: {agent_id}")

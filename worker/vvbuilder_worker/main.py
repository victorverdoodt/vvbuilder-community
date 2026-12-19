"""Worker do execution plane: só faz chamadas de saída para o control plane (nenhuma porta aberta).

Registra as CLIs de agente prontas nesta máquina, pega os passos, transmite a saída e devolve o resultado.

WORKER_LANES separa agentes, conversas e operações. Use "*" para executar um passo por vez.

"agentes*3=plan,code,..." dá três vagas à faixa (jobs diferentes; um job anda um passo por vez). As vagas além da
primeira só pedem passo quando a CPU e a memória aguentam (carga.py); a carga e as vagas vão no heartbeat.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

from . import agent_keys, agente_remoto, ajuste, vagas_conversa, audio, autenticacao, clis, cache_gates, canal, carga, codigo, conexao, disco, drenagem, extensoes, gateway, limites, login_cli, machine, mcps, notas_gerente, observe, passo_conversa, ponte, preparo, relay_portao, repo_vvpost, rodada, sandbox, segredos_vvpost, servico_projeto, steps, visao
from .agents import capabilities
from .util import Cancelled, HttpError, Pausado, TaskLog, arquivo_de_pausa, http_json, onde_falhou, use_cloud, use_job, use_retomada, watch_cancel, watch_pause

# Máquina instalada pelo comando de um código: pareia (ou lê o pareamento) e monta o ambiente.
machine.setup()

ORCH = os.environ.get("ORCHESTRATOR_URL", "http://orchestrator:8090").rstrip("/")
NAME = os.environ.get("WORKER_NAME") or socket.gethostname()
HEADERS = {"Authorization": f"Bearer {os.environ.get('WORKER_TOKEN', '')}"}
# Vazio (o Compose repassa a variável sem valor) é o padrão; "*" é a faixa única.
LANES = os.environ.get("WORKER_LANES") or "agentes=plan,code,fix,analyze,critique;conversa*3=conversa;operacao=gates,evidence,oracle,deliver,release,deploy,docs,app_tag,app_play;externo=external"


def api(method: str, path: str, body=None):
    # Máquina pareada: canal mTLS com o certificado dela. Worker do Compose: token compartilhado na rede interna.
    if path == "/claim":  # o pedido de passo das faixas, a cada poucos segundos: numa conexão que fica aberta
        if machine.installed():
            return conexao.pedir_json(method, f"{ORCH}/api/worker{path}", body, timeout=30, context=machine.context())
        return conexao.pedir_json(method, f"{ORCH}/api/worker{path}", body, headers=HEADERS, timeout=30)
    if machine.installed():
        return http_json(method, f"{ORCH}/api/worker{path}", body, timeout=30, context=machine.context())
    return http_json(method, f"{ORCH}/api/worker{path}", body, headers=HEADERS, timeout=30)


def api_bruto(method: str, path: str, data: bytes | None = None, tipo: str = "application/octet-stream",
              timeout: float = 300) -> tuple[int, bytes, str]:
    """Um pedido ao orquestrador em bytes, com o status e o tipo da resposta (os anexos do canal, canal.py)."""
    req = urllib.request.Request(f"{ORCH}/api/worker{path}", data=data, method=method,
                                 headers={**({} if machine.installed() else HEADERS), "Content-Type": tipo})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=machine.context() if machine.installed() else None) as res:
            return res.status, res.read(), res.headers.get("Content-Type") or tipo
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("Content-Type") or "application/json"


def api_bytes(method: str, path: str, data: bytes | None = None, timeout: float = 300) -> bytes | None:
    """Um arquivo para o orquestrador ou dele, em bytes. None no 404."""
    status, corpo, _ = api_bruto(method, path, data, timeout=timeout)
    if status == 404:
        return None
    if status >= 400:
        raise HttpError(status, corpo.decode(errors="replace"), f"{ORCH}/api/worker{path}")
    return corpo


# O passo de cada job rodando nesta máquina: o canal (canal_mcp.py) escreve em nome dele, não do que o agente disser.
_passo_do_job: dict[int, str] = {}


def canal_do_portao(job: int, metodo: str, rota: str, corpo: bytes) -> tuple[int, bytes, str]:
    """O repasse da rota /canal do portão ao orquestrador, com o passo do job (gateway.canal). A mensagem, a pergunta e o
    pedido de permissão (permissao.py) levam o passo; a espera é um GET de até 30 s, que o MCP repete."""
    passo = _passo_do_job.get(job)
    if rota in ("mensagens", "perguntas", "permissoes") and metodo == "POST":
        try:
            pedido = json.loads(corpo or b"{}")
        except ValueError:
            return 400, json.dumps({"erro": "corpo inválido"}).encode(), "application/json"
        if not isinstance(pedido, dict):
            return 400, json.dumps({"erro": "corpo inválido"}).encode(), "application/json"
        return api_bruto("POST", f"/canal/{job}/{rota}", json.dumps({**pedido, "passo": passo}).encode(), "application/json", timeout=60)
    if rota.startswith("anexos?") and metodo == "POST":
        rota += "&" + urllib.parse.urlencode({"passo": passo or ""})
    elif metodo not in ("GET", "POST"):
        return 405, rb'{"erro": "s\u00f3 GET e POST"}', "application/json"
    return api_bruto(metodo, f"/canal/{job}/{rota}", corpo if metodo == "POST" else None)


def anexos_do_canal(task: dict, log, antes: bool) -> list[str]:
    """Antes do passo, a mídia citada na evidência que falta na pasta vem do canal; depois de code, fix e evidence, a
    nova sobe para ele e o JSON ganha o sha256 (canal.py). O orquestrador fora do ar vira aviso, não falha do passo."""
    tid, repo = int(task["id"]), steps.workdir_path(task)
    if antes and task["step"] == "conversa":  # os anexos da pessoa na conversa (passo_conversa.py)
        passo_conversa.cache_dos_anexos(os.path.dirname(repo), task.get("anexos") or [], lambda sha: api_bytes("GET", f"/tasks/{tid}/anexos/{sha}"), log)
    if not os.path.isdir(repo):
        return []
    def subir(nome: str, conteudo: bytes) -> str:
        q = urllib.parse.urlencode({"nome": nome, "origem": "jogo"})
        return json.loads(api_bytes("POST", f"/tasks/{tid}/anexos?{q}", conteudo) or b"{}").get("sha256", "")
    try:
        if antes:
            return canal.materializar(repo, lambda sha: api_bytes("GET", f"/tasks/{tid}/anexos/{sha}"), log, subir)
        if task["step"] in ("code", "fix", "evidence"):
            def versionado(rel: str) -> str | None:
                try:
                    return steps.git(["show", f"HEAD:{rel}"], repo)
                except RuntimeError:
                    return None
            canal.publicar(repo, subir, log, versionado)
    except (OSError, HttpError, ValueError) as e:
        log(f"[canal] anexos {'não baixados' if antes else 'não publicados'}: {e}")
        return [f"anexos do canal: {e}"]
    return []


# O log do próprio worker (aba Logs do painel), além da saída do contêiner.
service_log = TaskLog(lambda lines: api("POST", f"/logs?source=worker:{urllib.parse.quote(NAME)}", {"lines": lines}))


# Passos rodando e vagas segurando um passo pela admissão, nesta máquina (vão para o painel no heartbeat).
_uso = {"passos": 0, "esperando": 0, "vagas": 0, "motivo": ""}
_uso_lock = threading.Lock()
# Os jobs com passo rodando nesta máquina: a pausa para atualizar (drenagem.py) avisa cada um.
_jobs_rodando: dict[int, int] = {}


def _conta(chave: str, delta: int) -> None:
    with _uso_lock:
        _uso[chave] += delta


def heartbeat_loop(state: dict) -> None:
    while True:
        try:
            with _uso_lock:
                state["carga"] = {**carga.medir(), **_uso, "cache_gates": dict(cache_gates.totais), "preparo": dict(preparo.totais), **extensoes.no_estado(), "reservado_mb": carga.reservado()[0],
                                  "disco": disco.estado(), "ajuste": ajuste.estado()}
            if machine.installed():
                machine.renew_if_needed(lambda path, body: api("POST", path, body))
            if machine.waiting_credentials() and machine.refresh_credentials():
                state["capabilities"] = capabilities()
                service_log(f"{NAME}: credenciais recebidas; agentes prontos {[c['id'] for c in state['capabilities'] if c['installed'] and c['configured']]}")
            state["boot"], state["drenando"], state["pausando"] = drenagem.BOOT, drenagem.ativa(), drenagem.pausando()
            agent_keys.testar_de_novo(service_log)
            state["chaves"] = dict(agent_keys.testes)
            state["limites"] = limites.para_heartbeat()  # a janela e o reset de cada plano (limites.py)
            state["sandboxes"] = sandbox.de_pe()
            state["pastas"] = disco.pastas()
            state["kits"] = relay_portao.kits_da_maquina(log=service_log)
            with _uso_lock:
                # Os passos que esta máquina roda: o orquestrador prova por eles que o passo sem sinal que falta aqui parou.
                state["passos"] = sorted(_jobs_rodando)
            res = api("POST", "/heartbeat", state) or {}
            if tirados := sandbox.encerrar(res.get("encerrados") or []):
                service_log(f"{NAME}: sandbox dos jobs terminados removido ({', '.join(f'#{j}' for j in tirados)})")
            if res.get("limpar_pastas"):
                with _uso_lock:
                    ocupados = set(_jobs_rodando.values())
                if limpas := disco.limpar_jobs(res["limpar_pastas"], ocupados | sandbox.em_uso()):
                    service_log(f"{NAME}: pasta dos jobs terminados apagada, mídia da evidência guardada ({', '.join(f'#{j}' for j in limpas)})")
            drenagem.definir_remota(bool(res.get("drenar")), bool(res.get("pausar")))
            with _uso_lock:
                rodando = set(_jobs_rodando.values())
            if avisados := drenagem.avisar_pausa(rodando):
                service_log(f"{NAME}: pausando para atualizar; os passos dos jobs {', '.join(f'#{j}' for j in sorted(avisados))} param e voltam para a fila")
            _drenou()
            if login_cli.do_painel(res.get("contas")):  # as contas do painel para esta máquina (login_cli.py)
                state["capabilities"] = capabilities()
            if changed := agent_keys.apply(res.get("agent_keys") or {}):
                agent_keys.testar_mudadas(changed, service_log)
                state["capabilities"] = capabilities()
                service_log(f"{NAME}: chaves dos agentes atualizadas pelo painel ({', '.join(changed)}); agentes prontos "
                            f"{[c['id'] for c in state['capabilities'] if c['installed'] and c['configured']]}")
            if res.get("repassar"):
                agent_keys.repassar(res["repassar"], lambda dest, var, sealed: api(
                    "POST", f"/agent-keys/{urllib.parse.quote(dest)}/{urllib.parse.quote(var)}", {"de": NAME, "sealed": sealed}),
                    service_log)
            vagas_conversa.definir(res.get("conversas_em_paralelo"), service_log)
            if res.get("handoffs"):
                machine.give(res["handoffs"], lambda name, sealed: api("POST", f"/handoff/{urllib.parse.quote(name)}", {"sealed": sealed}))
        except OSError as e:
            print(f"[worker] heartbeat falhou: {onde_falhou(ORCH, e)}", flush=True)
        except Exception as e:
            service_log(f"heartbeat falhou: {e}")
        time.sleep(10)


def execute(task: dict) -> None:
    tid = task["id"]
    # O ping do log é o lease do passo no orquestrador: com o nome, ele avisa ("lost") se o passo deixou de ser nosso.
    log = TaskLog(lambda lines: api("POST", f"/tasks/{tid}/events?worker={urllib.parse.quote(NAME)}", {"lines": lines}), ping=True)
    watch_cancel(log.cancel)
    # A pausa para atualizar o worker (drenagem.py): o aviso velho de um passo anterior sai; o novo para o passo.
    pausa = arquivo_de_pausa(int(task["job"]["id"]))
    try:
        os.remove(pausa)
    except OSError:
        pass
    watch_pause(pausa)
    use_retomada(task.get("_retomar_sessao"))
    with _uso_lock:
        _jobs_rodando[tid] = int(task["job"]["id"])
        _passo_do_job[int(task["job"]["id"])] = str(task["key"])
    # As notas do gerente: as do payload agora, as novas pela resposta do ping, no arquivo que o agente relê.
    notas_gerente.comecar(task)
    log.ao_notas = lambda notas: notas_gerente.gravar(task, notas)
    try:
        notas_gerente.gravar(task, task.get("notas_gerente"))
    except OSError as e:
        print(f"[worker] notas do gerente não gravadas: {e}", flush=True)
    use_cloud(task.get("client"))
    observe.use_observer(lambda run: esperando(lambda: api("POST", f"/tasks/{tid}/agent-runs", run), f"passo {tid}, custo"))
    upload = lambda name, kind, content: esperando(
        lambda: api("POST", f"/tasks/{tid}/artifacts", {"name": name, "kind": kind, "content": content}), f"passo {tid}, {name}")
    step = task["step"]
    service_log(f"job #{task['job']['id']}: passo {task['key']} ({task['repo']['name']}, {task['job']['agent']})")
    refresher = None
    try:
        log(f"[worker {NAME}] passo {step} do job #{task['job']['id']} com {task['job']['agent']}")
        use_job(int(task["job"]["id"]))
        # A visão do passo (visao.py): o modelo do projeto, e as chamadas recomeçam do zero.
        projeto = task.get("projeto") or {}
        visao.configurar(int(task["job"]["id"]), projeto.get("modelo_visao"),
                         visao.teto_do_passo(projeto.get("visao_max"), (task.get("limits") or {}).get("max_turns")))
        audio.configurar(int(task["job"]["id"]), projeto.get("audio_max"))
        restore_checkpoint(task, log)
        repo_vvpost.sincronizar(task, api, api_bytes, log)  # o repositório que vem do VVPost, antes do clone
        steps.atualizar_da_principal(task, log)
        if step in ("code", "fix") and (pendente := steps.conflitos_pendentes(steps.workdir_path(task))) and pendente[0]:
            task["prompt"] = steps.aviso_conflito(*pendente) + task["prompt"]  # o conflito com a principal, na base certa
        if step in ("code", "fix") and (aviso := steps.aviso_dependencias(steps.workdir_path(task))):
            task["prompt"] = aviso + task["prompt"]  # a pasta de dependências que o .gitignore do repositório não cobre
        tenant = steps.tenant()
        chaves: dict[str, str] = {}
        avisos: list[str] = anexos_do_canal(task, log, antes=True)
        inner: dict = {}
        # O agente no login da própria CLI (login_cli.py) é a assinatura pessoal: poucos passos dele por vez.
        # A conta que o roteador escolheu (cli:modelo@conta): a pasta de login e as vagas dela.
        login_cli.definir_conta(conta_passo := login_cli.conta_da_tarefa(task), login_cli.cliente_da_tarefa(task))
        # A chave do passo no cofre (agent_keys.py): a da conta da rota, a do cliente do job e a sem escopo, nesta ordem.
        cliente_passo = task.get("client") if isinstance(task.get("client"), dict) else {}
        gateway.definir_escopo(int(task["job"]["id"]), conta_passo, cliente_passo.get("name"), bool(cliente_passo.get("so_chave_propria")))
        vaga = login_cli.vaga((task.get("reviewer") or {}).get("agent") or task["job"]["agent"] if step == "critique"
                             else task["job"]["agent"], conta_passo, task["job"]["id"]) if step in preparo.PASSOS_AGENTE else contextlib.nullcontext()
        if (task.get("visual_etapa") or {}).get("executar") and not sandbox.isolated(step):
            raise RuntimeError("Operações obrigatórias de plugins exigem o sandbox do worker.")
        if step == "gates" and task.get("conversa") and task.get("preview"):
            from .preview import operate
            ok, text = operate(task, steps.workdir_path(task), log)
            result = {"ok": ok, "preview": text}
            chaves = {}
        elif sandbox.isolated(step):
            inner = steps.prepare_for_sandbox(task)
            # O índice do código do commit do job (codigo.py), numa thread: o passo não espera por ele.
            if step in preparo.PASSOS_AGENTE and (task.get("mecanismos") or {}).get("codigo"):
                codigo.garantir(task["repo"]["name"], steps.workdir_path(task), api, service_log)
            # O preparo do repositório (preparo.py), fora do sandbox: o que a principal declara fica pronto antes.
            # A principal manda (o job retomado de um branch antigo também ganha o preparo dela).
            if preparo.conferir(task):
                inner["_preparo"] = preparo.garantir(task, log)
                if (inner["_preparo"] or {}).get("erro"):
                    avisos.append(inner["_preparo"]["erro"])
                # O build pronto no caminho fixo do job (/build-cache/<nome>), copiado uma vez por job.
                # Antes dos gates, a semente velha (outra geração ficou pronta depois do começo do job) é trocada pela nova.
                preparo.semear(task, inner["_preparo"], log, antes_dos_gates=step in preparo.PASSOS_GATES,
                               repo_dir=steps.workdir_path(task))
            # As extensões (extensoes.py; o oráculo do projeto, por exemplo) antes do passo: o que ligam muda os MCPs dele.
            if extensoes.no_antes_do_passo(task, inner, log):
                inner["_mcps"] = mcps.do_passo(inner)
            # Os MCPs que o núcleo pôs no serviço do projeto (um para N jobs): registrados lá antes do passo.
            if step in preparo.PASSOS_AGENTE and (no_servico := servico_projeto.servir(task, servico_projeto.config(inner), log)):
                inner["_servico"] = no_servico
            # Com o contêiner do agente (agente_remoto.py), o kit do problema vem pelo MCP kit (mcps.do_passo).
            if step in preparo.PASSOS_AGENTE and agente_remoto.ligado(task["repo"]["name"]):
                inner["_agente_remoto"] = True
            if step in preparo.PASSOS_AGENTE and (inner.get("_servico") or inner.get("_agente_remoto")):
                inner["_mcps"] = mcps.do_passo(inner)
            if step == "gates" and (task.get("cache_gates") == "ligado"
                                    or (task.get("cache_gates") == "completo" and int(task.get("iteration") or 0))):
                # O cache dos testes (cache_gates.py) é decidido aqui, fora do sandbox: o agente não chega nele.
                chaves, inner["_cache_gates"] = consultar_cache(task, log)
            if step == "gates" and segredos_vvpost.configurado():
                # Os segredos dos cenários (segredos_vvpost.py) são lidos aqui, fora do sandbox: o token do VVPost não
                # entra nele, e os valores vão só pelo stdin do passo, sem passar pelo disco.
                # O que falta e a rodada não gera vira pergunta à pessoa no canal do job, em vez de cenário falhando.
                projeto = steps.project_of(task)
                ws_vv, env_vv = os.path.normpath(os.path.join(steps.workdir_path(task), steps.workspace_rel(task, steps.workdir_path(task)))), projeto.get("environment", "vvbuilder")
                ja = segredos_vvpost.gerados_pela_rodada(steps.workdir_path(task))
                lidos = segredos_vvpost.buscar(ws_vv, env_vv, log, ja=ja)
                inner["_segredos_vvpost"] = segredos_vvpost.pedir_a_pessoa(
                    int(task["job"]["id"]), ws_vv, env_vv, lidos, segredos_vvpost.faltando(ws_vv, env_vv, lidos, ja), api, log)
            with vaga:
                result = sandbox.run_step(inner, log, upload, observe.bound(), tenant.token if tenant else None)
        else:
            if step in sandbox.STEPS:
                log(f"[worker] {sandbox.describe()}")
                if tenant is not None:
                    refresher = sandbox.TokenRefresher(int(task["job"]["id"]), tenant.token)
            with vaga:
                result = steps.dispatch(task, log, upload)
            chaves = task.get("_cache_chaves") or {}
        if step == "deliver":
            result = repo_vvpost.entregar(task, result, api_bytes, log)  # a branch volta ao VVPost pelo orquestrador
        if step == "gates":
            try:
                repo_vvpost.previa(task, api_bytes, log)  # o diff para a revisão no painel Git do VVPost
            except Exception as e:  # noqa: BLE001 - a prévia nunca derruba o passo
                log(f"[vvpost] a prévia para o VVPost não foi: {e}")
        if step == "gates" and chaves:
            cache_gates.gravar(chaves, result, int(task["job"]["id"]))
        result = extensoes.no_depois_do_passo(task, inner, result, log)
        if step == "gates" and not task.get("preview") and task.get("required_checks") and result.get("ok"):
            from .verification import verify_workspace
            verify_workspace(task, result, log)
        avisos += anexos_do_canal(task, log, antes=False)
        if avisos and isinstance(result, dict):
            result = {**result, "avisos": [*(result.get("avisos") or []), *avisos]}
        if step == "conversa" and (task.get("modo") or "edicao") == "edicao" and result.get("diff_stat"):
            try:
                result["previa_conversa"] = repo_vvpost.previa(task, api_bytes, log)
            except Exception as e:
                log(f"[vvpost] Não foi possível preparar as alterações da conversa: {e}")
        save_checkpoint(task, result, log)
        log.close()
        complete(tid, {"ok": True, "result": result})
    except Pausado as e:
        # Só os passos de uma execução de agente continuam da sessão; os outros (a revisão de duas passadas, os gates)
        # recomeçam, o que é barato com o preparo e o cache.
        sessao = e.session if step in PASSOS_QUE_RETOMAM else None
        log("[worker] passo pausado para atualizar o worker: volta para a fila"
            + (f" e continua da sessão {sessao}" if sessao else ", do começo do passo"))
        if step != "deliver":
            save_checkpoint(task, {}, log)
        feitos = arquivos_da_rodada(task, log) if step in ("code", "fix") else []
        log.close()
        service_log(f"job #{task['job']['id']}: passo {task['key']} pausado para atualizar o worker")
        try:
            api("POST", f"/tasks/{tid}/pausar", {"worker": NAME, "sessao": sessao, **({"arquivos": feitos} if feitos else {})})
        except HttpError as ex:
            if ex.status != 409:
                raise
    except Cancelled:
        log("[worker] passo parado: " + ("o lease venceu e o passo é de outro worker" if log.lost else "o job foi cancelado"))
        log.close()
        service_log(f"job #{task['job']['id']}: passo {task['key']} parado ({'lease vencido' if log.lost else 'job cancelado'})")
        if not log.lost:
            complete(tid, {"ok": False, "error": "cancelado"})
    except Exception as e:
        log(traceback.format_exc())
        if step in ("code", "fix"):
            # O que o agente mudou antes de falhar fica no checkpoint: a próxima tentativa do item parte dele (projetos.py).
            save_checkpoint(task, {}, log)
        log.close()
        service_log(f"job #{task['job']['id']}: passo {task['key']} falhou: {e}")
        complete(tid, {"ok": False, "error": erro_do_passo(e)})
    finally:
        with _uso_lock:
            _jobs_rodando.pop(tid, None)
        if _passo_do_job.get(int(task["job"]["id"])) == str(task["key"]):
            _passo_do_job.pop(int(task["job"]["id"]), None)
        watch_pause(None)
        use_retomada(None)
        if refresher is not None:
            refresher.stop()
        try:
            if uso_visao := visao.relatar(int(task["job"]["id"]), observe.report):
                service_log(f"job #{task['job']['id']}: visão no passo {task['key']}: " + "; ".join(
                    f"{m} {u['calls']} chamada(s), {u.get('vazias', 0)} sem texto, {u['output']} tokens de saída" for m, u in uso_visao.items()))
        except Exception as e:  # sem o registro, só o custo da visão some do painel
            service_log(f"job #{task['job']['id']}: uso da visão não registrado: {e}")
        try:
            if uso_audio := audio.relatar(int(task["job"]["id"]), observe.report):
                service_log(f"job #{task['job']['id']}: áudio no passo {task['key']}: " + "; ".join(
                    f"{m} {u['chamadas']} chamada(s), {u['caracteres']} caracteres, {u['segundos']} s" for m, u in uso_audio.items()))
        except Exception as e:
            service_log(f"job #{task['job']['id']}: uso do áudio não registrado: {e}")
        use_job(None)


def consultar_cache(task: dict, log) -> tuple[dict[str, str], dict[str, dict]]:
    """As chaves dos grupos de teste e os já aprovados, lidos da pasta do job nesta máquina."""
    from . import entrada, manifest
    repo = f"{steps.DATA}/work/job-{task['job']['id']}/repo"
    try:
        spec = manifest.load(repo)
    except manifest.ManifestError:
        return {}, {}
    if not spec.grupos:
        return {}, {}
    chaves, acertos = cache_gates.consultar(repo, [g["raw"] for g in spec.grupos], entrada.pasta_repo(task["repo"]["name"]))
    log(f"[worker] cache dos testes: {len(acertos)} de {len(chaves)} grupo(s) já aprovados com os mesmos arquivos")
    return chaves, acertos


# Quanto o resultado de um passo espera o orquestrador voltar (reinício, deploy), em segundos, antes de desistir.
ENTREGA_ESPERA_S = float(os.environ.get("WORKER_ENTREGA_ESPERA_S", "900"))
# O erro que veio do sandbox como texto, com o orquestrador ou a rede fora do ar.
_FORA_DO_AR = re.compile(r"urlopen error|Connection refused|Connection reset|Remote end closed|HTTP 50[234] em \S*/api/worker/")


def fora_do_ar(e: BaseException) -> bool:
    """O orquestrador (ou a rede até ele) fora do ar, e não um erro do passo (DW3, 04/11: o 420 caiu com "<urlopen error
    [Errno 111] Connection refused>" no reinício do orquestrador e o item abriu um job do zero)."""
    if isinstance(e, HttpError):
        return e.status in (502, 503, 504)
    if isinstance(e, (urllib.error.URLError, ConnectionError, TimeoutError, socket.timeout)):
        return True
    return bool(_FORA_DO_AR.search(str(e)))


def esperando(chamar, o_que: str):
    """Faz a chamada ao orquestrador; com ele fora do ar (reinício, deploy), espera até ENTREGA_ESPERA_S e chama de novo.
    O 409 e os outros erros sobem na hora. Vale para o resultado do passo e para o que o passo manda no meio (o patch da
    rodada, as execuções do agente): no update do orquestrador o passo segue rodando e nada dele se perde."""
    inicio, espera = time.monotonic(), 2.0
    while True:
        try:
            return chamar()
        except HttpError as e:
            if e.status == 409 or not fora_do_ar(e) or time.monotonic() - inicio >= ENTREGA_ESPERA_S:
                raise
        except Exception as e:
            if not fora_do_ar(e) or time.monotonic() - inicio >= ENTREGA_ESPERA_S:
                raise
        print(f"[worker] {o_que}: o orquestrador não respondeu; tento de novo em {espera:.0f} s", flush=True)
        time.sleep(espera)
        espera = min(espera * 2, 30.0)


def complete(tid: int, body: dict) -> None:
    """Entrega o resultado do passo. Com o orquestrador fora do ar, espera ele voltar (até ENTREGA_ESPERA_S) e entrega de
    novo, em vez de o passo pronto virar falha."""
    try:
        esperando(lambda: api("POST", f"/tasks/{tid}/complete", {**body, "worker": NAME}), f"passo {tid}, entrega")
    except HttpError as e:
        if e.status != 409:
            raise
        service_log(f"passo {tid}: resultado recusado, o lease venceu e o passo voltou para a fila ou é de outro worker")


def erro_do_passo(e: BaseException) -> str:
    """O erro que o orquestrador grava. Fora do ar é infraestrutura (projetos.POR_TEMPO): o item para pela máquina e a
    auto-cura o devolve com o checkpoint, em vez de contar como falha do código e abrir um job do zero. O erro de
    programação do próprio worker também é da máquina, não do código do job (DW3, 07/11: o NameError do agente_remoto
    derrubou o plan dos jobs 467 a 469 e o item 68 gastou as 3 tentativas)."""
    if fora_do_ar(e):
        return f"infraestrutura: o orquestrador ficou fora do ar durante o passo ({e})"
    if bug_do_worker(e):
        return f"infraestrutura: erro no código do worker {NAME} ({type(e).__name__}: {e})"
    return str(e)


# Os erros de programação: nenhum passo os levanta de propósito, então vêm do código que roda o passo.
BUGS = (NameError, ImportError, SyntaxError, AttributeError, TypeError)


def bug_do_worker(e: BaseException) -> bool:
    """Um erro de programação cuja linha que o levantou é do pacote do worker (não da biblioteca nem do agente)."""
    if not isinstance(e, BUGS):
        return False
    tb = e.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    return tb is not None and os.path.dirname(os.path.abspath(tb.tb_frame.f_code.co_filename)) == _PACOTE


_PACOTE = os.path.dirname(os.path.abspath(__file__))


# Os passos pausados para atualizar o worker que continuam da sessão do agente (os outros recomeçam).
PASSOS_QUE_RETOMAM = ("plan", "code", "fix")

# Os passos que mudam a pasta do job: depois deles, o checkpoint (outra máquina continua se esta sumir).
CHECKPOINT_STEPS = ("code", "fix", "deliver", "conversa")


def save_checkpoint(task: dict, result: dict, log) -> None:
    if task["step"] not in CHECKPOINT_STEPS:
        return
    try:
        cp = steps.checkpoint(task, result)
        api("POST", f"/tasks/{task['id']}/checkpoint", cp)
        log(f"[worker] checkpoint do job gravado ({len(cp['patch'])} bytes de patch sobre {cp['base'][:10]})")
    except Exception as e:  # sem checkpoint o job só não migra de máquina
        log(f"[worker] checkpoint não gravado: {e}")


def arquivos_da_rodada(task: dict, log) -> list[str]:
    """Os arquivos que o passo pausado já mudou (rodada.py): a volta numa outra máquina, sem a pasta, ainda conta com eles."""
    try:
        repo = steps.workdir_path(task)
        return rodada.arquivos(task, repo, steps.git)[:500] if os.path.isdir(f"{repo}/.git") else []
    except Exception as e:  # sem a lista, a volta noutra máquina só mede a parte dela
        log(f"[worker] os arquivos da rodada pausada não foram medidos: {e}")
        return []


def restore_checkpoint(task: dict, log) -> None:
    """Job que veio de outra máquina (a dele sumiu): a pasta volta do checkpoint gravado lá. Com "forcar" (a volta a uma
    rodada, orchestrator rodadas.py), a pasta desta máquina sai e é refeita do checkpoint da rodada."""
    repo = f"{steps.DATA}/work/job-{task['job']['id']}/repo"
    if not task.get("checkpoint") or (os.path.isdir(f"{repo}/.git") and not task["checkpoint"].get("forcar")):
        return
    if task["checkpoint"].get("forcar") and os.path.isdir(repo):
        shutil.rmtree(repo)
        log(f"[worker] volta à rodada {task['checkpoint'].get('task_key')}: a pasta do job é refeita do estado dela")
    task["_checkpoint"] = api("GET", f"/jobs/{task['job']['id']}/checkpoint")
    log(f"[worker] a pasta do job não está nesta máquina: refeita do checkpoint do passo {task['checkpoint'].get('task_key')}")


def lanes() -> list[tuple[str, list[str] | None, int]]:
    """WORKER_LANES: "nome=passo,passo;nome*2=passo" (ou "*", uma faixa só com qualquer passo). O *N são as vagas."""
    if LANES.strip() in ("", "*"):
        return [("única", None, 1)]
    out = []
    for part in LANES.split(";"):
        name, _, steps = part.partition("=")
        name, _, vagas = name.partition("*")
        out.append((name.strip(), [x.strip() for x in steps.split(",") if x.strip()], max(1, int(vagas or 1))))
    return out


def _drenou() -> None:
    with _uso_lock:
        passos = _uso["passos"]
    try:
        extensoes.no_recolher(rodando=passos > 0, drenando=drenagem.ativa())
    except Exception as e:
        service_log(f"oráculo: recolher falhou: {e}")
    if drenagem.marcar_pronto(passos):
        service_log(f"{NAME}: drenado, sem passo rodando; pode recriar o contêiner")


def passos_que_cabem(steps: list[str] | None) -> list[str]:
    """Os passos da faixa cujo sandbox cabe agora (carga.admite com o limite de cada um): a vaga extra que não comporta o
    passo mais pesado ainda pega uma critique ou um plan, em vez de esperar o Fixer de outro job terminar."""
    return [s for s in (steps or sorted(sandbox.STEPS)) if carga.admite(sandbox.bytes_de(sandbox.limites(s)[0]))[0]]


def memoria_da_faixa(steps: list[str] | None) -> int:
    """O limite de memória do sandbox do passo mais pesado da faixa: o que uma vaga extra precisa ter livre."""
    return max(sandbox.bytes_de(sandbox.limites(s)[0]) for s in (steps or [None]))


# Recusa isolada no /claim é ruído (proxy, NAT): aviso só a partir da terceira seguida. Sem passo na fila, a faixa
# espreita de 1,5 s a 3 s (abaixo do conexao.OCIOSA_S, para a conexão aberta valer).
CLAIM_FALHAS_AVISO = 3


def espera_da_falha(falhas: int) -> float:
    return 1.0 if falhas < CLAIM_FALHAS_AVISO else 3.0


def espera_sem_passo(vazios: int) -> float:
    return min(1.5 + 0.5 * (vazios - 1), 3.0)


def lane_loop(name: str, steps: list[str] | None, requeue: bool, extra: bool = False, vaga: int = 0) -> None:
    body = {"name": NAME, "steps": steps, "requeue": requeue}
    memoria = memoria_da_faixa(steps)
    esperando = False
    sem_disco = False
    vazios = falhas = 0
    while True:
        if drenagem.ativa():
            _drenou()
            time.sleep(2)
            continue
        # Pouco disco: nada de passo novo (os que rodam terminam) até a faxina ou alguém liberar espaço.
        if disco.pouco() != sem_disco:
            sem_disco = not sem_disco
            d = disco.estado()
            service_log(f"{NAME}: faixa {name} " + (f"parada: {d.get('livre_gb')} GB livres, abaixo da folga de {d.get('folga_gb')} GB"
                                                    if sem_disco else "volta a pegar passos: o disco tem folga de novo"))
        if sem_disco:
            time.sleep(30)
            continue
        if vagas_conversa.sobra(name, vaga):  # além do número do painel (vagas_conversa.py)
            time.sleep(3)
            continue
        pedido = body
        if extra:
            ok, motivo = carga.admite(memoria)
            if ok != (not esperando):
                esperando = not ok
                _conta("esperando", 1 if esperando else -1)
                with _uso_lock:
                    _uso["motivo"] = motivo
                if esperando:
                    service_log(f"{NAME}: vaga extra da faixa {name} esperando: {motivo}")
            if esperando:
                cabem = passos_que_cabem(steps)
                if not cabem:
                    time.sleep(5)
                    continue
                pedido = {**body, "steps": cabem}
        try:
            task = api("POST", "/claim", pedido)
        except HttpError as e:
            if e.status == 401:
                print("[worker] token recusado (máquina revogada?): gere um código no painel e rode o comando de instalação de novo", flush=True)
                time.sleep(60)
                continue
            falhas += 1
            if falhas >= CLAIM_FALHAS_AVISO:
                print(f"[worker] orquestrador indisponível ({falhas} pedidos seguidos): {e}", flush=True)
            time.sleep(espera_da_falha(falhas))
            continue
        except OSError as e:  # sem orquestrador não há para onde mandar o log
            falhas += 1
            if falhas >= CLAIM_FALHAS_AVISO:
                print(f"[worker] orquestrador indisponível ({falhas} pedidos seguidos): {onde_falhou(ORCH, e)}", flush=True)
            time.sleep(espera_da_falha(falhas))
            continue
        falhas = 0
        if not task:
            vazios += 1
            time.sleep(espera_sem_passo(vazios))
            continue
        vazios = 0
        _conta("passos", 1)
        drenagem.desmarcar()
        reserva = reservar(task)
        try:
            execute(task)
        finally:
            if reserva:
                carga.liberar(task["id"])
            _conta("passos", -1)


def reservar(task: dict) -> bool:
    """A memória do passo fica reservada enquanto ele roda (carga.admite desconta das vagas extras). O item que declara
    memória ganha o sandbox com ela, até o que a máquina comporta."""
    job_id = int(task["job"]["id"])
    pede = task.get("memoria_mb")
    tem = sandbox.definir_memoria(job_id, pede, carga.comporta_mb())
    if pede and tem is not None and tem < int(pede):
        service_log(f"job #{job_id}: o item pede {pede} MB e esta máquina comporta {tem} MB; o sandbox fica com {tem} MB")
    if task.get("step") not in sandbox.STEPS:
        return False
    carga.reservar(task["id"], sandbox.bytes_de(sandbox.limites(task.get("step"), job_id)[0]))
    return True


def renovar_token(task: dict) -> str | None:
    """Um token novo do repositório do passo (o do claim vence em ~1 h; job 420 esperou o preparo e o perdeu)."""
    try:
        return (api("GET", f"/tasks/{task['id']}/repo-token") or {}).get("token")
    except Exception as e:  # noqa: BLE001 - sem token novo, o erro original do git segue
        print(f"[worker] token do repositório não renovado: {e}", flush=True)
        return None


preparo.renovar_token = renovar_token


def main() -> int:
    repos = steps.seed_repos()
    # A chave pública: o painel cifra para ela as chaves dos agentes coladas lá (agent_keys.py).
    # A pilha da máquina (o que ela usa sem passo nenhum) é medida agora, antes do primeiro passo (carga.py).
    carga.medir_pilha()
    # A drenagem pedida ao processo anterior (DRENAR, DRENADO) não vale para este.
    drenagem.limpar_no_boot()
    # A arquitetura aos testes e à aplicação (VVBUILDER_ARCH), e no heartbeat para o orquestrador manter o item nela.
    os.environ["VVBUILDER_ARCH"] = carga.arquitetura()
    state = {"name": NAME, "capabilities": capabilities(), "autenticacao": autenticacao.para_heartbeat(clis.todas()), "repos": repos, "tenant": steps.tenant_enabled(), "public_key": agent_keys.public_key(), "public_key_pq": agent_keys.public_key_pq(),
             "comporta_mb": carga.comporta_mb(), "arch": os.environ["VVBUILDER_ARCH"], "tls": conexao.tls_local()}
    ready = [c["id"] for c in state["capabilities"] if c["installed"] and c["configured"]]
    service_log(f"{NAME} no ar: repositórios locais {repos}; agentes prontos {ready}; tenant {'ligado' if state['tenant'] else 'desligado'}")
    from .preview import clean_loop
    threading.Thread(target=clean_loop, daemon=True).start()
    threading.Thread(target=heartbeat_loop, args=(state,), daemon=True).start()
    # O portão das chaves e da saída (gateway.py) e os sandboxes dos jobs (sandbox.py).
    # A busca do MCP codigo (codigo_mcp.py) passa pelo portão até o índice do orquestrador (orchestrator/app/codigo.py).
    gateway.buscar_codigo = lambda pedido: api("POST", "/codigo/buscar", pedido)
    gateway.canal = canal_do_portao
    relay_portao.ligar(api_bruto, _passo_do_job)  # a fila do kit cli-relay, com o passo de cada job
    gateway.start()
    if ponte.ligada() and machine.installed():
        ponte.start()
        service_log(f"{NAME}: tenant pela ponte do orquestrador (localhost:{ponte.PORT}); o segredo do client fica no servidor")
    if sandbox.mode() == "docker":
        gone = sandbox.cleanup_on_boot()
        threading.Thread(target=sandbox.gc_loop, daemon=True, name="sandbox-gc").start()
        service_log(f"{NAME}: sandbox dos agentes ligado ({sandbox.describe()}); {gone} sandbox(es) antigos removidos")
    threading.Thread(target=disco.loop, args=(sandbox.docker if sandbox.mode() == "docker" else None, sandbox.IMAGE, sandbox.LABEL, service_log),
                     daemon=True, name="disco").start()
    if sandbox.mode() != "docker":
        service_log(f"{NAME}: AVISO: {sandbox.describe()}. O agente roda no contêiner do worker, sem as chaves no ambiente, mas sem isolamento")
    plan = lanes()
    # Com faixas, o que constava rodando nesta máquina morreu com o processo anterior: volta para a fila uma vez, aqui.
    while len(plan) > 1 or plan[0][2] > 1:
        try:
            api("POST", "/boot", {"name": NAME})
            break
        except HttpError as e:
            if e.status == 404:  # orquestrador antigo, sem faixas: um passo por vez
                plan = [("única", None, 1)]
                break
            print(f"[worker] orquestrador indisponível: {e}", flush=True)
        except OSError as e:
            print(f"[worker] orquestrador indisponível: {onde_falhou(ORCH, e)}", flush=True)
        time.sleep(3)
    _uso["vagas"] = sum(v for _, _, v in plan)
    if len(plan) == 1 and plan[0][2] == 1:
        lane_loop(plan[0][0], plan[0][1], True)
        return 0
    service_log(f"{NAME}: faixas " + "; ".join(n + (f" ×{v}" if v > 1 else "") + " (" + ", ".join(s or []) + ")" for n, s, v in plan))
    for name, lane_steps, vagas in plan:
        vagas_conversa.abrir_faixa(name, vagas, lambda k, n=name, s=lane_steps: threading.Thread(
            target=lane_loop, args=(n, s, False, k > 0, k), daemon=True, name=f"faixa-{n}-{k + 1}").start())
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    sys.exit(main())

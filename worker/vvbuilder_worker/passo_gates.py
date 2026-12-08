"""O passo dos gates: testes (inteiros ou por grupo), smoke, contrato do VVPost (contra a aplicação ou no runner) e a falha de infraestrutura."""

from __future__ import annotations

import concurrent.futures
import glob as globmod
import json
import os
import re
import socket
import subprocess
import time
from typing import Any, Callable

from . import cache_gates, cmake_velho, entrada, forma, gravados_gates, manifest, paralelo, screenshots, segredos_vvpost, steps, trem, vagas


# ---------------------------------------------------------------- gates

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("0.0.0.0", 0))
        return s.getsockname()[1]


def workspace_files(ws: str) -> dict[str, Any]:
    """Os arquivos que o runner recebe: *.vvpost.json e environments/*.env.json, sem pastas ocultas."""
    files: dict[str, Any] = {}
    for root, dirs, names in os.walk(ws):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "node_modules"]
        for n in names:
            rel = os.path.relpath(os.path.join(root, n), ws).replace(os.sep, "/")
            if n.endswith(".vvpost.json") or (rel.startswith("environments/") and n.endswith(".env.json")):
                files[rel] = json.load(open(os.path.join(root, n), encoding="utf-8"))
    return files


def arquivos_de_contrato(ws: str) -> list[str]:
    """Conectores e fluxos do workspace, nos dois formatos: o JSON antigo (*.vvpost.json) e o .obk, o único que o VVPost
    community abre hoje. Sem o .obk aqui, o workspace convertido passava o Gate 3 como "sem contrato", sem rodar nada."""
    obk = []
    for root, dirs, names in os.walk(ws):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d != "node_modules"]
        for n in names:
            rel = os.path.relpath(os.path.join(root, n), ws).replace(os.sep, "/")
            if n.endswith(".obk") and not rel.startswith("environments/"):
                obk.append(rel)
    return sorted([k for k in workspace_files(ws) if not k.startswith("environments/")] + obk)


# A saída de um gate que vai no resultado: o começo e o fim (o erro costuma estar num dos dois). A inteira fica em
# .vvbuilder/gates/<gate>.log no repositório do job, fora do commit, para o Fixer abrir quando o trecho não basta.
GATE_LOGS = ".vvbuilder/gates"
SAIDA_MAX, SAIDA_COMECO = 4000, 1200
# O índice do log: as linhas com cara de falha, com o número delas, para o Fixer ir direto ao trecho (sed -n) em vez de
# montar o mesmo resumo com grep e sed (levantamento de 07/11: de 5 a 7 leituras do tests.log por fix, sem o arquivo mudar).
INDICE_MAX, INDICE_LINHA = 30, 160
_INDICE = re.compile(r"\b(FAIL(ED|URE)?|ERROR|\w*(Error|Exception)|Traceback|panic|timed? ?out|Killed|SIGKILL|SIGSEGV|"
                     r"out of memory|OOM|saiu com)\b|^\s*(==+|##+)\s", re.I)
_FALHOU = re.compile(r"\b(FAIL(ED|URE)?|ERROR)\b")
_SEM_FALHA = re.compile(r"\b(0 (failed|errors?|failures?)|failed: 0|errors?: 0)\b|saiu com (código )?0\b", re.I)


CAUDA_GRUPO = 1500  # o fim da saída de cada grupo que falhou, no resultado dos gates


def falha_do_grupo(out: str) -> dict:
    """O que o orquestrador precisa ver de um grupo que falhou (ambiente.py: a marca de capacidade ausente), mesmo
    quando a saída inteira dos gates chega cortada: o índice das linhas com cara de falha e o fim da saída do grupo."""
    return {"indice": indice_log(out), "cauda": out[-CAUDA_GRUPO:]}


def indice_log(out: str) -> list[str]:
    """As linhas do log com cara de falha (e os cabeçalhos de grupo), "n: texto", sem repetir o mesmo texto."""
    vistos: set[str] = set()
    linhas: list[str] = []
    for n, linha in enumerate(out.splitlines(), 1):
        texto = linha.strip()
        if not texto or not _INDICE.search(texto) or _SEM_FALHA.search(texto):
            continue
        # A mesma linha conta uma vez; a mesma forma (só os números mudam) também, menos as que dizem o que falhou:
        # test_m6_duelo e test_m7_duelo são duas falhas.
        chave = texto if _FALHOU.search(texto) else re.sub(r"\d+", "#", texto)
        if chave in vistos:
            continue
        vistos.add(chave)
        linhas.append(f"{n}: {texto[:INDICE_LINHA]}")
    if len(linhas) > INDICE_MAX:  # o começo (onde a causa costuma estar), a nota e o fim (o resumo): INDICE_MAX ao todo
        cabem = INDICE_MAX - 1
        meio = len(linhas) - cabem
        linhas = linhas[:cabem // 2] + [f"(mais {meio} linha(s) no meio)"] + linhas[-(cabem - cabem // 2):]
    return linhas


def saida_gate(repo: str, nome: str, out: str) -> dict:
    """output (começo e fim, com quantas linhas ficaram de fora) e log (o caminho da saída inteira) de um gate."""
    if len(out) <= steps.SAIDA_MAX:
        return {"output": out}
    rel = f"{steps.GATE_LOGS}/{nome}.log"
    try:
        os.makedirs(os.path.join(repo, steps.GATE_LOGS), exist_ok=True)
        with open(os.path.join(repo, rel), "w", encoding="utf-8") as f:
            f.write(out)
    except OSError:
        return {"output": out[-steps.SAIDA_MAX:]}
    fim = steps.SAIDA_MAX - steps.SAIDA_COMECO
    meio = out[steps.SAIDA_COMECO:-fim]
    nota = f"\n[… {meio.count(chr(10)) + 1} linha(s) cortada(s) aqui; a saída inteira está em {rel} …]\n"
    return {"output": out[:steps.SAIDA_COMECO] + nota + out[-fim:], "log": rel, **({"indice": i} if (i := indice_log(out)) else {})}


def subpasso(log: steps.Log, nome: str, estado: str) -> None:
    """O worker declara o subpasso do passo (o smoke, os testes, o Revisor junto): o painel desenha o grafo do job
    (orquestrador grafo.py) e pinta o subpasso pelo que vem aqui (ao_vivo.subpassos_declarados)."""
    log(f"[subpasso] {nome} {estado}")


def step_gates(task: dict, log: steps.Log, upload: Callable[[str, str, str], None]) -> dict:
    """Os gates sobre o que o agente deixou; o que eles gravarem nos arquivos versionados volta (gravados_gates.py).
    task["exige_head"]: os gates do merge com a principal no deliver (juntar_principal_no_deliver) só valem sobre ele."""
    repo = steps.workdir(task)
    if (exige := task.get("exige_head")) and steps.git(["rev-parse", "HEAD"], repo).strip() != exige:
        raise RuntimeError(f"a pasta do job não está no merge com a principal ({str(exige)[:10]}); o job mudou de máquina?")
    revisor = None
    if isinstance(task.get("revisor"), dict):
        # O Revisor junto com os gates (paralelo.py), sobre uma cópia do que o agente deixou.
        try:
            # Com o smoke, ele espera o smoke passar (_step_gates chama comecar antes dos testes).
            revisor = paralelo.Revisor(task, repo, log, steps.step_critique, adiar=bool(task.get("smoke_antes")))
            steps.subpasso(log, "revisor", "rodando")
        except Exception as e:  # noqa: BLE001 - sem a cópia, a revisão vem depois da evidência
            log(f"[worker] o Revisor em paralelo não começou: {e}")
            steps.subpasso(log, "revisor", "falhou")
    antes = gravados_gates.foto(repo)
    try:
        result = steps._step_gates(task, log, upload, ao_smoke=revisor.comecar if revisor is not None else None,
                                   ao_falhar=revisor.gate_falhou if revisor is not None else None)
    except BaseException:
        if revisor is not None:
            revisor.parar()
        raise
    finally:
        desfeitos = gravados_gates.desfazer(repo, antes, log)
    if desfeitos and isinstance(result, dict):
        result["gravados_desfeitos"] = desfeitos
    if task.get("integrar") and isinstance(result, dict):
        result["integrar"] = trem.lida(repo)
    if isinstance(task.get("ler_arquivos"), list) and isinstance(result, dict):
        # O orquestrador confere o que só ele sabe validar (o backlog do planejamento, grafo_gates.backlog_do_plano).
        result["arquivos"] = {p: _ler(repo, p) for p in task["ler_arquivos"][:5] if isinstance(p, str)}
    if isinstance(task.get("revisor"), dict) and isinstance(result, dict):
        result["revisao"] = revisor.fim(bool(result.get("ok"))) if revisor is not None else {"erro": "a cópia da pasta não foi feita"}
        rv = result["revisao"] if isinstance(result["revisao"], dict) else {}
        steps.subpasso(log, "revisor", "ok" if rv.get("veredito") in ("aprovar", "mudar") else "falhou")
    return result


def _ler(repo: str, caminho: str, limite: int = 200_000) -> str | None:
    """Um arquivo versionado da pasta do job, em texto, ou None (não existe, fora da pasta ou grande demais)."""
    full = os.path.realpath(os.path.join(repo, caminho))
    if not full.startswith(os.path.realpath(repo) + os.sep) or not os.path.isfile(full) or os.path.getsize(full) > limite:
        return None
    with open(full, encoding="utf-8", errors="replace") as f:
        return f.read()


def _step_gates(task: dict, log: steps.Log, upload: Callable[[str, str, str], None],
                ao_smoke: Callable[[dict | None], None] | None = None, ao_falhar: Callable[[str], None] | None = None) -> dict:
    """ao_smoke: o que roda quando o smoke passou ou não há smoke, antes dos testes (o Revisor em paralelo adiado).
    ao_falhar: o que roda assim que um gate (ou um grupo de testes) falha, com o nome dele (o Revisor em paralelo para)."""
    repo = steps.workdir(task)
    cmake_velho.limpar([repo, os.environ.get("VVBUILDER_BUILD_CACHE", "")], log)  # build do code com ferramenta que sumiu
    if (task.get("repo") or {}).get("swe"):  # instância do SWE-bench: sem o contrato nem o vvbuilder.json (swe.py)
        from . import swe
        return swe.gates(task, repo, log)
    project = steps.project_of(task)
    ws_rel = project.get("workspace", "vvpost")
    env_id = project.get("environment", "vvbuilder")
    gates: dict[str, Any] = {}

    if task["job"].get("merge_from"):
        left = steps.conflict_markers(repo)
        log(f"== Gate 0: conflitos do merge de {task['job']['merge_from']} resolvidos" + (f": ainda com marcadores em {', '.join(left)}" if left else ""))
        gates["merge_conflicts"] = {"ok": not left, "output": "\n".join(left) or "nenhum marcador de conflito"}
    elif (pendente := steps.conflitos_pendentes(repo)) and pendente[0]:
        # O trabalho do job foi aplicado em três vias sobre a principal nova (passo_repo._tres_vias): com marcador, o
        # resto dos gates não diz nada; o Fixer resolve na base certa.
        left, info = pendente
        log(f"== Gate 0: conflito com a principal ({str(info.get('de'))[:10]} → {str(info.get('para'))[:10]}): ainda com marcadores em {', '.join(left)}")
        gates["merge_conflicts"] = {"ok": False, "output": (
            f"A principal andou ({str(info.get('de'))[:10]} → {str(info.get('para'))[:10]}) e mudou os mesmos trechos deste job. O trabalho "
            "do job já está aplicado sobre a principal nova; resolva os marcadores de conflito (<<<<<<< ======= >>>>>>>) "
            "juntando as duas versões, sem desfazer o que entrou na principal, nestes arquivos:\n" + "\n".join(left))}
        return steps.finish_gates(task, gates)

    log("== Gate 1: contrato no VVPost (validate + lint)")
    code, out = steps.run(["node", steps.CLI, "validate", "--workspace", ws_rel, "--lint"], repo, log, timeout=300)
    gates["contract_lint"] = {"ok": code == 0, "exitCode": code, **steps.saida_gate(repo, "contract_lint", out)}
    if code != 0 and ao_falhar is not None:
        ao_falhar("contract_lint")

    try:
        spec = manifest.load(repo)
    except manifest.ManifestError as e:
        log(f"[gates] {e}")
        gates["manifest"] = {"ok": False, "output": str(e)}
        return steps.finish_gates(task, gates)
    steps.vagas_da_principal(spec, task.get("vagas_da_principal"), log)
    if adiados := trem.adiar_lote(spec, task, log):
        gates["lote"] = {"ok": True, "output": f"trem de merge: {', '.join(adiados)} roda(m) no lote, não aqui", "adiados": adiados}
    if spec.forma:
        log("== Gate 1b: forma do código (teto por arquivo e mapa)")
        ok, out = forma.conferir(repo, spec.forma)
        log(f"[gates] {out}")
        gates["forma"] = {"ok": ok, **steps.saida_gate(repo, "forma", out)}
        if not ok and ao_falhar is not None:
            ao_falhar("forma")
    port = steps.free_port()
    ctx = manifest.Context(port)
    token = os.environ.get("DEMO_API_TOKEN", "")
    if spec.source != manifest.FILE and spec.app:
        spec.app.env["API_TOKEN"] = token
        spec.contract_secrets = {"API_TOKEN": token}
    masked: steps.Log = lambda line: log(ctx.mask(line))
    log(f"[gates] como testar e subir: {spec.source}")
    try:
        services = manifest.start_services(spec, ctx, masked)
    except manifest.ManifestError as e:
        log(f"[gates] {e}")
        gates["services"] = {"ok": False, "output": str(e)}
        return steps.finish_gates(task, gates)
    try:
        for i, s in enumerate(spec.setup):
            log(f"== Preparação {i + 1}")
            code, out = steps.run(ctx.command(s), repo, masked, env=ctx.env(s), timeout=s.timeout)
            if code != 0:
                gates["setup"] = {"ok": False, "exitCode": code, **steps.saida_gate(repo, "setup", ctx.mask(out))}
                return steps.finish_gates(task, gates)

        try:
            sm = steps.smoke_do_item(task, spec) if task.get("smoke_antes") else None
        except manifest.ManifestError as e:
            gates["smoke"] = {"ok": False, "output": str(e)}
            steps.subpasso(log, "smoke", "falhou")
            return steps.finish_gates(task, gates)
        if sm:
            # A evidência barata antes da suíte (esteira nova smoke_antes): o que ela já mostra que não alcançou vai ao
            # Fixer sem os testes nem o contrato (DW3, job 417: a suíte inteira rodou com a evidência dizendo nao_alcancado).
            steps.subpasso(log, "smoke", "rodando")
            gates["smoke"] = steps.smoke_do_gate(repo, sm, ctx, masked)
            steps.subpasso(log, "smoke", "ok" if gates["smoke"]["ok"] else "falhou")
            if not gates["smoke"]["ok"]:
                log("[gates] o smoke não passou: os testes e o contrato ficam para depois da correção")
                return steps.finish_gates(task, gates)
        elif task.get("smoke_antes"):
            steps.subpasso(log, "smoke", "pulado")  # nem o vvbuilder.json nem o item têm smoke
        if ao_smoke is not None:
            ao_smoke(gates.get("smoke"))
        if spec.test:
            steps.subpasso(log, "testes", "rodando")
            gates["tests"] = steps.testes_do_gate(task, repo, spec, ctx, masked, ao_falhar=ao_falhar)
            steps.subpasso(log, "testes", "ok" if gates["tests"]["ok"] else "falhou")
            if not gates["tests"]["ok"] and ao_falhar is not None:
                ao_falhar("tests")

        gates["contract_run"], shots = steps.contract_against_app(task, project, repo, ws_rel, env_id, port, spec, ctx, masked, upload)
        if shots is not None:
            gates["screenshots"] = shots
    finally:
        for svc in services:
            svc.stop()
    return steps.finish_gates(task, gates)


def smoke_do_item(task: dict, spec: manifest.Manifest) -> dict | None:
    """O smoke deste item: o "smoke" do item no backlog (task["smoke_item"]) por cima do do vvbuilder.json, ou só um dos
    dois; None sem nenhum. O do item que não se lê vira o erro do gate (ManifestError)."""
    if isinstance(task.get("smoke_item"), dict):
        return manifest.ler_smoke(task["smoke_item"], "o smoke do item no backlog", spec.smoke)
    return spec.smoke


def smoke_do_gate(repo: str, sm: dict, ctx: manifest.Context, log: steps.Log) -> dict[str, Any]:
    """O smoke: o comando curto e os JSONs de evidência que ele grava. Falha quando o comando sai com erro ou quando um
    desses JSONs traz no campo (padrão "resultado") um dos valores de falha_se (padrão nao_alcancado)."""
    log(f"== Gate 2a: smoke, a evidência barata antes dos testes ({' '.join(sm['step'].command)})")
    inicio = time.time()
    vigia = SmokeParado(sm) if sm.get("parado_s") else None
    try:
        code, out = steps.run(ctx.command(sm["step"]), repo, log, env=ctx.env(sm["step"]), timeout=sm["step"].timeout,
                              **({"on_line": vigia.linha, "stop": vigia.check} if vigia else {}))
    except steps.LimitReached as e:
        assert vigia is not None
        saida = ctx.mask(vigia.ultimo_estado(str(e), repo, sm.get("evidencia") or []))
        return {"ok": False, "exitCode": None, "parado": str(e), **steps.saida_gate(repo, "smoke", saida)}
    achados, gravados = [], []
    for padrao in sm.get("evidencia") or []:
        for caminho in sorted(globmod.glob(os.path.join(repo, padrao), recursive=True)):
            # Só o que o smoke acabou de gravar: o JSON de outro item que ficou na pasta não decide este.
            if not os.path.isfile(caminho) or os.path.getmtime(caminho) < inicio - 1:
                continue
            gravados.append(os.path.relpath(caminho, repo))
            try:
                with open(caminho, encoding="utf-8") as f:
                    valor = json.load(f).get(sm["campo"])
            except (OSError, ValueError, AttributeError):
                continue
            if isinstance(valor, str) and valor in sm["falha_se"]:
                achados.append(f"{os.path.relpath(caminho, repo)}: {sm['campo']} = {valor}")
    saida = ctx.mask(out)
    if achados:
        saida += "\n\nA evidência do smoke diz que o critério não foi alcançado:\n" + "\n".join(f"- {a}" for a in achados)
    # O que o smoke gravou nesta rodada (os JSONs e o que ficou ao lado deles, como os quadros): o Revisor em paralelo lê
    # isto, e não a evidência que o Fixer deixou de uma rodada anterior (paralelo.Revisor.comecar).
    return {"ok": code == 0 and not achados, "exitCode": code, **({"nao_alcancado": achados} if achados else {}),
            "evidencias": gravados[:50], "inicio": inicio, **steps.saida_gate(repo, "smoke", saida)}


class SmokeParado:
    """O smoke que não progride (smoke.parado_s): sem linha da saída que case com smoke.progresso (sem ela, qualquer
    linha) em parado_s, o stop do util.run devolve o motivo e o processo para. O relógio começa no primeiro progresso:
    antes dele (a build e a subida do smoke) vale só o timeoutSeconds (DW3, 05/11: o gates-14 do 423 morreu aos 90 s
    recompilando o módulo do duelo, antes do primeiro /moves). Guarda a cauda da saída e a última linha de progresso,
    para a saída do gate mostrar onde ele parou."""

    def __init__(self, sm: dict):
        self.parado_s = int(sm["parado_s"])
        self.padrao = re.compile(sm["progresso"]) if sm.get("progresso") else None
        self.ultimo: float | None = None
        self.ultima_linha = ""
        self.cauda: list[str] = []

    def linha(self, line: str) -> list[str]:
        self.cauda.append(line)
        del self.cauda[:-60]
        if self.padrao is None or self.padrao.search(line):
            self.ultimo, self.ultima_linha = time.monotonic(), line
        return [line]

    def check(self) -> str | None:
        if self.ultimo is None:
            return None
        parado = time.monotonic() - self.ultimo
        if parado > self.parado_s:
            return f"o smoke ficou {int(parado)} s sem progresso (parado_s {self.parado_s}" + (
                f", progresso /{self.padrao.pattern}/)" if self.padrao else ", nenhuma linha na saída)")
        return None

    def ultimo_estado(self, motivo: str, repo: str, evidencia: list[str]) -> str:
        partes = [f"[gates] {motivo}: parado antes do teto, o item vai ao Fixer com o último estado abaixo.",
                  "Último progresso: " + (self.ultima_linha[:2000] or "nenhum desde o começo"),
                  "Fim da saída:", *self.cauda]
        for padrao in evidencia:
            for caminho in sorted(globmod.glob(os.path.join(repo, padrao), recursive=True))[:5]:
                try:
                    with open(caminho, encoding="utf-8", errors="replace") as f:
                        partes += [f"Evidência agora, {os.path.relpath(caminho, repo)}:", f.read(8000)]
                except OSError:
                    continue
        return "\n".join(partes)


def acertos_do_cache(task: dict, repo: str, spec: manifest.Manifest, log: steps.Log) -> dict[str, dict] | None:
    """Os grupos já aprovados (cache_gates.py), ou None para rodar o comando inteiro: cache desligado, sem grupos ou
    a primeira passada de um gate completo (o item que fecha um marco e o último do projeto). Nas rodadas de correção do
    gate completo o cache vale para achar a falha mais cedo, e a passada que passa roda a suíte inteira (gates).
    No sandbox o worker já consultou (_cache_gates);
    no modo processo a consulta é aqui, e as chaves ficam em _cache_chaves para o worker gravar depois."""
    modo = task.get("cache_gates")
    if not spec.test or not spec.grupos or modo not in ("ligado", "completo"):
        return None
    if modo == "completo" and not int(task.get("iteration") or 0):
        log("[gates] cache dos testes: este item fecha um marco (ou é o último), então roda tudo, sem cache")
        return None
    if modo == "completo" and "_cache_gates" in task and not task["_cache_gates"]:
        return None  # nada reaproveitável: direto a suíte inteira
    if "_cache_gates" in task:
        return task["_cache_gates"] or {}
    if os.environ.get("VVBUILDER_INSIDE_SANDBOX"):
        return {}  # sem a consulta do worker, roda todos os grupos
    chaves, acertos = cache_gates.consultar(repo, [g["raw"] for g in spec.grupos], entrada.local(task))
    task["_cache_chaves"] = chaves
    return acertos


def vagas_da_principal(spec: manifest.Manifest, principal: object, log: steps.Log) -> None:
    """O maximo_no_worker de cada grupo passa a ser o menor entre o da branch e o da principal (o orquestrador manda o da
    principal em vagas_da_principal): a branch de antes do limite rodava o grupo pesado sem ele (DW3, 04/11)."""
    if not isinstance(principal, dict):
        return
    for g in spec.grupos:
        m = principal.get(g["nome"])
        if not isinstance(m, int) or isinstance(m, bool) or not 1 <= m <= 8:
            continue
        atual = int(g.get("maximo_no_worker") or 0)
        if not atual or m < atual:
            g["maximo_no_worker"] = m
            log(f"[gates] {g['nome']}: maximo_no_worker {m}, o da principal" + (f" (a branch diz {atual})" if atual else " (a branch não tem)"))


def testes_do_gate(task: dict, repo: str, spec: manifest.Manifest, ctx: manifest.Context, log: steps.Log,
                   ao_falhar: Callable[[str], None] | None = None) -> dict[str, Any]:
    """O gate 2: grupo a grupo com o cache, ou o comando inteiro. Na rodada de correção de um gate completo, os grupos que
    mudaram rodam primeiro (a falha aparece sem esperar o resto) e, se passam, a suíte inteira roda sem cache."""
    acertos = steps.acertos_do_cache(task, repo, spec, log)
    if acertos is None:
        return steps.testes_inteiros(repo, spec, ctx, log, ao_falhar=ao_falhar)
    tests = steps.testes_por_grupo(repo, spec, ctx, log, acertos, ao_falhar=ao_falhar)
    if task.get("cache_gates") != "completo" or not tests["ok"]:
        return tests
    log("[gates] os grupos que mudaram passaram; o gate completo roda agora a suíte inteira, sem cache")
    rodados = {n: g for n, g in tests["grupos"].items() if not g.get("reaproveitado")}
    return {**steps.testes_inteiros(repo, spec, ctx, log, ao_falhar=ao_falhar), "grupos": rodados, "incremental": True}


def testes_inteiros(repo: str, spec: manifest.Manifest, ctx: manifest.Context, log: steps.Log,
                    ao_falhar: Callable[[str], None] | None = None) -> dict[str, Any]:
    if spec.grupos and spec.adiados:
        # Os grupos de lote ficaram para o trem (trem.adiar_lote): o test.command rodaria eles também.
        log(f"== Gate 2: a suíte do item pelos {len(spec.grupos)} grupo(s), sem os de lote ({', '.join(spec.adiados)})")
        return steps.testes_por_grupo(repo, spec, ctx, log, {}, ao_falhar=ao_falhar)
    if spec.grupos and spec.grupos_paralelo > 1:
        # Com test.paralelo, a suíte inteira é a soma dos grupos, rodados juntos e sem cache: o test.command, um por vez,
        # levava a soma dos tempos (vvpost/docs/vvbuilder-json.md, "Cache dos testes entre itens de um projeto").
        log(f"== Gate 2: a suíte inteira pelos {len(spec.grupos)} grupo(s), sem cache (test.paralelo {spec.grupos_paralelo})")
        return steps.testes_por_grupo(repo, spec, ctx, log, {}, ao_falhar=ao_falhar)
    log(f"== Gate 2: testes do projeto ({' '.join(spec.test.command)})")
    code, out = steps.run(ctx.command(spec.test), repo, log, env=ctx.env(spec.test), timeout=spec.test.timeout)
    return {"ok": code == 0, "exitCode": code, **steps.saida_gate(repo, "tests", ctx.mask(out))}


def testes_por_grupo(repo: str, spec: manifest.Manifest, ctx: manifest.Context, log: steps.Log, acertos: dict[str, dict],
                     ao_falhar: Callable[[str], None] | None = None) -> dict[str, Any]:
    """O gate de testes grupo a grupo, pulando os que o worker achou no cache com a mesma chave. Com test.paralelo > 1,
    até tantos grupos rodam juntos (DW3, 03/11: m2, rede, resto e spike somavam ~450 s por rodada); cada um com o seu
    comando, a sua saída (as linhas ao vivo com o nome do grupo na frente) e o seu resultado, na ordem do manifesto."""
    grupos: dict[str, dict] = {}
    saidas: dict[str, str] = {}
    rodar = []
    for g in spec.grupos:
        if g["nome"] in acertos:
            a = acertos[g["nome"]]
            log(f"== Gate 2 ({g['nome']}): reaproveitado do job #{a.get('job')} (mesmos arquivos, {a.get('segundos')} s poupados)")
            grupos[g["nome"]] = {"ok": True, "reaproveitado": a.get("job"), "segundos": a.get("segundos")}
            saidas[g["nome"]] = f"{g['nome']}: reaproveitado do job #{a.get('job')}"
        else:
            rodar.append(g)
    largura = max(1, min(int(spec.grupos_paralelo or 1), len(rodar) or 1))

    def um(g: dict) -> None:
        log(f"== Gate 2 ({g['nome']}): {' '.join(g['step'].command)}")
        inicio = time.time()
        with vagas.do_grupo(g["nome"], int(g.get("maximo_no_worker") or 0), log):
            rodou = time.time()
            code, out = steps.run(ctx.command(g["step"]), repo, log, env=ctx.env(g["step"]), timeout=g["step"].timeout,
                            prefix=f"[{g['nome']}] " if largura > 1 else "")
        limpa = ctx.mask(out)
        grupos[g["nome"]] = {"ok": code == 0, "exitCode": code, "segundos": round(time.time() - rodou, 1),
                             **({"espera_vaga": round(rodou - inicio, 1)} if rodou - inicio >= 1 else {}),
                             **({} if code == 0 else falha_do_grupo(limpa))}
        saidas[g["nome"]] = f"== {g['nome']} (saiu com {code})\n{limpa}"
        if code != 0 and ao_falhar is not None:
            ao_falhar(f"tests/{g['nome']}")  # o grupo que falha reprova o gate: não espera os outros grupos

    if largura == 1:
        for g in rodar:
            um(g)
    else:
        log(f"== Gate 2: {len(rodar)} grupo(s), {largura} por vez (test.paralelo)")
        aplicar = steps.contexto_da_thread()

        def na_thread(g: dict) -> None:
            aplicar()
            um(g)
        with concurrent.futures.ThreadPoolExecutor(max_workers=largura, thread_name_prefix="gate-grupo") as pool:
            futuros = [pool.submit(na_thread, g) for g in rodar]
            erro = None
            for f in futuros:
                try:
                    f.result()
                except BaseException as e:  # noqa: BLE001 - o cancelamento ou a pausa de um grupo vale para o gate
                    erro = erro or e
            if erro is not None:
                raise erro
    ordem = [g["nome"] for g in spec.grupos]
    grupos = {n: grupos[n] for n in ordem if n in grupos}
    ok = all(g["ok"] for g in grupos.values())
    poupados = sum(float(g.get("segundos") or 0) for g in grupos.values() if g.get("reaproveitado"))
    # largura: quantos grupos rodaram juntos (dividem as CPUs do sandbox); a curva tempo × núcleos do orquestrador
    # (curvas.py) usa CPUs/largura como os núcleos de cada grupo.
    return {"ok": ok, "exitCode": 0 if ok else 1, "grupos": grupos, "largura": largura,
            "cache": {"acertos": sum(1 for g in grupos.values() if g.get("reaproveitado")), "segundos_poupados": round(poupados, 1)},
            **steps.saida_gate(repo, "tests", "\n\n".join(saidas[n] for n in ordem if n in saidas))}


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
            if steps.INFRA.search(line) or imagem_quebrada(line, repo):
                return f"{name}: {line.strip()[:300]!r}" if "\r" in line else f"{name}: {line.strip()[:300]}"
    return None


def finish_gates(task: dict, gates: dict[str, Any]) -> dict:
    ok = all(g["ok"] for g in gates.values())
    try:
        repo = steps.workdir(task)
    except Exception:  # noqa: BLE001 - sem a pasta, só o padrão do ambiente decide
        repo = None
    if not ok and (infra := steps.infra_failure(gates, repo)):
        steps.audit(task, "gates.infra", iteration=task.get("iteration", 0), gates={k: v["ok"] for k, v in gates.items()})
        raise steps.InfraFailed(f"infraestrutura: o gate falhou por causa do ambiente do worker, não do código ({infra}). "
                          "Corrija o worker e retome o job; o Fixer não roda.")
    steps.audit(task, "gates.passed" if ok else "gates.failed", iteration=task.get("iteration", 0),
          gates={k: v["ok"] for k, v in gates.items()}, runId=gates.get("contract_run", {}).get("runId"))
    return {"ok": ok, "gates": gates}


def contract_against_app(task: dict, project: dict, repo: str, ws_rel: str, env_id: str, port: int, spec: manifest.Manifest,
                         ctx: manifest.Context, log: steps.Log, upload: Callable[[str, str, str], None]) -> tuple[dict, dict | None]:
    """O contrato e, com a aplicação ainda de pé, as capturas de tela que o agente pediu (screenshots.py)."""
    # Workspace sem nada para rodar (repositório de vídeo, biblioteca): o `vvpost run` sai com "nada para rodar" e o gate
    # não tem o que provar. Sem app, só passa assim; com app, a aplicação sobe do mesmo jeito, para as capturas.
    contratos = arquivos_de_contrato(os.path.join(repo, ws_rel))
    if spec.app is None:
        log("== Gate 3: sem app no vvbuilder.json" + (f": {len(contratos)} arquivo(s) de contrato sem aplicação" if contratos else ", sem contrato: nada a rodar"))
        if contratos:
            return {"ok": False, "output": f"O workspace tem contrato ({', '.join(contratos[:10])}) e o {manifest.FILE} não declara app "
                                           "(o comando que sobe a aplicação). Declare app ou tire os cenários que pedem uma aplicação no ar."}, None
        return {"ok": True, "output": f"o {manifest.FILE} não declara app e o workspace não tem contrato", "pulado": True}, None
    log("== Gate 3: cenários do contrato contra a aplicação rodando")
    # A saída da aplicação vai para um arquivo e vira o log da aplicação desta rodada no painel.
    app_log_path = os.path.join(repo, "..", f"app-{task.get('iteration', 0)}.log")
    app_log = open(app_log_path, "w", encoding="utf-8")
    log(f"[gates] subindo a aplicação ({' '.join(spec.app.command)}) na porta {port}")
    app = subprocess.Popen(ctx.command(spec.app), cwd=repo, env={**steps.child_env(), **ctx.env(spec.app)},
                           stdout=app_log, stderr=subprocess.STDOUT, text=True)
    secrets_values = {k: ctx.render(v) for k, v in spec.contract_secrets.items()}
    secrets_values = segredos_vvpost.juntar(task, os.path.join(repo, ws_rel), env_id, secrets_values, ctx.secret_values, log)
    try:
        if not manifest.wait_health(f"http://127.0.0.1:{port}{spec.health}", lambda: app.poll() is None, spec.start_timeout):
            log(f"[gates] a aplicação não respondeu {spec.health} na porta {port} (veja o log da aplicação desta rodada)")
            return {"ok": False, "output": "a aplicação não subiu\n" + ctx.mask(steps.tail(app_log_path))}, None
        # O runner é registrado por projeto no tenant.json; projeto sem runner roda o contrato no CLI local. Na máquina
        # pareada pela ponte do tenant, o runner fica no servidor e não alcança a aplicação que sobe aqui: CLI local.
        if not contratos:
            log("[gates] o workspace não tem contrato (nem conector nem fluxo): nada a rodar, só as capturas")
            contract = {"ok": True, "output": "o workspace não tem contrato: nada a rodar", "pulado": True}
        # O runner recebe só o JSON antigo (workspace_files): o workspace em .obk roda no CLI local até ele aprender o formato.
        elif (steps.tenant() is not None and project.get("runner") and os.environ.get("TENANT_PONTE", "").lower() != "true"
              and not any(c.endswith(".obk") for c in contratos)):
            contract = steps.contract_on_runner(task, project, repo, ws_rel, env_id, port, log, secrets_values)
        else:
            contract = steps.contract_local(repo, ws_rel, env_id, port, secrets_values, log)
        return contract, screenshots.capture(repo, f"http://127.0.0.1:{port}", log, upload)
    finally:
        app.terminate()
        try:
            app.wait(5)
        except subprocess.TimeoutExpired:
            app.kill()
        app_log.close()
        upload(f"app-{task.get('iteration', 0)}.log", "app-log", ctx.mask(steps.tail(app_log_path, 300_000)) or "(a aplicação não escreveu nada)")


def tail(path: str, size: int = 4000) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()[-size:]
    except OSError:
        return ""


def contract_on_runner(task: dict, project: dict, repo: str, ws_rel: str, env_id: str, port: int, log: steps.Log,
                       generated: dict[str, str] | None = None) -> dict:
    t = steps.tenant()
    assert t is not None
    files = steps.workspace_files(os.path.join(repo, ws_rel))
    env_file = f"environments/{env_id}.env.json"
    host = os.environ.get("WORKER_PUBLIC_HOST") or socket.gethostname()
    if env_file in files:
        variables = files[env_file]["variables"]
        variables["BASE_URL"] = {"type": "string", "value": f"http://{host}:{port}"}
        # Segredos gerados nesta rodada (a senha do admin de um banco descartável) não estão no broker:
        # vão como valor da execução e morrem com a aplicação. Os do broker continuam vindo de lá.
        for name, value in (generated or {}).items():
            if name != "API_TOKEN" and value:
                variables[name] = {"type": "string", "value": value}
    run_id = t.start_run(project["key"], files, [env_id], project.get("runner", {}).get("labels"))
    log(f"[tenant] execução #{run_id} na fila do Control Plane (projeto {project['key']}); o Execution Runner pega e roda o CLI")
    after = 0
    status: dict = {}
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        for ev in t.run_events(run_id, after):
            after = max(after, int(ev.get("seq", ev.get("id", after))))
            for line in (ev.get("data") or {}).get("lines", []) or []:
                log(f"[runner] {line}")
        status = t.run(run_id)
        if status["run"]["status"] not in ("queued", "running"):
            break
        time.sleep(1.5)
    for ev in t.run_events(run_id, after):
        for line in (ev.get("data") or {}).get("lines", []) or []:
            log(f"[runner] {line}")
    run_info = status.get("run", {})
    report = status.get("report") or {}
    log(f"[tenant] execução #{run_id}: {run_info.get('status')} (saída {run_info.get('exitCode')})")
    return {"ok": run_info.get("status") == "passed", "runId": run_id, "status": run_info.get("status"),
            "exitCode": run_info.get("exitCode"), "summary": report.get("summary") or report.get("totals"), "report": report, "via": "runner"}


def prontidao(repo: str, ws_rel: str, env_id: str, port: int, secrets: str, log: steps.Log) -> str:
    """O vvpost doctor antes dos cenários (docs/readiness.md do VVPost): todos os bloqueios do ambiente de uma vez (segredo
    sem valor, variável que falta, API que não abre conexão). Devolve o relatório só quando há bloqueio; um CLI antigo,
    sem o comando, não muda nada."""
    try:
        code, out = steps.run(["node", steps.CLI, "doctor", "--workspace", ws_rel, "--env", env_id, "--var", f"BASE_URL=http://127.0.0.1:{port}",
                               "--secrets", secrets], repo, log, timeout=60)
    except (OSError, ValueError):
        return ""
    if code != 2 or not out.lstrip().startswith("Workspace "):
        return ""
    return f"Prontidão do ambiente antes dos cenários (vvpost doctor):\n{out.strip()}"


def contract_local(repo: str, ws_rel: str, env_id: str, port: int, values: dict[str, str], log: steps.Log) -> dict:
    secrets = os.path.join(repo, "..", "secrets.json")
    with open(secrets, "w") as f:
        json.dump({env_id: values}, f)
    os.chmod(secrets, 0o600)
    report = os.path.join(repo, "..", "contract-report.json")
    pronto = prontidao(repo, ws_rel, env_id, port, secrets, log)
    code, out = steps.run(["node", steps.CLI, "run", "--workspace", ws_rel, "--env", env_id, "--var", f"BASE_URL=http://127.0.0.1:{port}",
                     "--secrets", secrets, "--json", report, "--no-color"], repo, log, timeout=600)
    os.remove(secrets)
    if code != 0 and pronto:
        # O Fixer lê primeiro o que o ambiente não tinha: um cenário que falhou por isso não é defeito do código.
        out = f"{pronto}\n\n{out}"
    data = json.load(open(report)) if os.path.exists(report) else {}
    return {"ok": code == 0, "exitCode": code, "summary": data.get("summary"), "report": data, **steps.saida_gate(repo, "contract_run", out), "via": "local"}

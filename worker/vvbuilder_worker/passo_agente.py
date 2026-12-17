"""Os passos do Planner, da análise de erro e do Revisor (as passadas, a conferência visual e a de segurança)."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess

from . import cobertura, conflito_gerente, esquemas, guia, mapa, mecanismos, notas_gerente, passagem, revisao, simulated, steps, visao


# O kit cli-relay (kits/cli-relay): um chat com MCP conduz o passo.
RELAY = "acp-relay"


# ---------------------------------------------------------------- passos do agente

def step_plan(task: dict, log: steps.Log) -> dict:
    job = task["job"]
    repo = steps.workdir(task)
    if job["agent"] == "simulado" and task.get("bench_simulado") is not None:
        text = simulated.bench_plan(job.get("issue", ""), log)
    elif job["agent"] == "simulado":
        text = simulated.plan(repo, log, job.get("issue", ""))
    else:
        # O mapa do repositório (mapa.py) poupa as voltas de listar pastas e abrir arquivos para se achar.
        prompt = steps.com_entrada(mapa.with_map(task["prompt"], repo, mecanismos.ligado(task, "mapa")), task)
        # Os nomes da issue que o repositório não tem (cobertura.py): o Planner decide se são novos, outro nome ou dúvida.
        prompt = cobertura.com_cobertura(prompt, repo, job.get("issue", ""), mecanismos.ligado(task, "cobertura"), log)
        # O que já está na pasta antes do plano (a tentativa anterior do item, herdada do checkpoint) volta depois do reset.
        steps.git(["add", "-A"], repo)
        antes = steps.git(["diff", "--cached", "--binary", "HEAD"], repo)
        # A ponta da branch do job antes do plano: os commits que o job já tem ficam (o replan depois de um Fixer sem
        # diff não descarta nada), e um commit do Planner sai com o reset.
        ponta = steps.git(["rev-parse", "HEAD"], repo).strip()
        code, out = steps.run_agent(job["agent"], prompt, repo, steps.mcp_server(task, repo, log), log, model=job.get("model"), effort=job.get("esforco"), externos=steps.mcp_externos(task),
                              limits=task.get("limits"), step=steps.tools_step(task), envelope=steps.envelope_step(task))
        if code == -signal.SIGKILL and out.strip():
            # O tempo acabou depois das continuações: o plano que saiu até ali segue, com o aviso, em vez de o job morrer.
            log("[worker] o plano chegou no tempo máximo depois das continuações; segue o que o Planner escreveu até ali")
            out = f"{out.rstrip()}\n\n(O Planner chegou no tempo máximo do passo; o plano acima pode estar incompleto.)"
        elif code != 0:
            raise RuntimeError(f"O agente saiu com {code} no plano" + (" (tempo esgotado, sem plano escrito)" if code == -signal.SIGKILL else ""))
        text = out
        # O plano não muda o repositório.
        steps.git(["reset", "-q", "--hard", ponta], repo)
        if antes and steps._aplicar(repo, antes).returncode != 0:
            log("[worker] o que estava na pasta antes do plano não voltou limpo; o Coder começa da base")
        steps.git(["clean", "-qfd"], repo)
    steps.audit(task, "plan.done")
    return {"plan": text}


def step_analyze(task: dict, log: steps.Log) -> dict:
    """Erro de log, incidente ou alerta de telemetria do VVCloud: o agente lê o sinal e o código e responde se é defeito
    (com a issue), problema de operação (com a issue de operação) ou nada a fazer. Não muda nada."""
    job = task["job"]
    repo = steps.workdir(task)
    if job["agent"] == "simulado":
        result = simulated.analyze(job.get("issue", ""))
    else:
        code, out = steps.run_agent(job["agent"], notas_gerente.com_notas(task["prompt"], task), repo, steps.mcp_server(task, repo, log), log, timeout=1500,
                              model=job.get("model"), effort=job.get("esforco"), externos=steps.mcp_externos(task), limits=task.get("limits"),
                              step=steps.tools_step(task), envelope=steps.envelope_step(task), schema=esquemas.de("analyze"))
        if code != 0:
            raise RuntimeError(f"O agente saiu com {code} na análise")
        steps.git(["reset", "-q", "--hard"], repo)
        steps.git(["clean", "-qfd"], repo)
        result = steps.last_json(out)
    issue = bool(result.get("bug")) or bool(result.get("ops"))
    if not isinstance(result.get("bug"), bool) or (issue and not (str(result.get("title", "")).strip() and str(result.get("body", "")).strip())):
        raise RuntimeError(f"A análise não veio no formato pedido: {json.dumps(result, ensure_ascii=False)[:500]}")
    steps.audit(task, "analysis.done", bug=result["bug"], ops=bool(result.get("ops")))
    # No formato estrito (esquemas.py), o campo que não se aplica vem null: fica de fora, como antes.
    return {k: result[k] for k in ("bug", "ops", "title", "body", "reason") if result.get(k) is not None}


# Duas passadas (task["passadas"] = 2, graph.REVISOR_PASSADAS no orquestrador): a primeira só no que bloqueia o merge,
# a segunda nas categorias de qualidade sabendo o que já foi apontado. No ReviewBench, o prompt amplo numa passada só achou
# mais problema de qualidade mas perdeu defeito grave (recall de high de 64 para 45%); dividido, voltou a 66% sem perder o resto.
FOCO_1 = ("Esta é a primeira de duas passadas. Fique só nas categorias 1 a 4 (issue, defeito, segurança, confiabilidade): "
          "o que deve impedir o merge, bloqueante e importante primeiro. Outro revisor cobre as categorias 5 a 7 e os "
          "achados menores depois de você; não gaste tempo com eles. Passe por todos os arquivos mudados e siga cada "
          "mudança arriscada até quem a chama antes de reportar.\n\n")


FOCO_LEVE = ("Revisão leve: a mudança é pequena e o diff abaixo é tudo o que você precisa. Leia só os arquivos do diff "
             "(sem shell nem busca no repositório inteiro) e fique no que deve impedir o merge: categorias 1 a 4 e teste "
             "faltando. Responda logo, em poucos turnos.\n\n")


def foco_2(achados: list) -> str:
    feitos = "\n".join(f"- {f.get('arquivo') or '?'}:{f.get('linha') or 0}: {str(f.get('texto') or '')[:200]}" for f in achados) or "- (nada)"
    return ("Esta é a segunda passada sobre a mesma mudança. Outro revisor já apontou os achados abaixo: não repita nenhum, "
            "nem com outras palavras. Gaste esta passada no que a primeira costuma deixar passar: API e arquitetura (5), "
            "testes (6), manutenção, documentação e acessibilidade (7), e os problemas menores de qualquer categoria. Todo "
            "arquivo mudado conta, inclusive testes, documentação e configuração. Reporte só achados novos, cada um conferido "
            "no código; o veredito é \"mudar\" só se um achado seu impedir o merge.\n\nJá apontado:\n" + feitos + "\n\n")


# A revisão leve forçada pelo tamanho do diff (orquestrador grafo_revisao.enxuta_de_cara) lê um arquivo por turno: o teto
# fixo de 12 não cabia (vídeo, job 648: 3.025 linhas, o MiniMax parou em 14 e 19 turnos, e por tempo nos 600 s). O teto
# passa a ser o número de arquivos do diff mais LEVE_FOLGA, e o tempo LEVE_FORCADO_TIMEOUT.
LEVE_FOLGA = 8
LEVE_FORCADO_TIMEOUT = 1500


def leve_do_tamanho(task: dict, diff: str) -> dict:
    arquivos = len(re.findall(r"^diff --git ", diff or "", re.M))
    teto = max(int(task.get("revisor_leve_turnos") or 12), arquivos + LEVE_FOLGA)
    return {**task, "revisor_leve_turnos": teto}


def _revisar(agent: str, who: dict, task: dict, prompt: str, repo: str, log: steps.Log, timeout: int, schema: str = "critique",
             leve: bool = False) -> dict:
    limits = task.get("limits")
    if leve:
        # O Revisor leve: só as ferramentas de ler os arquivos do diff e poucos turnos; no teto, não continua (step_critique
        # cai para a revisão inteira).
        teto = int(task.get("revisor_leve_turnos") or 12)
        limits = {**(limits or {}), "max_turns": min(int((limits or {}).get("max_turns") or teto), teto)}
    # O Revisor também consulta o oráculo do projeto (rodar o jogo para ver a tela que o item diz mudar); o leve só lê o diff.
    # O Revisor pelo relay (um chat conduz) recebe o MCP do VVPost no perfil de leitura do critique, com as regras do passo,
    # como o Planner: o chat lê o contrato e os cenários pelas ações mcp_* da etapa.
    mcp = steps.mcp_server({**task, "step": "critique"}, repo, log) if agent == RELAY else None
    code, out = steps.run_agent(agent, notas_gerente.com_notas(prompt, task), repo, mcp, log, timeout=timeout, model=who.get("model"), limits=limits,
                          **({"effort": who["esforco"]} if who.get("esforco") else {}), externos=None if leve else steps.mcp_externos(task),
                          step=steps.tools_step(task, "critique-leve" if leve else "critique"), envelope=steps.envelope_step(task),
                          schema=esquemas.de(schema), **({"continuar": False} if leve else {}))
    # O Revisor não muda o código: volta ao que estava no índice (a mudança do implementador).
    steps.git(["checkout", "-q", "--", "."], repo)
    steps.git(["clean", "-qfd"], repo)
    if code != 0:
        raise RuntimeError(f"O Revisor saiu com {code}")
    return steps.last_json(out, {"critique": "veredito", "guia": "paradas"}.get(schema, "vereditos"))


def _vistos(task: dict) -> int:
    """As chamadas ao MCP visao do job neste passo (visao.chamadas), para saber se o Revisor abriu os quadros."""
    return visao.chamadas(int((task.get("job") or {}).get("id") or 0))


FOCO_VISUAL = ("Nesta passada, faça só a conferência visual: o diff do item já foi revisado junto com os gates. Abra os "
               "quadros, preencha `visual` e `criterio_provado`, e só dê achado se a imagem não mostrar o que o critério pede.")


def _so_visual(task: dict, repo: str, log: steps.Log) -> dict:
    """A conferência visual da revisão que rodou em paralelo com os gates, agora com a evidência. Sem imagem e sem critério
    de tela, não há o que ver: responde sem o agente."""
    conferir = revisao.visual(repo, steps.base_do_item(task, repo), task, steps.git, log)
    if not conferir:
        log("[revisor] conferência visual: a evidência não tem imagem e o critério não fala de tela; nada a ver")
        return {"veredito": "aprovar", "resumo": "", "achados": [], "so_visual": True}
    who = task.get("reviewer") or {}
    agent = who.get("agent") or task["job"]["agent"]
    antes = steps._vistos(task)
    if agent == "simulado":
        result = {"veredito": "aprovar", "resumo": "", "achados": []}
    else:
        log(f"[revisor] só a conferência visual, com {agent}{' (' + who['model'] + ')' if who.get('model') else ''}")
        diff = "(O diff do item já foi revisado junto com os gates. Leia o que precisar no repositório.)"
        result = steps._revisar(agent, who, task, task["prompt"].replace("{{diff}}", diff).replace("{{visual}}", conferir)
                          .replace("{{foco}}", steps.FOCO_VISUAL), repo, log, 600)
    if result.get("veredito") not in ("aprovar", "mudar") or not isinstance(result.get("achados", []), list):
        raise RuntimeError(f"O Revisor não respondeu no formato pedido: {json.dumps(result, ensure_ascii=False)[:500]}")
    steps.audit(task, "critique.done", reviewer=agent, verdict=result["veredito"], findings=len(result.get("achados") or []))
    vistos = None if agent == "simulado" else steps._vistos(task) - antes
    return {**result, "so_visual": True, **revisao.conferencia(conferir, vistos, repo), **({"modelo": who["model"]} if who.get("model") else {})}


def _repetido(novo: dict, achados: list) -> bool:
    """Achado da segunda passada no mesmo arquivo e a até 3 linhas de um da primeira: a mesma coisa, com outras palavras."""
    def n(v) -> int:
        return v if isinstance(v, int) and not isinstance(v, bool) else 0
    linha = n(novo.get("linha"))
    return any(f.get("arquivo") == novo.get("arquivo") and (abs(n(f.get("linha")) - linha) <= 3 if linha and n(f.get("linha"))
                                                            else not linha and not n(f.get("linha"))) for f in achados)


def smoke_da_rodada(smoke: dict | None) -> str:
    """O resultado do smoke desta rodada dos gates, para o Revisor em paralelo (paralelo.Revisor.comecar): ele vale mais
    que a evidência que o Fixer deixou de uma rodada anterior."""
    if not isinstance(smoke, dict):
        return ""
    evid = smoke.get("evidencias") or []
    return ("\n\n## O smoke desta rodada dos gates\n\nOs gates acabaram de rodar o smoke do item sobre este mesmo código, e ele "
            f"passou (saída {smoke.get('exitCode')}). "
            + (f"O que ele gravou agora está na pasta, por cima da evidência antiga: {', '.join(evid[:20])}"
               + (f" e mais {len(evid) - 20}" if len(evid) > 20 else "") + ". " if evid else "")
            + "Use esta evidência para julgar o critério. Um arquivo de evidência com data de antes desta rodada não vale, e, "
              "se ele divergir do smoke, vale o smoke. Não peça mudança só porque uma evidência antiga discorda do smoke.\n\n"
              "Fim da saída do smoke:\n```\n" + str(smoke.get("saida") or "")[-3000:] + "\n```\n")


def verificar_seguranca(agent: str, who: dict, task: dict, repo: str, achados: list, log: steps.Log) -> list:
    """Uma sessão curta confere os achados de segurança, os que mais erram (precisão de 20 a 40% no ReviewBench), e, com
    verificar_bloqueantes, também todo bloqueante, antes de ele custar uma rodada do Fixer (~US$ 0,43 e 10 a 40 min no
    DW3). Quem confere é o "verificador" da tarefa (um modelo barato), ou o próprio Revisor. O de segurança que ela
    rejeita vira menor; o bloqueante de outra categoria vira importante: os dois ficam marcados em rebaixado, porque num
    prontuário um achado verdadeiro não pode sumir, só deixa de bloquear. Sem resposta da verificação, ficam como vieram."""
    seguranca = bool(task.get("verificar_seguranca"))
    bloqueantes = bool(task.get("verificar_bloqueantes"))

    def conferir(f: dict) -> bool:
        if f.get("categoria") == "seguranca" and f.get("gravidade") != "menor":
            return seguranca or bloqueantes and f.get("gravidade") == "bloqueante"
        return bloqueantes and f.get("gravidade") == "bloqueante"
    alvo = [i for i, f in enumerate(achados) if isinstance(f, dict) and conferir(f)]
    if not alvo:
        return achados
    lista = "\n".join(f"{n}. [{achados[i].get('categoria') or '?'}] {achados[i].get('arquivo') or '?'}:{achados[i].get('linha') or 0}: "
                      f"{achados[i].get('texto')}" for n, i in enumerate(alvo, 1))
    prompt = ("Você confere achados que outro revisor apontou como graves nesta mudança (git diff --cached). Boa parte se mostra "
              "errada: o caminho não é alcançável, a entrada é validada ou escapada em outro lugar, o caso já é tratado, ou o "
              "problema já existia antes da mudança. Para cada achado, abra o código e siga o caminho que ele diz que quebra. "
              "Confirme só se souber dizer qual entrada ou estado chega a qual trecho e que a mudança trouxe ou expôs isso; "
              "senão, rejeite. Não aponte nada novo. NÃO altere nenhum arquivo.\n\n" + lista
              + '\n\nTermine com um único objeto JSON: {"vereditos": [{"id": 1, "veredito": "confirmado" | "rejeitado", "motivo": "uma frase"}]}')
    verificador = task.get("verificador") if isinstance(task.get("verificador"), dict) and bloqueantes else None
    quem = verificador.get("agent") or agent if verificador else agent
    try:
        r = steps._revisar(quem, verificador or who, task, prompt, repo, log, int(task.get("verificar_timeout") or 300), schema="verificar")
    except Exception as e:  # noqa: BLE001 - a verificação não derruba a revisão
        log(f"[revisor] verificação sem resposta ({e}); os achados ficam como vieram")
        return achados
    rejeitados = {int(v["id"]): str(v.get("motivo") or "") for v in r.get("vereditos") or []
                  if isinstance(v, dict) and v.get("veredito") == "rejeitado" and isinstance(v.get("id"), int)}
    out = list(achados)
    for n, i in enumerate(alvo, 1):
        f = achados[i]
        if f.get("categoria") == "seguranca":
            out[i] = {**f, "verificado": n not in rejeitados}
            if n in rejeitados:
                out[i] = {**out[i], "gravidade": "menor", "rebaixado": f"segurança não confirmada na verificação: {rejeitados[n]}"[:300]}
        else:
            out[i] = {**f, "verificado": n not in rejeitados}
            if n in rejeitados:
                out[i] = {**out[i], "gravidade": "importante", "rebaixado": f"bloqueante não confirmado na verificação: {rejeitados[n]}"[:300]}
    log(f"[revisor] verificação{' (' + str(verificador.get('model')) + ')' if verificador and verificador.get('model') else ''}: "
        f"{len(alvo) - len(rejeitados)} de {len(alvo)} confirmado(s)")
    return out


def guia_da_revisao(agent: str, task: dict, repo: str, log: steps.Log) -> dict:
    """O guia de leitura do diff (guia.py), depois do Revisor que aprova: uma sessão curta, só de leitura, com o modelo
    barato da tarefa. Conferido contra o diff do item inteiro (não o incremental). Sem resposta, a revisão segue sem ele."""
    quem = task["guia"] if isinstance(task.get("guia"), dict) else {}
    base = steps.base_do_item(task, repo)
    try:
        bruto = steps._revisar(quem.get("agent") or agent, quem, task, guia.prompt(task["job"].get("title") or "", base[:12]), repo,
                               log, int(task.get("guia_timeout") or 600), schema="guia")
        g = guia.normalizar(bruto, steps.git(["diff", "--cached", base], repo), repo)
    except Exception as e:  # noqa: BLE001 - o guia não derruba a revisão
        log(f"[guia] sem guia de revisão ({e})")
        return {}
    if not g:
        log("[guia] a resposta não trouxe parada válida; segue sem guia")
        return {}
    log(f"[guia] {len(g['paradas'])} parada(s) sobre {g['arquivos']} arquivo(s)" + (f", {g['faltaram']} sem parada do modelo" if g["faltaram"] else ""))
    return {"guia": g}


# O que pede as duas passadas mesmo num diff pequeno (passadas "auto"): os gates e o que sobe a aplicação.
REVISAO_DUPLA = re.compile(r"(^|/)(Dockerfile[^/]*|docker-compose[^/]*|[^/]*\.tf|vvbuilder\.json)$|^(\.github|infra|deploy|k8s|helm|terraform)/")


def passadas_auto(repo: str, base: str, limites: dict) -> tuple[int, str]:
    """Uma passada quando o diff tem menos linhas e arquivos que os limites e não mexe em gate nem infraestrutura."""
    linhas, arquivos = 0, []
    for row in steps.git(["diff", "--cached", "--numstat", base], repo).splitlines():
        partes = row.split("\t")
        if len(partes) == 3:
            linhas += sum(int(x) for x in partes[:2] if x.isdigit())
            arquivos.append(partes[2])
    infra = [a for a in arquivos if steps.REVISAO_DUPLA.search(a)]
    if infra:
        return 2, f"mexe em {', '.join(infra[:3])}"
    if linhas >= int(limites.get("linhas") or 300) or len(arquivos) >= int(limites.get("arquivos") or 8):
        return 2, f"{linhas} linhas em {len(arquivos)} arquivo(s)"
    return 1, f"diff pequeno, {linhas} linhas em {len(arquivos)} arquivo(s)"


def step_critique(task: dict, log: steps.Log) -> dict:
    """Revisor independente: outro agente (task["reviewer"]) lê o diff contra a issue numa sessão nova. Não muda nada: o
    que ele mexer volta ao que o implementador deixou."""
    job = task["job"]
    repo = steps.workdir(task)
    steps.git(["add", "-A"], repo)
    if task.get("so_visual"):
        return steps._so_visual(task, repo, log)
    diff = steps.git(["diff", "--cached", steps.base_do_item(task, repo)], repo)
    if mecanismos.ligado(task, "contexto"):
        diff = revisao.com_funcoes(diff, lambda: steps.git(["diff", "--cached", "--function-context", steps.base_do_item(task, repo)], repo))
    if task.get("so_conflito") and os.path.exists(steps.marca_sem_agente(repo)):
        # O merge da principal entrou sem agente (sem marcador, ou só nos arquivos do gerente e de acréscimo) e o Fixer
        # não mexeu: o item e a principal já foram aprovados cada um, e os gates conferem a junção (o DW3 gastava 13 min
        # aqui no job 332, só com o backlog em conflito).
        log("[revisor] o merge da principal entrou sem agente e os gates passaram: nada a revisar")
        steps.audit(task, "critique.done", reviewer="(nenhum)", verdict="aprovar", findings=0)
        return {"veredito": "aprovar", "resumo": "Merge da principal sem agente; os gates conferiram a junção.", "achados": []}
    if task.get("so_conflito"):
        # Os de acréscimo (conflito_gerente.unir) têm as linhas dos dois lados, já aprovadas cada uma no seu PR.
        uniao = conflito_gerente.padroes_uniao(repo)
        comuns = [c for c in steps.arquivos_em_conflito(repo, steps.base_ref(task)) if not conflito_gerente.em_uniao(c, uniao)]
        if not comuns and steps.arquivos_em_conflito(repo, steps.base_ref(task)):
            log("[revisor] o conflito era só em arquivos de acréscimo, com as linhas dos dois lados: nada a revisar")
            steps.audit(task, "critique.done", reviewer="(nenhum)", verdict="aprovar", findings=0)
            return {"veredito": "aprovar", "resumo": "Conflito só em arquivos de acréscimo, com os dois lados: nada a revisar.", "achados": []}
        if comuns and not steps.git(["diff", "--cached", steps.base_ref(task), "--", *comuns], repo).strip():
            # Os arquivos que os dois lados mudaram ficaram iguais aos da principal (o conflito era só do gerente): não
            # há o que revisar, o resto do item já foi aprovado.
            log("[revisor] os arquivos do conflito ficaram com a versão da principal: nada a revisar")
            steps.audit(task, "critique.done", reviewer="(nenhum)", verdict="aprovar", findings=0)
            return {"veredito": "aprovar", "resumo": "Conflito resolvido com a versão da principal: nada a revisar.", "achados": []}
        diff = steps.diff_do_conflito(task, repo, log) if diff else diff
    elif barrado := revisao.checar(repo, steps.base_do_item(task, repo), task, steps.git, log):
        # Escopo do item e artefatos (revisao.py): a conta de arquivos barra sem gastar o Revisor, e o passo vai ao Fixer.
        steps.audit(task, "critique.done", reviewer="(mecânico)", verdict="mudar", findings=len(barrado["achados"]))
        return barrado
    # A árvore desta revisão (para a próxima ler só o que o Fixer mudou depois dela) e, da 2ª em diante, esse diff.
    arvore = steps.git(["write-tree"], repo).strip()
    ant = str(task.get("arvore_anterior") or "")
    if ant and not task.get("so_conflito") and re.fullmatch(r"[0-9a-f]{40,64}", ant) and \
            subprocess.run(["git", "cat-file", "-e", f"{ant}^{{tree}}"], cwd=repo, capture_output=True).returncode == 0:
        desde = steps.git(["diff", "--cached", ant], repo)
        log(f"[revisor] revisão incremental: {len(desde)} caracteres mudados desde a revisão anterior (o item inteiro tem {len(diff)})")
        diff = ("(Só o que mudou desde a revisão anterior. O item inteiro está em `git diff --cached "
                f"{steps.base_do_item(task, repo)[:12]}`, se precisar conferir que nada quebrou.)\n\n" + (desde or "(nada mudou desde a revisão anterior)"))
    if diff and not task.get("so_conflito"):
        # O diff sai do ponto comum com a principal (base_do_item). Comparado com a ponta da origin/main, que pode ter andado
        # depois do começo do job, o que entrou nela aparece como removido pelo item (job #318 do DW3).
        diff = (f"(Diff do item: `git diff --cached {steps.base_do_item(task, repo)[:12]}`, a partir do ponto comum com a principal. "
                "Não compare com a ponta da origin/main: o que entrou nela depois não é deste item e apareceria como removido.)\n\n" + diff)
    limit = int(task.get("diff_max") or 60000)
    if len(diff) > limit:
        diff = diff[:limit] + f"\n… (diff cortado em {limit} caracteres: leia o resto no repositório com git diff --cached)"
    # Em paralelo com os gates, a evidência ainda não existe: a conferência visual vem depois dela (so_visual).
    conferir = "" if task.get("so_conflito") or task.get("sem_visual") else revisao.visual(repo, steps.base_do_item(task, repo), task, steps.git, log)
    who = task.get("reviewer") or {}
    agent = who.get("agent") or job["agent"]
    passadas = int(task.get("passadas") or 1)
    pequeno = False
    if isinstance(task.get("passadas_auto"), dict):
        passadas, porque = steps.passadas_auto(repo, steps.base_do_item(task, repo), task["passadas_auto"])
        pequeno = passadas == 1
        log(f"[revisor] {passadas} passada(s): {porque}")
    # Item pequeno (o auto escolheu uma passada) ou resolução de conflito: o Revisor leve, que lê só o diff.
    # Com a conferência visual, a revisão inteira: a leve não tem as ferramentas para ver os quadros.
    leve = bool(task.get("revisor_leve")) and passadas == 1 and (pequeno or bool(task.get("so_conflito"))) and not conferir
    # A tentativa depois de um Revisor parado por tempo (orquestrador, grafo_revisao.ESGOTOU): a leve, sem cair na inteira.
    forcado = bool(task.get("leve_forcado"))
    leve = leve or forcado
    antes = steps._vistos(task)
    if agent == "simulado":
        result = simulated.critique(job.get("issue", ""), 0 if task.get("key", "critique") == "critique" else 1)
    else:
        log(f"[revisor] {agent}{' (' + who['model'] + ')' if who.get('model') else ''} lê o diff ({len(diff)} caracteres)"
            + (f", em {passadas} passadas" if passadas > 1 else ""))
        base = task["prompt"].replace("{{diff}}", diff or "(sem mudança)").replace("{{visual}}", conferir)
        # A passagem do Coder e do Fixer (passagem.py): o que mudou e por quê, sem o Revisor redescobrir.
        base += passagem.bloco(str(task.get("passagem") or ""))
        base += smoke_da_rodada(task.get("smoke_rodada"))
        result = None
        if leve:
            log("[revisor] revisão leve: só o diff, sem shell, poucos turnos")
            tempo = 600
            if forcado:
                task, tempo = leve_do_tamanho(task, diff), LEVE_FORCADO_TIMEOUT
                log(f"[revisor] diff grande: teto de {task['revisor_leve_turnos']} turnos e {tempo} s na revisão leve")
            try:
                result = steps._revisar(agent, who, task, base.replace("{{foco}}", steps.FOCO_LEVE), repo, log, tempo, leve=True)
            except steps.LimitReached as e:
                if forcado:
                    raise
                log(f"[revisor] a revisão leve não coube ({e}); segue a revisão inteira")
        if result is None:
            result = steps._revisar(agent, who, task, base.replace("{{foco}}", steps.FOCO_1 if passadas > 1 else ""), repo, log, 1200)
        if passadas > 1 and result.get("veredito") in ("aprovar", "mudar") and isinstance(result.get("achados", []), list):
            achados = [f for f in result.get("achados") or [] if isinstance(f, dict)]
            try:
                segunda = steps._revisar(agent, who, task, base.replace("{{foco}}", steps.foco_2(achados)), repo, log, int(task.get("segunda_timeout") or 600))
            except Exception as e:  # noqa: BLE001 - a segunda passada só soma; sem ela, fica a primeira
                log(f"[revisor] segunda passada sem resposta ({e}); fica a primeira")
                segunda = {}
            novos = [f for f in segunda.get("achados") or [] if isinstance(f, dict) and not steps._repetido(f, achados)]
            if novos:
                log(f"[revisor] segunda passada: {len(novos)} achado(s) novo(s)")
            result = {**{k: result.get(k) for k in ("criterio_provado", "visual")},
                      "veredito": "mudar" if "mudar" in (result.get("veredito"), segunda.get("veredito")) else "aprovar",
                      "resumo": " ".join(str(r.get("resumo") or "").strip() for r in (result, segunda) if r.get("resumo")),
                      "achados": achados + novos}
            if segunda.get("criterio_provado") is False:
                result["criterio_provado"] = False
        if (task.get("verificar_seguranca") or task.get("verificar_bloqueantes")) and isinstance(result.get("achados"), list):
            result["achados"] = steps.verificar_seguranca(agent, who, task, repo, result["achados"], log)
    if result.get("veredito") not in ("aprovar", "mudar") or not isinstance(result.get("achados", []), list):
        raise RuntimeError(f"O Revisor não respondeu no formato pedido: {json.dumps(result, ensure_ascii=False)[:500]}")
    steps.audit(task, "critique.done", reviewer=agent, verdict=result["veredito"], findings=len(result.get("achados") or []))
    extra = guia_da_revisao(agent, task, repo, log) if task.get("guia") and result["veredito"] == "aprovar" and agent != "simulado" \
        and not task.get("so_conflito") else {}
    # O modelo que revisou de fato (o orquestrador pode trocá-lo quando o passo recomeça).
    return {**{k: result[k] for k in ("veredito", "resumo", "achados", "criterio_provado", "visual") if k in result},
            **revisao.conferencia(conferir, None if agent == "simulado" else steps._vistos(task) - antes, repo),
            **({"modelo": who["model"]} if agent != "simulado" and who.get("model") else {}), "arvore": arvore, **extra}


def arquivos_em_conflito(repo: str, principal: str) -> list[str]:
    """Os arquivos que os dois lados mudaram desde o ponto comum: a branch do job (HEAD, antes do merge) e a principal.
    Sai dos commits, não do que o agente deixou na pasta."""
    base = subprocess.run(["git", "merge-base", "HEAD", principal], cwd=repo, capture_output=True, text=True).stdout.strip()
    if not base:
        return []
    nosso = set(steps.git(["diff", "--name-only", base, "HEAD"], repo).split())
    deles = set(steps.git(["diff", "--name-only", base, principal], repo).split())
    return sorted(nosso & deles)


def diff_do_conflito(task: dict, repo: str, log: steps.Log) -> str:
    """O diff que o Revisor lê numa resolução de conflito: o item (contra a principal) só nos arquivos que os dois lados
    mudaram. O resto do item já foi aprovado no PR; sem arquivo em comum, vale o diff inteiro."""
    arquivos = steps.arquivos_em_conflito(repo, steps.base_ref(task))
    if not arquivos:
        log("[revisor] nenhum arquivo mudado pelos dois lados: lê o diff inteiro")
        return steps.git(["diff", "--cached", steps.base_ref(task)], repo)
    log(f"[revisor] resolução de conflito: lê só {len(arquivos)} arquivo(s) que os dois lados mudaram")
    return ("(Resolução de conflito: o resto do item já foi aprovado. Abaixo, só os arquivos que este item e a branch "
            f"principal mudaram: {', '.join(arquivos)}. Confira que o resultado mantém os dois lados.)\n\n"
            + steps.git(["diff", "--cached", steps.base_ref(task), "--", *arquivos], repo))

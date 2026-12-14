"""Os mecanismos que mudam o que o agente recebe, com uma chave para cada um, e o uso das ferramentas por repositório.

A ideia vem do TokenEconomizer (Microsoft Research): cada mecanismo é medido sozinho, num braço do benchmark que o
desliga, e é isso que separa o ganho de cada um. O worker lê a chave de cada passo (worker/vvbuilder_worker/mecanismos.py):

    ferramentas  cada passo carrega só as ferramentas do papel dele (worker/ferramentas.py)
    mapa         o mapa do repositório no prompt do Planner e do Coder sem plano (worker/mapa.py)
    fatos        os fatos do ambiente confirmados em 3 jobs no prompt (fatos.py observa; memory.py, kind "ambiente")
    guarda       para e retoma uma vez o agente que anda em círculo, pelo envelope do repositório (guarda.py)
    similares    os jobs encerrados mais parecidos com a issue no Planner e no Coder sem plano (memory.similar_block; o
                 orquestrador põe no prompt, o worker não lê a chave)
    investigacao o modo de investigação: os MCPs externos (o REA, com o kit de PS1) nas execuções com modelo DeepSeek
                 (worker/mcps.py). Desligado por padrão: liga de propósito, no job, nas regras ou na rodada
    codigo       o MCP codigo (worker/codigo_mcp.py): a busca por sentido nos trechos do commit (codigo.py, no pgvector) e
                 os símbolos, definições e referências pelo tree-sitter. Desligado por padrão até o braço dele no
                 benchmark ganhar; a comparação justa é {"codigo": true, "mapa": false} contra a rodada com o mapa
    verificar    o MCP verificar (worker/verificar_mcp.py): o Coder e o Fixer rodam, enquanto editam, os grupos de teste do
                 vvbuilder.json ligados ao que mudaram e a forma do código. Desligado por padrão até o braço dele no
                 benchmark ganhar contra a rodada sem ele (menos rodadas do Fixer pagam os testes a mais no passo)
    contexto     o contexto exato da falha: as linhas que as falhas dos gates citam no prompt do Fixer (worker/trechos.py)
                 e o diff com a função inteira em volta de cada mudança para o Revisor (worker/revisao.py). Desligado
                 por padrão até o braço dele mostrar menos leituras de arquivo e menos rodadas do Fixer
    navegador    o MCP navegador (worker/navegador_mcp.py): o Coder, o Fixer e o Revisor sobem a aplicação no sandbox e
                 a usam num Chromium (abrir, clicar, ler a página, ver o console) enquanto trabalham, em vez de só ver as
                 capturas dos gates no fim. Desligado por padrão até o braço dele ganhar nos itens de tela
    compactar    o Fixer só continua a sessão anterior enquanto o contexto dela cabe no limite (regra "compactar_limite",
                 300K tokens desde 10/11, antes 60K, até 70 % da janela do modelo) e com o mesmo modelo; senão, sessão nova com a passagem e o caderno (compactar.py; o
                 orquestrador decide, o worker não lê a chave). Ligado por padrão desde 06/11: foi a única receita que não regrediu em
                 nenhum tipo no benchmark sintético (sintetico_receitas.py, vvbuilder#279), e o Victor aprovou
    cobertura    os nomes com cara de código que a issue cita e que o repositório não tem (git grep, sem modelo) no fim do
                 prompt do Planner, que decide se são novos, outro nome ou uma dúvida para "Decisão:" (worker/cobertura.py;
                 a ideia é o check_answerable do Auto-Ontology da NVIDIA). Desligado por padrão até o braço dele ganhar
    filtro_saida o portão do worker (worker/filtro_saida.py) corta o resultado de ferramenta acima de 10K tokens em começo,
                 fim e as linhas do meio com cara de erro, deterministicamente (o prefixo do cache não quebra). Fase 2 do
                 orquestrador token-eficiente; desligado por padrão até o braço dele ganhar
    ferramentas_evidencia  as embutidas do papel ficam só as que o registro mostra em uso (evidencia(): chamadas em ao
                 menos 5% das execuções do passo no repositório) e o núcleo do papel (worker/ferramentas.py). Fase 2;
                 desligado por padrão até o braço dele ganhar
    indice       os arquivos prováveis para a issue no Planner e no Coder sem plano, pelo índice próprio do projeto
                 (contexto/indice.py: BM25 sobre as issues que tocaram cada arquivo e PageRank nos que andam juntos; o
                 orquestrador põe no prompt, o worker não lê a chave). Desligado por padrão até o braço dele ganhar
    web          o MCP web em todo passo de agente: buscar_web e ler_pagina pelo portão do worker (worker/web.py), só GET a
                 endereços públicos, sem segredo na URL, cada leitura no registro. Desligado por padrão até o braço ganhar
    mcp_enxuto   o MCP do VVPost sobe com --enxuto (vvpost-community #147): o tools/list cai de 47 mil para 12,6 mil
                 caracteres, e describe_tool traz o resto quando o agente vai usar uma ferramenta. Fase 2c; desligado por
                 padrão até o braço dele ganhar
    midia        o MCP midia (worker/midia_mcp.py): o agente que não vê nem ouve mede o vídeo e o áudio da pasta do job
                 (duração, pretos, congelados, cortes, movimento, loudness, silêncio), tira quadros para o visao, lê o texto
                 da tela (tesseract), transcreve a fala (faster-whisper) e gera a narração offline da prévia (Piper), tudo
                 sem rede, com a camada kit-video da imagem. Desligado por padrão: a receita de uma entrega de mídia liga
    audio        o MCP audio (worker/audio_mcp.py, audio.py): voz (ElevenLabs) e música (Suno) de verdade, pela rota
                 /audio do portão, com as chaves do worker, teto de chamadas por passo e o custo no projeto. Desligado por
                 padrão: liga pela receita ou pelo projeto, como a visão
    fix_delta    o Fixer que continua a sessão anterior recebe só as regras do papel e o que é novo na rodada (as falhas,
                 os trechos que elas citam, o ciclo curto, a passagem e as notas do gerente), não o prompt inteiro de novo:
                 a issue, o plano e o mapa já estão na sessão (worker passo_codigo.delta_da_retomada). No DW3 (07/11) o
                 prompt do Fixer tinha ~100 mil caracteres e ia inteiro, de novo, a cada fix retomado. Se a sessão não
                 abre, a execução nova recebe o prompt inteiro. Ligado por padrão (o Victor aprovou os cortes de leitura)
    enxuto_ponte o tools/list acima de 16 KB de um MCP externo (o REA: 305 KB, uns 75 mil tokens em cada turno) chega ao
                 agente com a primeira frase e os tipos, e descrever_ferramenta traz o resto (worker enxuto_mcp.py, na
                 ponte). O do VVPost fica de fora: é o mcp_enxuto. Ligado por padrão (08/11, pelos tokens do DW3)
    sob_demanda  o MCP que o núcleo achou ocioso no repositório (nucleo_mcp.py, mcp_desligados) não sai dos passos: fica
                 com três ferramentas da ponte (listar, descrever e chamar as dele), uns 300 tokens, e o item raro que
                 precisa dele ainda o tem (worker enxuto_mcp.SobDemanda). Desligado, ele sai como antes. Ligado por padrão
    passagem_literal  o Fixer que começa numa sessão nova recebe as mensagens e os comandos das execuções anteriores
                 do item como foram, até uns 16 mil tokens (passagem_literal.py, o "portable handoff" do t3code). É um
                 braço para medir contra a passagem resumida e a sessão retomada. Desligado por padrão
    canal        o canal do job (canal.py, decisão 2): o MCP canal em todo passo de agente (ler, postar com anexos,
                 responder; worker/canal_mcp.py, pela rota /canal do portão) e as mensagens novas do canal no prompt do
                 passo, marcadas como registro de outro agente. Desligado por padrão até o braço dele ganhar; a esteira
                 nova etapas_conversam o liga (o modo local sobe com ela), porque o chat do balão do plugin é o canal do job
    canal_espera a pergunta com espera do canal (canal_espera.py, fase 3): canal_perguntar(para, esperar) abre uma conversa
                 em modo leitura do papel que responde e devolve a resposta ao agente, até 2 por passo e 10 minutos. Só
                 vale com o "canal". Ligado por padrão (decisão 2); desligado, a pergunta fica assíncrona
    gate_stop    no Claude Code, o gancho Stop do Coder e do Fixer roda os grupos de teste ligados ao que o agente mudou e
                 devolve a falha a ele na mesma sessão, até 3 vezes, antes de existir uma rodada de Fixer (worker
                 ganchos.py, W2 dos aprendizados do Claude Code). Desligado por padrão até o braço provar
    guarda_gancho  no Claude Code, a guarda contra a espiral nega a próxima ferramenta com a nota pelo PreToolUse, dentro
                 do turno, em vez de parar a CLI e retomar a sessão (worker ganchos.py, W3). Só com a guarda ligada.
                 Desligado por padrão
    sistema_coder o prompt próprio do Coder (prompts/sistema_coder.md) no lugar do prompt de código do Claude Code, no
                 code e no fix (esteira.sistema_padrao), quando o agente da esteira não põe outro nem pede o da CLI
                 (prompt_sistema: cli). Ligado por padrão: na bancada de 14/12 (scripts/sistema_coder) acertou o mesmo e
                 custou 11% menos

Tudo ligado por padrão, menos a investigação, o codigo, o verificar, o contexto, o navegador e a cobertura. As regras do painel e do repositório (regra "mecanismos": {"mapa": false}) desligam um deles;
num job do benchmark, valem os da rodada (benchmark.RodadaInput.mecanismos), por cima das regras. O job criado no
painel com "investigacao" leva a chave no ticket ({"investigacao": true}).
"""

from __future__ import annotations

import re

from fastapi import APIRouter

from . import db, esteira

router = APIRouter()

NOMES = ("ferramentas", "mapa", "fatos", "guarda", "similares", "investigacao", "codigo", "verificar", "contexto", "navegador", "compactar", "cobertura",
         "filtro_saida", "ferramentas_evidencia", "indice", "mcp_enxuto", "web", "fix_delta", "enxuto_ponte", "midia", "audio",
         "sob_demanda", "passagem_literal", "canal", "canal_espera", "gate_stop", "guarda_gancho", "sistema_coder")
# O que liga só de propósito: o modo de investigação carrega o catálogo do REA em todo turno, e é para tarefa difícil; o
# codigo, o verificar, o contexto e o navegador ainda não provaram no benchmark que pagam o que acrescentam.
DESLIGADOS = ("investigacao", "codigo", "verificar", "contexto", "navegador", "cobertura", "filtro_saida", "ferramentas_evidencia",
              "indice", "mcp_enxuto", "web", "midia", "audio", "passagem_literal", "canal", "gate_stop", "guarda_gancho")


def padrao() -> dict[str, bool]:
    return {nome: nome not in DESLIGADOS for nome in NOMES}


def limpar(valores: dict | None) -> dict[str, bool]:
    """Só os nomes conhecidos, como bool."""
    return {k: bool(v) for k, v in (valores or {}).items() if k in NOMES and v is not None}


def do_job(job: dict, ticket: dict | None = None) -> dict[str, bool]:
    """A chave de cada mecanismo para os passos do job."""
    valores = padrao()
    # O que o núcleo subiu sozinho pela escada (nucleo.py: guarda ou aplicado); as regras e a rodada valem por cima.
    from . import juiz, nucleo
    for mec, degrau in nucleo.ligados_degraus().items():
        # O ε do juiz (juiz.sem_alvo): uma fração dos jobs roda sem o mecanismo, para a guarda comparar com os da mesma
        # época em vez de só com os de antes. Por hash do job: todos os passos do job veem a mesma escolha.
        valores[mec] = not juiz.sem_alvo(job.get("id"), f"mecanismo:{mec}", degrau)
    # A esteira nova etapas_conversam (no modo local, pelo VVBUILDER_ESTEIRA_NOVA; num projeto, também pelo dono) liga o
    # canal: o chat do balão é o canal do job, e sem ele os agentes das etapas não falam nele.
    from . import esteira_nova
    if esteira_nova.ligada(ticket if ticket is not None else job.get("ticket"), "etapas_conversam"):
        valores["canal"] = True
    valores.update(limpar(esteira.regras(job.get("repo")).get("mecanismos")))
    if (ticket or {}).get("investigacao"):
        valores["investigacao"] = True
    if (ticket or {}).get("kind") in ("benchmark", "projeto") or (ticket or {}).get("canal_resposta"):
        # O benchmark mede um braço; o projeto liga o que os recursos registrados pedem (faltantes.mecanismos: web, audio);
        # a conversa que responde uma pergunta do canal (canal_espera.py) leva os do job que perguntou.
        valores.update(limpar((ticket or {}).get("mecanismos")))
    return valores


# Quantas execuções do repositório entram na conta: as mais recentes, de cada papel.
USO_EXECUCOES = 200


def uso_ferramentas(repo: str) -> dict:
    """Por passo, as ferramentas que as execuções do repositório carregaram e quantas vezes chamaram cada uma. Uma
    carregada e nunca chamada custa a definição dela em todo turno: é a candidata a sair da lista do papel."""
    rows = db.q("""SELECT a.step, a.data->'tools' AS tools FROM agent_runs a JOIN jobs j ON j.id = a.job_id
                   WHERE j.repo = %s AND a.data ? 'tools' ORDER BY a.id DESC LIMIT %s""", repo, USO_EXECUCOES)
    passos: dict[str, dict] = {}
    for r in rows:
        tools = r.get("tools") or {}
        step = "fix" if (r.get("step") or "").startswith("fix") else (r.get("step") or "?")
        p = passos.setdefault(step, {"execucoes": 0, "carregadas": set(), "chamadas": {}})
        p["execucoes"] += 1
        p["carregadas"].update(tools.get("loaded") or [])
        for name, n in (tools.get("used") or {}).items():
            p["chamadas"][name] = p["chamadas"].get(name, 0) + int(n or 0)
    return {step: {"execucoes": p["execucoes"], "chamadas": dict(sorted(p["chamadas"].items(), key=lambda kv: -kv[1])),
                   "sem_uso": sorted(p["carregadas"] - set(p["chamadas"]))}
            for step, p in passos.items()}


# O envelope da guarda (worker/guarda.py): as execuções que entram na conta e o mínimo delas para valer.
ENVELOPE_EXECUCOES = 50
ENVELOPE_MIN = 5
MEDIDAS = ("repeticoes", "erros", "edicoes_arquivo")


def envelope(repo: str, step: str) -> dict:
    """O maior valor de cada medida da guarda nas execuções do mesmo passo (as rodadas do Fixer juntas) cujo job foi
    entregue e que a guarda não parou: até onde o agente foi num job que deu certo. Com menos de ENVELOPE_MIN, {} (o
    worker usa os limites padrão)."""
    familia = re.sub(r"-[0-9]+$", "", step) + "%"
    rows = db.q("""SELECT a.data->'guarda' AS g FROM agent_runs a JOIN jobs j ON j.id = a.job_id
                   WHERE j.repo = %s AND j.status IN ('delivered', 'released') AND a.step LIKE %s AND a.data ? 'guarda'
                     AND coalesce(a.data->'guarda'->>'parou', '') = '' ORDER BY a.id DESC LIMIT %s""", repo, familia, ENVELOPE_EXECUCOES)
    medidas = [r["g"] for r in rows if isinstance(r.get("g"), dict)]
    if len(medidas) < ENVELOPE_MIN:
        return {}
    return {k: max(int(m.get(k) or 0) for m in medidas) for k in MEDIDAS} | {"execucoes": len(medidas)}


# A evidência das ferramentas (mecanismo ferramentas_evidencia): a fração mínima das execuções que chamaram a ferramenta e o
# mínimo de execuções para a lista valer (com menos, o worker carrega a do papel inteira).
EVIDENCIA_FRACAO = 0.05
EVIDENCIA_MIN = 20


def evidencia(repo: str, step: str) -> list[str] | None:
    """As ferramentas que ao menos EVIDENCIA_FRACAO das execuções do passo (as rodadas do Fixer juntas) no repositório
    chamaram, das USO_EXECUCOES mais recentes. Com menos de EVIDENCIA_MIN execuções, None."""
    familia = re.sub(r"-[0-9]+$", "", step)
    rows = db.q("""SELECT a.data->'tools'->'used' AS used FROM agent_runs a JOIN jobs j ON j.id = a.job_id
                   WHERE j.repo = %s AND (a.step = %s OR a.step LIKE %s) AND a.data ? 'tools' ORDER BY a.id DESC LIMIT %s""",
                repo, familia, familia + "-%", USO_EXECUCOES)
    return de_execucoes([r.get("used") for r in rows])


def de_execucoes(usadas: list) -> list[str] | None:
    """A conta da evidência sobre o "used" de cada execução ({ferramenta: chamadas}). Pura."""
    if len(usadas) < EVIDENCIA_MIN:
        return None
    vezes: dict[str, int] = {}
    for u in usadas:
        for nome in (u or {}) if isinstance(u, dict) else ():
            vezes[nome] = vezes.get(nome, 0) + 1
    return sorted(n for n, v in vezes.items() if v >= EVIDENCIA_FRACAO * len(usadas))


@router.get("/api/repos/{name}/ferramentas")
def api_uso_ferramentas(name: str) -> dict:
    passos = uso_ferramentas(name)
    # Em sombra: a lista que o mecanismo ferramentas_evidencia mandaria em cada passo.
    for step, p in passos.items():
        p["evidencia"] = evidencia(name, step)
    return {"repo": name, "execucoes": USO_EXECUCOES, "passos": passos}

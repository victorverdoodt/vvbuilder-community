"""Os mecanismos que mudam o que o agente recebe, cada um com uma chave para ligar e desligar.

O orquestrador manda em cada passo `mecanismos` ({nome: bool}): as regras do painel e do repositório, e, num job do
benchmark, os da rodada, para um braço medir a esteira sem um deles (orchestrator/app/mecanismos.py). O que não vem
fica ligado, como era antes da chave existir, menos a investigação.

    ferramentas  cada passo carrega só as ferramentas do papel dele (ferramentas.py)
    mapa         o mapa do repositório no prompt do Planner e do Coder sem plano (mapa.py)
    fatos        os fatos do ambiente confirmados em 3 jobs no prompt (fatos.py observa; memory.py, kind "ambiente")
    guarda       para e retoma uma vez o agente que anda em círculo, pelo envelope do repositório (guarda.py)
    investigacao o modo de investigação: os MCPs externos (o REA) nas execuções com modelo DeepSeek (mcps.py). É o único
                 desligado quando não vem: liga de propósito, para tarefa difícil
    codigo       o MCP codigo (codigo_mcp.py) e o índice do commit (codigo.py). Desligado quando não vem, até o braço
                 dele no benchmark provar que compensa
    verificar    o MCP verificar (verificar_mcp.py): os grupos de teste ligados ao que o agente mudou e a forma do código,
                 enquanto ele edita. Desligado quando não vem, até o braço dele no benchmark provar que compensa
    contexto     o contexto exato da falha: as linhas que as falhas citam no prompt do Fixer (trechos.py) e o diff com a
                 função inteira em volta de cada mudança para o Revisor (revisao.com_funcoes). Desligado quando não vem
    navegador    o MCP navegador (navegador_mcp.py): o Coder, o Fixer e o Revisor sobem a aplicação no sandbox e a usam
                 num Chromium enquanto trabalham. Desligado quando não vem
    cobertura    os nomes que a issue cita e o repositório não tem, no fim do prompt do Planner (cobertura.py). Desligado
                 quando não vem, até o braço dele no benchmark provar que compensa
    filtro_saida o portão corta o resultado de ferramenta acima de 10K tokens em começo, fim e resumo (filtro_saida.py).
                 Desligado quando não vem, até o braço dele no benchmark provar que compensa
    ferramentas_evidencia  as ferramentas do papel ficam só as que o registro mostra em uso (ferramentas.py, com a lista
                 que o orquestrador manda). Desligado quando não vem
    web          o MCP web: buscar e ler páginas pelo portão (web.py), sem o sandbox ganhar saída. Desligado quando não vem
    mcp_enxuto   o MCP do VVPost sobe com --enxuto: o tools/list traz só a primeira frase e os tipos, e describe_tool o
                 resto (vvpost-community #147). Desligado quando não vem
    midia        o MCP midia (midia_mcp.py): medir, recortar e preparar vídeo e áudio na pasta do job, sem rede (ffmpeg,
                 tesseract, faster-whisper, Piper da camada kit-video). Desligado quando não vem
    audio        o MCP audio (audio_mcp.py, audio.py): voz (ElevenLabs) e música (Suno) pelo portão, com as chaves do worker
                 e teto por passo. Desligado quando não vem
    enxuto_ponte o tools/list acima de 16 KB de um MCP externo chega ao agente curto, com descrever_ferramenta para o
                 resto (enxuto_mcp.py, na ponte). Ligado quando não vem
    sob_demanda  o MCP que o núcleo achou ocioso no repositório (mcp_desligados) fica com três ferramentas da ponte, para
                 listar, descrever e chamar as dele, em vez de sair (enxuto_mcp.SobDemanda). Ligado quando não vem
    fix_delta    o Fixer que continua a sessão recebe só as regras e o que é novo na rodada (passo_codigo.delta_da_retomada);
                 a sessão que não abre recebe o prompt inteiro. Ligado quando não vem
    canal        o MCP canal (canal_mcp.py): ler e escrever no canal do job, com anexos da pasta, pela rota /canal do
                 portão (orchestrator/app/canal.py). Desligado quando não vem
    canal_espera a pergunta com espera (canal_perguntar): o orquestrador decide (canal_espera.py), o worker não lê a chave
    gate_stop    no Claude Code, o gancho Stop do Coder e do Fixer roda os grupos de teste ligados ao que o agente mudou e
                 devolve a falha a ele, na mesma sessão (ganchos.py). Desligado quando não vem, até o braço provar
    guarda_gancho  no Claude Code, a guarda nega a próxima ferramenta com a nota pelo PreToolUse em vez de parar e retomar
                 a CLI (ganchos.py). Só com a guarda ligada. Desligado quando não vem
"""

from __future__ import annotations

NOMES = ("ferramentas", "mapa", "fatos", "guarda", "investigacao", "codigo", "verificar", "contexto", "navegador", "cobertura",
         "filtro_saida", "ferramentas_evidencia", "mcp_enxuto", "web", "fix_delta", "enxuto_ponte", "midia", "audio",
         "sob_demanda", "gate_stop", "guarda_gancho")
DESLIGADOS = ("gate_stop", "guarda_gancho", "investigacao", "codigo", "verificar", "contexto", "navegador", "cobertura", "filtro_saida", "ferramentas_evidencia",
              "mcp_enxuto", "web", "midia", "audio")


def ligado(task: dict, nome: str) -> bool:
    valor = (task.get("mecanismos") or {}).get(nome)
    return nome not in DESLIGADOS if valor is None else bool(valor)

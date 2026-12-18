"""O catálogo dos alvos do núcleo: cada constante numérica do orquestrador classificada pelo que ela é.

    engenharia   tamanho de buffer, prazo de rede, intervalo de laço, limite de segurança, versão de esquema. Fica
                 constante e não entra no núcleo
    estimador    um número que deveria ser um quantil (ou uma média) de uma medida que já existe: vira
                 aprendiz.quantil sobre o registro, sem exploração. `medida` diz de onde ele sai
    decisao      uma escolha cujo efeito só se conhece tentando: vira aprendiz.escolher com Thompson e a escada do
                 juiz. `caro` = errar custa um item parado ou um job inteiro: nunca explora, sobe só pelo replay
    nucleo       hiperparâmetro do próprio aprendizado (janelas, mínimos de amostra, tolerâncias, pesos de prior):
                 some quando o registro com decaimento e o juiz único entrarem (passos 1 e 5 da revisão)

Toda constante numérica de módulo do orquestrador, e toda tabela com números, está aqui (o teste_alvos confere): a constante nova entra
classificada, e o painel mostra quantas de cada grupo ainda são número fixo. GET /api/esteira/nucleo/alvos lista.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

GRUPOS = ("engenharia", "estimador", "decisao", "nucleo")


AQUI = Path(__file__).parent


@dataclass(frozen=True)
class Alvo:
    grupo: str
    medida: str = ""
    caro: bool = False


def _e(medida: str) -> Alvo:
    return Alvo("estimador", medida)


def _d(medida: str, caro: bool = False) -> Alvo:
    return Alvo("decisao", medida, caro)


_N = Alvo("nucleo")
_G = Alvo("engenharia")

# Engenharia: fica constante. Por arquivo, os nomes.
ENGENHARIA = {
    "ambiente.py": "DIAS",
    "analysis.py": "TIMEOUT_S DAILY_MAX",
    "ao_vivo.py": "TICK_S PING_S LOG_MAX",
    "api_worker.py": "RETENCAO_PR_DIAS",
    "aprendiz.py": "CACHE_S SORTEIOS",
    "assumir.py": "CONTEXTO_MAX PEDIDO_MAX FALHAS_MAX",
    "autoajuste.py": "TICK_S",
    "autoajuste_proponente.py": "TIMEOUT_S GRUPOS_MAX HISTORICO_CICLOS",
    "benchmark.py": "TICK_S",
    "changelog.py": "MAX_ITEMS",
    "codigo.py": "ULTIMOS_COMMITS CANDIDATOS N_MAX RRF_K TRECHO_RESPOSTA_LINHAS",
    "faltantes.py": "MAX_RECURSOS MAX_PRODUZ",
    "condutor.py": "TICK_S",
    "contexto/api.py": "LIMITE",
    "contexto/blocos.py": "VERSAO",
    "contexto/indice.py": "AMORTECE ITERACOES MAX_ARQUIVOS_JOB EXECUCOES CACHE_S",
    "contexto/orcamento.py": "VERSAO CACHE_S",
    "contexto/replay.py": "VERSAO",
    "anexos_s3.py": "TIMEOUT_S CACHE_S",
    "canal.py": "TEXTO_MAX NOME_MAX BLOCO_MAX",
    "central_caixa.py": "LIMITE CONFERENCIAS_MIN",
    "central_brief.py": "IRMAS_MAX",
    "notas_diff.py": "NOTAS_MAX TEXTO_MAX TRECHO_MAX",
    "repo_vvpost.py": "MAX_PARTES",
    "canal_espera.py": "POR_PASSO ESPERA_MAX_S DELEGACAO_MAX_S CHAMADA_MAX_S PEDIDO_MAX",
    "canal_retencao.py": "DIAS LOTE",
    "relay_fila.py": "ESPERA_MAX_S ESPERA_PADRAO_S INTERVALO_S PARADA_MIN TERMINOU_MIN RETENCAO_DIAS INICIO_DO_PEDIDO SAIDA_MAX IMAGEM_SAIDA_MAX",
    "relay_regras.py": "ITENS_MAX ITEM_MAX INSTRUCOES_MAX",
    "relay_modo.py": "RELAY_OCIOSO_S VISTO_INTERVALO_S CAMPAINHA_S",
    "relay_resumo.py": "LINHAS_MAX COMANDOS_MAX ALVO_MAX MODELO_MAX",
    "origem_repo.py": "LIMITES",
    "roteador.py": "USO_SEM_LEITURA",
    "regras.py": "MAX_REGRAS MAX_ALVOS",
    "contas.py": "CACHE_S JANELAS MAX_CONTAS MAX_COTAS",
    "autenticacao.py": "DIAS",
    "conversa_painel.py": "TURNO_TIMEOUT_S HISTORICO_MAX MENSAGEM_MAX PEDIDO_MAX",
    "conversa_verificar.py": "TRECHO_MAX ACHADOS_MAX",
    "conversa_anexos.py": "POR_MENSAGEM",
    "conversa_permissoes.py": "PRAZO_S ESPERA_S ENTRADA_MAX",
    "api_cliente.py": "CONVERSAS_TETO",
    "cotas.py": "COTA_AVISO_H",
    "decisoes.py": "TICK_S",
    "decisoes_ao_vivo.py": "TICK_S PING_S FEED",
    "drenagem.py": "SOLTA_MIN",
    "embedding.py": "TEXT_MAX",
    "esteira.py": "DAILY_MAX MANDATO_MAX SISTEMA_MAX",
    "esteira_guia.py": "PLUGINS_MAX",
    "esteira_stream.py": "TICK_S TICK_LENTO_S PING_S NUCLEO_LINHAS CACHE_S",
    "falhas.py": "CONTRACT_MAX BODY_MAX INDICE_MAX MORTO",
    "fatos.py": "TEXTO_MAX CAIDOS",
    "limites.py": "CURTO_S SEM_RESET_S",
    "ficha.py": "LADO_MIN",
    "fila_sombra.py": "MAX_CANDIDATOS",
    "forja.py": "EXECUCOES",
    "estimadores.py": "CATALOGO_CACHE_S",
    "turnos.py": "EXECUCOES",
    "juiz.py": "SORTEIOS",
    "aprendiz_migracao.py": "REPLAY_MAX DIVERGENCIAS_MAX",
    "sessao.py": "RODADA_MIN JANELA_DIAS REPLAY_MAX CACHE_S",
    "sintetico.py": "TETO_EXTRA",
    "sintetico_escada.py": "TIQUE DEGRAUS_EPS P_SOBE_EPS",
    "sintetico_peso.py": "FATORES ABANDONO_MAX HORAS_NIVEL",
    "sintetico_snips.py": "TIQUE PROJETO",
    "sintetico_vizinhanca.py": "K TAU RUIDOS DIFICULDADE _EPS",
    "sintetico_nucleo.py": "TERCOS TAREFAS_MAX SEMENTES_MAX V_MIN PESO_CUSTO CUSTO_REF ATRASO_JOB PAINEL_CACHE_S",
    "sonho.py": "TICK_S",
    "espera_nota.py": "TICK_S",
    "alerta_parado.py": "TICK_S SEM_EVENTO_MIN TENTATIVAS_MAX ESPACO_MIN WORKER_ESPERA_MIN REINICIOS_MAX JANELA_RECUPERACAO_H JANELA_FALHA_H",
    "recuperacao_worker.py": "SUMIU_H",
    "parada.py": "INICIO_S FALHAS_DISJUNTOR",
    "central.py": "FRENTES_SIMULTANEAS FRENTES_POR_HORA TENTATIVAS DISJUNTOR LIMITES",
    "agenda.py": "TICK_S",
    "deploy_actions.py": "TICK_S CABECAS_S PROCURA_MIN",
    "deploy_kubernetes.py": "TICK_S CABECAS_S ROLLOUT_MAX_MIN",
    "aws_ecs.py": "TIMEOUT_S",
    "kubernetes.py": "TIMEOUT_S",
    "tique.py": "EXECUTORES RAPIDAS RAPIDA_S TRILHA_MAX ESPERA_EVENTO_S ESPERA_LIDER_S",
    "github.py": "TOKEN_FOLGA_S",
    "grafo_despacho.py": "ROTEADOR_TENTATIVAS COTA_ESPERA_S COTA_ESPERA_MAX_S",
    "grafo_dividir.py": "SUBITENS_MAX ESPERA_S ESPERA_PASSO_S REVISAO_ESPERA_S REVISAO_PASSO_S",
    "grafo_entrega.py": "ESPERA_VEZ_S ENSAIO_S ENSAIOS_MAX MANIFESTO_PRINCIPAL_S ATUALIZAR_NO_DELIVER ESPERA_MERGEABLE_S",
    "grafo_gates.py": "ATTEMPT_MAX PASSAGEM_MAX",
    "guia_revisao.py": "PR_MAX",
    "rodadas.py": "GUARDAR",
    "passagem_literal.py": "ORCAMENTO EXECUCOES TEXTO_MAX ENTRADA_MAX SAIDA_MAX",
    "grafo_revisao.py": "EVIDENCIA_REPETICOES EVIDENCIA_PAUSA_S REVISOR_INFRA_TENTATIVAS",
    "leases.py": "LEASE_S MAX_ATTEMPTS",
    "memory.py": "FATO_JOBS LIMPOS_MAX TEXT_MAX PATHS_MAX SIMILAR_QUERY_MAX SIMILAR_CANDIDATES RRF_K",
    "notas_gerente.py": "MAX",
    "nucleo.py": "TICK_S",
    "nucleo_mcp.py": "BYTES_POR_TOKEN",
    "regressao.py": "BYTES_POR_TOKEN",
    "observability.py": "TEXT_MAX RUN_DATA_MAX",
    "pipeline.py": "POLL_S FALLBACK_S",
    "pki.py": "CLIENT_DAYS",
    "projetos.py": "TICK_S",
    "projetos_backlog.py": "VEZ_MAX_S",
    "projetos_conducao.py": "LER_ATE RELER_S",
    "projetos_fim.py": "MERGE_PENDENTE_ESPERA_S MERGE_PENDENTE_MAX",
    "projetos_prompts.py": "EVENTOS_DA_ANTERIOR",
    "protocolo.py": "VERSAO PALAVRAS_MAX PASSOS_MAX RISCOS_MAX TRECHO_LINHAS",
    "provas.py": "MAX",
    "regua.py": "MAX_PENDENCIAS",
    "registro.py": "BINS MARCO",
    "replicas.py": "LEASE_S ELECTION_S LOCK_KEY",
    "saidas.py": "SAIDAS_S",
    "vagas_sombra.py": "REPETE_H",
    "sintetico_busca.py": "FRACAO",
    "status.py": "VIGIA_S RESUMO_H",
    "webhook_espera.py": "TICK_S TIMEOUT_S",
    "tickets.py": "POLL_S FALLBACK_S",
    "trem.py": "SAIDA_MAX",
}

# O hiperparâmetro do próprio aprendizado: some no registro com decaimento e no juiz único.
NUCLEO = {
    "aprendiz.py": "DIAS FROTA_MAX EXPLORA EXPLORA_APLICADO MIN_FECHADAS AMOSTRA_EFETIVA_MIN MARGEM Z_SOBE",
    "autoajuste.py": "K_MAX JANELA_DIAS PROVA_A_CADA REPETICOES",
    "condutancia.py": "MEIA_VIDA_DIAS JANELA_DIAS LAMBDA PISO PESO_FIXO",
    "condutancia_trajetos.py": "PESO_SINTETICO",
    "condutor.py": "AVALIAR_H PASSOS_MIN MEIA_VIDA_DIAS PISO PESO_QUALIDADE",
    "contexto/indice.py": "MIN_JOBS",
    "contexto/orcamento.py": "PRIOR_PADRAO PESO_PRIOR MEIA_VIDA_DIAS",
    "curvas.py": "SIGMA0 K_PRIOR",
    "decisoes.py": "HORIZONTE_DIAS",
    "decisoes_replay.py": "LAMBDA_ERRADA",
    "entrega.py": "PESO ERRADA_FATOR PESO_MULT PESO_DIAS PESO_MIN_JOBS PESO_CACHE_S",
    "sonho.py": "LIMIAR VELHA_DIAS JOBS_MIN HORAS_MIN",
    "forja.py": "MIN_JOBS MIN_JOBS_MACRO",
    "gargalos.py": "JANELA_DIAS",
    "nucleo_decisoes.py": "GUARDA_DIAS",
    "saida_sombra.py": "RODADAS ERRO_MAX REBAIXA VIES_MAX COBERTURA MIN_HIST DIAS",
    "vagas_sombra.py": "JANELA_H",
    "mecanismos.py": "USO_EXECUCOES ENVELOPE_EXECUCOES ENVELOPE_MIN EVIDENCIA_FRACAO EVIDENCIA_MIN",
    "memory.py": "RECENT_DAYS",
    "nucleo.py": "MIN_VALIDAS TOL_ACERTO TOL_CORRECOES GUARDA_JOBS QUEDA MIN_GUARDA",
    "nucleo_mcp.py": "DIAS MIN_AMOSTRAS EXPLORA_DIAS MIN_RAPIDO TOKENS_REF",
    "regressao.py": "RECENTE_N RECENTE_H BASE_DIAS MIN_N FATOR REPETIR_H SUSPEITO_MIN_TOKENS",
    "nucleo_merge.py": "DIAS PESO_MIN MIN_ENTREGUES MIN_GUARDA",
    "juiz.py": "DELTA P_SOBE P_DESCE N_MIN PESO_PRIOR TIQUES_LIMPOS ENTREGA_DUVIDA",
    "aprendiz_migracao.py": "CONCORDANCIA",
    "sessao.py": "PESO_TOKENS",
    "registro.py": "MEIA_VIDA_DIAS N_MIN",
    "sintetico_real.py": "MINIMO Z_CONVERGE",
    "sintetico_receitas.py": "EPSILON",
    "sintetico_tokens.py": "ERRO_MAX",
    "status.py": "LENTO_AMOSTRAS",
    "turnos.py": "ESPERA_PORTAO CAUDA_MIN",
    "teto_turnos.py": "FATOR_SOBE FATOR_DESCE FATOR_MAX",  # o quantil p95 × 1,3 dos turnos (registro.py) substitui o fator
    }

# As tabelas (dicionários e tuplas com números, e as duas sem número literal que decidem): engenharia, núcleo e, em
# UM_A_UM, os estimadores e as decisões. Elas são os alvos que mais pesam: o orçamento B, os priors do sintético.
TABELAS_ENGENHARIA = ("db.py:DEFAULT_SETTINGS decisoes_ao_vivo.py:PONTOS esteira.py:LIMITES esteira.py:LIMITE_DO_ALERTA "
                      "github.py:ESPERAS_MERGE nucleo_esteira.py:OPERACIONAIS observability.py:PRICES "
                      "projetos_conducao.py:ALERTAS_GASTO protocolo.py:TETO sintetico_busca.py:ESPACO "
                      "sintetico_busca.py:RODADAS sintetico_tokens.py:PRECO triagem.py:_MORTO "
                      "contexto/orcamento.py:DEGRAUS_VARIAVEL contexto/orcamento.py:DEGRAUS_INTEIRO agenda.py:LIMITES")
TABELAS_NUCLEO = ("condutancia.py:PRIOR_PRIMEIRO condutancia.py:PRIOR_OUTROS condutancia.py:BENCH "
                  "estimadores.py:TURNOS estimadores.py:DURACAO estimadores.py:ORCAMENTO estimadores.py:MCP "
                  "estimadores.py:CATALOGO")
# Tabelas sem número literal (listas de modelos, efeitos construídos): o teste as acha pelo nome.
SEM_NUMERO = ("roteador.py:NIVEIS_PADRAO", "sintetico_trajetos.py:EFEITOS")

# Estimadores e decisões, um a um, com a medida que os move.
UM_A_UM: dict[str, Alvo] = {
    "forja.py:CATALOGO_TOKENS": _e("tokens de esquema de um MCP medido pela ponte (mediana, nucleo_mcp)"),
    "forja.py:NOVO_TURNO_TOKENS": _e("tokens novos de um turno de chamada (entrada não cacheada do turno, agent_runs)"),
    "forja.py:CONTEXTO_TURNO_TOKENS": _e("cache lido por turno no passo (mediana de cache_read_tokens / turns)"),
    "sessao.py:TOKENS_REF": _e("leitura de uma rodada do Fixer que passou de primeira (p90, agent_runs)"),
    "sessao.py:PRECO_CRIACAO": _e("preço do token gravado no cache sobre o de entrada, por modelo"),
    "compactar.py:LIMITE": _e("tokens do contexto em que a compactação paga (agent_runs: tokens antes e depois)"),
    "compactar.py:FRACAO_JANELA": _e("fração da janela em que o contexto medido ainda é o do modelo, antes da compactação da CLI"),
    "compactar.py:JANELAS": _G,
    "compactar.py:JANELA_PADRAO": _G,
    "condutancia.py:C_REF_USD": _e("custo mediano por job entregue (conectoma)"),
    "contexto/indice.py:K": _e("posição do arquivo tocado no ranking do índice (replay)"),
    "contexto/indice.py:SEMENTES": _e("posição do arquivo tocado no ranking do índice (replay)"),
    "contexto/indice.py:PESO_CITADO": _e("acerto do caminho citado na issue contra a nota do índice (replay)"),
    "contexto/indice.py:BLOCO_MAX": _e("tokens do bloco do índice nos passos que passaram de primeira"),
    "contexto/orcamento.py:CRESCIMENTO_FIX": _e("tokens não cacheados de cada rodada do Fixer contra a anterior"),
    "contexto/orcamento.py:PRECO_PREFIXO": _e("preço do token cacheado sobre o não cacheado, por modelo"),
    "contexto/replay.py:BUSCA_TOKENS": _e("tokens de um turno de busca (agent_runs)"),
    "codigo.py:TEXTO_MAX": _e("tokens da resposta da busca de código usados pelo agente"),
    "curvas.py:Y_FILA": _e("valor por CPU·hora da task que esperou na fila"),
    "externo.py:FOLGA_S": _e("p99 do tempo de subir a imagem e o contêiner"),
    "falhas.py:GATE_MAX": _e("caracteres da saída do gate que o Fixer citou (p95)"),
    "falhas.py:TOTAL_MAX": _e("caracteres da falha inteira que o Fixer usou (p95)"),
    "fatos.py:BLOCO_MAX": _e("tokens do bloco de fatos nos passos que passaram de primeira (p75)"),
    "fatos.py:DO_PROJETO": _e("fatos citados pelo agente por passo (p95)"),
    "fila_sombra.py:ESFORCO_PADRAO_H": _e("duração mediana da task sem histórico do tipo"),
    "largada.py:LARGADA_S": _e("tempo até o prefixo do primeiro passo do grupo estar em cache (leitura de cache do segundo)"),
    "largada.py:CACHE_S": _e("vida do cache de prompt do provedor (5 min por padrão)"),
    "forja.py:CHARS_POR_TOKEN": _e("caracteres por token da saída, por modelo"),
    "forja.py:USD_POR_MTOK": _e("preço médio do milhão de tokens de entrada não cacheada pago"),
    "forja.py:CUSTO_FORJA": _e("V gasto para forjar e provar uma ferramenta"),
    "forja.py:PESADO_S": _e("p90 da duração das chamadas de ferramenta"),
    "forja.py:PESADO_MB": _e("p90 da memória das chamadas de ferramenta"),
    "forja.py:DISCO_MB": _e("p90 do disco gravado pelas chamadas de ferramenta"),
    "forja.py:SAIDA_CHARS": _e("p90 dos caracteres de saída das chamadas de ferramenta"),
    "gargalos.py:FILA_MIN_H": _e("p75 da espera na fila por passo"),
    "gargalos.py:OCUPACAO_ALTA": _e("ocupação dos workers acima da qual a fila cresce"),
    "gargalos.py:RETRABALHO_ALTO": _e("fração de rodadas de fix por job (p75)"),
    "gargalos.py:CARGA_ALTA": _e("carga da máquina acima da qual o passo atrasa"),
    "grafo_dividir.py:PEDIDO_CURTO": _e("rodadas que um pedido curto do gerente leva para fechar"),
    "grafo_dividir.py:PEDIDO_CURTO_CHARS": _e("tamanho do pedido do gerente que fecha numa rodada (p75)"),
    "grafo_dividir.py:REPETE": _e("sobreposição de palavras entre critérios de subitens que repetiram"),
    "grafo_dividir.py:CUSTO_MIN_FEITOS": _e("itens feitos que bastam para a mediana de custo do projeto estabilizar"),
    "grafo_plano.py:TURNOS_FOLGA": _e("turnos por passo, por agente, modelo e tamanho do plano (p95 × 1,3)"),
    "grafo_plano.py:TURNOS_MIN": _e("turnos por passo, por agente, modelo e tamanho do plano (p95 × 1,3)"),
    "grafo_plano.py:TURNOS_MAX_X": _e("turnos por passo, por agente, modelo e tamanho do plano (p95 × 1,3)"),
    "grafo_revisao.py:CRITIQUE_DIFF_MAX": _e("caracteres do diff que o Revisor leu antes de decidir (p95)"),
    "grafo_revisao.py:REVISOR_LEVE_TURNOS": _e("turnos da revisão leve que aprovou (p95 × 1,3)"),
    "grafo_revisao.py:REVISOR_ENXUTA_LINHAS": _e("linhas do diff a partir das quais a revisão inteira esgota o tempo (p10)"),
    "grafo_revisao.py:CONFIANCA_BLOQUEIO": _e("calibração da confiança do Revisor contra o bloqueante confirmado"),
    "memory.py:BLOCK_MAX": _e("tokens do bloco de memória nos passos que passaram de primeira (p75)"),
    "memory.py:SIMILAR_MAX": _e("jobs parecidos citados pelo agente por passo (p95)"),
    "memory.py:SIMILAR_MIN_TERMS": _e("termos em comum dos jobs parecidos que o agente usou"),
    "memory.py:SIMILAR_BLOCK_MAX": _e("tokens do bloco de jobs parecidos nos passos que passaram de primeira (p75)"),
    "memory.py:SIMILAR_MIN_SENSE": _e("similaridade dos jobs parecidos que o agente usou (p10)"),
    "notas_gerente.py:NO_PROMPT": _e("notas do gerente citadas pelo agente por passo (p95)"),
    "nucleo_mcp.py:PARTIDA_MIN_S": _e("partida do MCP pela ponte (mcps_medidos)"),
    "nucleo_mcp.py:MEMORIA_MIN_MB": _e("memória do MCP pela ponte (mcps_medidos)"),
    "nucleo_mcp.py:OCIOSO": _e("fração das execuções do MCP sem chamada (mcps_medidos)"),
    "nucleo_mcp.py:TOKENS_MIN_OCIOSO": _e("tokens do catálogo do MCP por turno (mcps_medidos)"),
    "projetos_fim.py:AUTO_CURA_ESPERA_S": _e("tempo até a causa do parado sumir (worker reiniciado, nota nova)"),
    "provas.py:BLOCO_MAX": _e("tokens do bloco de provas nos passos que passaram de primeira (p75)"),
    "recursos.py:ESPERA_H": _e("p90 da espera por CPU dos gates"),
    "recursos.py:LEVES_ESPERA_S": _e("p90 da espera dos passos leves"),
    "saidas.py:LIMITE_PALAVRAS": _e("palavras da saída que o próximo passo usou (p95)"),
    "sintetico.py:SIGMA": _e("dispersão do log do custo e da duração dos jobs reais"),
    "sintetico.py:CRESCIMENTO_FIX": _e("tokens não cacheados de cada rodada do Fixer contra a anterior"),
    "sintetico.py:CAUSAL": _e("fração da diferença retomada x sessão nova que é do recomeço (lente de sessao.py)"),
    "sintetico.py:CONTEXTO_RODADA": _e("contexto que cada rodada do Fixer soma à sessão (agent_runs.data.contexto)"),
    "sintetico.py:CONTEXTO_LONGO": _e("faixa de contexto a partir da qual a retomada acerta menos"),
    "sintetico.py:ETA_CLASSE": _e("triagens reais que leram infra como código"),
    "sintetico.py:ETA_CLASSE_INVERSA": _e("triagens reais que leram código como infra"),
    "sintetico.py:P_NOTA_GERENTE": _e("rodadas reais que receberam nota do gerente"),
    "sintetico.py:P_QUADROS_VAZIOS": _e("conferências visuais reais que voltaram vazias"),
    "sintetico.py:LIVRES_HOJE": _e("CPUs livres da máquina com a fila vazia (heartbeat)"),
    "sintetico.py:P_MAPA_ACERTA_CRITERIO": _e("acerto real do mapa do fluxo no teste fora do critério"),
    "sintetico.py:P_EVIDENCIA_VE": _e("acerto real da evidência barata antes do gate"),
    "sintetico.py:P_AUDITOR_PEGA": _e("acerto real do Auditor da prova"),
    "sintetico.py:P_CRITERIO_NO_PLANO": _e("acerto real do critério virando teste no plano"),
    "sintetico.py:CRITERIO_NO_PLANO_PLAN": _e("tokens do plano com a tabela do critério contra sem ela"),
    "sintetico.py:ESCALAR_APOS": _e("espelho de grafo_escalar.RODADAS no simulador"),
    "sintetico.py:P_FIX_SEM_LIGACAO": _e("rodadas reais do Fixer que não mexeram no que bloqueou"),
    "sintetico.py:P_FATOS_JA_MEDIU": _e("tarefas reais em que o fato do projeto já trazia a medida"),
    "sintetico.py:GATE_UMA_PASSADA": _e("fração real do tempo do gate poupada pela passada única"),
    "sintetico.py:P_CACHE_ESCONDE": _e("defeitos reais escondidos pelo cache dos grupos"),
    "sintetico.py:P_EXPLORAR_MEDE": _e("chamadas reais do explorar do oráculo que mediram o que a tarefa pedia"),
    "sintetico.py:P_EXPLORAR_A_TOA": _e("chamadas reais do explorar em tarefa que não precisava"),
    "sintetico.py:P_MEMORIA_SERVE": _e("provas parecidas reais que trouxeram o teste certo"),
    "sintetico.py:P_GATE_TURNO_VE": _e("falhas dos gates que os grupos ligados do gancho Stop já tinham pegado (gate_stop)"),
    "sintetico.py:GATE_TURNO_MAX": _e("espelho de ganchos.TETO_STOP do worker no simulador"),
    "sintetico.py:PLANO_JUNTO_AJUDA": _e("acerto do Coder com o plano na mesma sessão contra o do Planner (braço plano_no_coder)"),
    "sintetico.py:PLANO_JUNTO_LEITURA": _e("tempo do código na sessão do plano contra o código depois da passagem"),
    "sintetico.py:R_CONSELHEIRO": _e("acerto da rodada do Fixer barato com conselheiro contra o barato sozinho e o forte"),
    "sintetico_clientes.py:VAGAS_GATES_HOJE": _e("vagas de gates do worker (heartbeat)"),
    "sintetico_clientes.py:AGENTES_MAX_HOJE": _e("passos de agente simultâneos na fila (heartbeat)"),
    "sintetico_clientes.py:CPUS": _e("CPUs da máquina (heartbeat)"),
    "sintetico_clientes.py:ESPERA_MAX_H": _e("p99 da espera na fila"),
    "sintetico_tokens.py:SAIDA_PADRAO": _e("tokens de saída medianos por passo"),
    "sintetico_tokens.py:CRESCIMENTO_FIX": _e("tokens não cacheados de cada rodada do Fixer contra a anterior"),
    "trem.py:ESPERA_S": _e("intervalo entre PRs prontos para o mesmo lote"),
    "condutancia_trajetos.py:BENCH_ACERTO": _e("acerto de cada trajeto no benchmark e em produção"),
    "contexto/blocos.py:CPT": _e("caracteres por token de cada tipo de bloco, por modelo"),
    "contexto/orcamento.py:ORCAMENTO": _e("p75 dos tokens não cacheados dos passos que passaram de primeira, por passo e nível"),
    "contexto/orcamento.py:PRIOR_UTIL": _e("utilidade medida de cada bloco do contexto (replay)"),
    "fila_sombra.py:CUSTO_DO_PASSO": _e("custo mediano de cada passo"),
    "forja.py:FRACAO": _e("fração do custo que cada forma forjada tirou, medida no braço dela"),
    "sintetico.py:CUSTO_USD": _e("custo dos passos reais por tipo e nível (log-normal)"),
    "sintetico.py:DURACAO_MIN": _e("duração dos passos reais por tipo e nível (log-normal)"),
    "sintetico.py:R_MODELO": _e("acerto real de cada modelo por nível"),
    "sintetico.py:PI_REVISOR": _e("bloqueantes reais confirmados do Revisor"),
    "sintetico.py:PI_FALSO_BLOQ": _e("bloqueantes reais do Revisor que não se confirmaram"),
    "sintetico.py:PENALIDADE_DIVISAO_ERRADA": _e("custo real das divisões desfeitas"),
    "sintetico_tipos.py:MISTURAS": _e("mistura real de tipos de tarefa por projeto"),
    "sintetico_tipos.py:DIFICULDADE": _e("dificuldade real por tipo de tarefa"),
    "sintetico_tipos.py:P_DIFICULDADE": _e("distribuição real das dificuldades"),
    "sintetico_tokens.py:TURNOS": _e("turnos reais por passo (registro: turnos)"),
    "sintetico_tokens.py:PREFIXO": _e("tokens do prefixo reais por passo"),
    "sintetico_tokens.py:SAIDA_TURNO": _e("tokens de saída por turno reais"),
    "sintetico_trajetos.py:EFEITOS": _e("efeito real de cada etapa do trajeto, medido no intercalado"),
    # Decisões
    "contexto/bracos.py:BRACOS": _d("os braços dos mecanismos de contexto (o aprendiz escolhe entre eles)"),
    "grafo_revisao.py:REVISOR_AUTO": _d("o Revisor de cada agente programador (acerto por custo da revisão)"),
    "roteador.py:NIVEIS_PADRAO": _d("os modelos de cada nível (D3: acerto por custo)"),
    "grafo_criterio.py:REESCRITAS": _d("reescrever o critério de novo ou seguir (acerto dos gates seguintes)"),
    "grafo_dividir.py:RODADAS": _d("dividir o item depois de tantas rodadas (entrega do item por custo)", caro=True),
    "grafo_dividir.py:RODADAS_SEM_CORRECAO": _d("dividir sem correções restantes (entrega do item por custo)", caro=True),
    "grafo_dividir.py:CUSTO_X": _d("dividir o item caro (entrega do item por custo)", caro=True),
    "grafo_dividir.py:FIXES_DEPOIS": _d("correções do primeiro subitem (entrega do subitem por custo)"),
    "grafo_escalar.py:ESCRITAS_MAX": _G,
    "grafo_escalar.py:ESCRITA_FRACAO": _G,
    "grafo_escalar.py:LETRAS_MIN": _G,
    "grafo_escalar.py:RESUMO_MIN": _G,
    "grafo_escalar.py:RODADAS": _d("subir o Fixer para o modelo forte depois de tantas rodadas sem avanço"),
    "grafo_gates.py:PASSAGENS": _d("rodar os gates de novo na mesma rodada (falha confirmada contra instável)"),
    "grafo_gates.py:REPLANOS_MAX": _d("replanejar depois do fix sem ligação (gates seguintes)"),
    "grafo_plano.py:MAX_PERGUNTAS": _d("o Planner pergunta de novo ou decide (rodadas até entregar)"),
    "grafo_revisao.py:REVISOR_PASSADAS": _d("segunda passada do Revisor (bloqueante confirmado por custo)"),
    "grafo_revisao.py:TETO_REVISOR": _d("parar de revisar depois de tantos bloqueantes sem avanço", caro=True),
    "teto.py:RODADAS": _d("correções a mais a cada diagnóstico no teto (entrega por custo das rodadas)", caro=True),
    "espera_nota.py:PRAZO_S": _d("esperar a nota do gerente ou a esteira escrever a dela (entrega por tempo parado)"),
    "teto.py:DIAGNOSTICOS_MAX": _d("diagnósticos com a nota do gerente antes de o job parar", caro=True),
    "projetos.py:TENTATIVAS": _d("repetir o item que falhou (entrega do item)", caro=True),
    "projetos.py:CONFLITOS": _d("repetir o item que não entrou por conflito (entrega do item)"),
    "projetos.py:RESOLUCOES": _d("tentar resolver o conflito de novo (entrega do item)"),
    "projetos.py:TEMPO_MAX": _d("repetir o item que parou pela máquina (ponto repetir)", caro=True),
    "projetos_fim.py:AUTO_CURA_MAX": _d("devolver sozinho o item parado (entrega do item)"),
    "regua.py:PEDIDOS_MAX": _G,
    "regua.py:RODADA_APROVA": _d("aprovar com achados na rodada (rodadas e acerto do item seguinte)"),
    "limites.py:ALTO": _d("o uso da janela do plano a partir do qual o roteador passa a vez a outro provedor (entrega por custo)"),
    "roteador.py:LONGA": _d("modelo do passo pelo tamanho da issue (D3: acerto por custo)"),
    "roteador.py:CURTA": _d("modelo do passo pelo tamanho da issue (D3: acerto por custo)"),
    "saidas.py:FALHAS_PROBLEMA": _d("abrir o problema depois de tantas falhas da saída"),
    "teto_turnos.py:RETOMADAS": _d("retomar o passo que bateu no teto ou parar (entrega por custo)"),
    "trem.py:LOTE": _d("tamanho do lote do trem de merge (itens entregues por hora de merge)"),
    "trem.py:REFAZER": _d("testar o lote de novo quando a principal muda (lote que entra)"),
}


def catalogo() -> dict[str, Alvo]:
    """"arquivo:NOME" → Alvo, para toda constante numérica de módulo de orchestrator/app."""
    out: dict[str, Alvo] = {}
    for tabela, alvo in ((ENGENHARIA, _G), (NUCLEO, _N)):
        for arq, nomes in tabela.items():
            if not (AQUI / arq).exists():  # um arquivo só da nuvem (nuvem.py), ausente no motor community
                continue
            for n in nomes.split():
                out[f"{arq}:{n}"] = alvo
    for nomes, alvo in ((TABELAS_ENGENHARIA, _G), (TABELAS_NUCLEO, _N)):
        for k in nomes.split():
            out[k] = alvo
    for chave, alvo in UM_A_UM.items():
        if ":" in chave and not (AQUI / chave.split(":")[0]).exists():
            continue
        if chave in out:
            raise ValueError(f"{chave} classificada duas vezes")
        out[chave] = alvo
    return out


def resumo() -> dict:
    cat = catalogo()
    por = {g: sorted(k for k, a in cat.items() if a.grupo == g) for g in GRUPOS}
    return {"total": len(cat), "por_grupo": {g: len(v) for g, v in por.items()},
            "decisoes_caras": sorted(k for k, a in cat.items() if a.caro),
            "estimadores": {k: cat[k].medida for k in por["estimador"]},
            "decisoes": {k: cat[k].medida for k in por["decisao"]}}

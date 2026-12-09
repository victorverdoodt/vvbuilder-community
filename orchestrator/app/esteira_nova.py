"""A esteira proposta pelo estudo das intervenções do dono no DW3 (seção 4.5 do artigo): cada mudança tem um nome e liga
por projeto, na coluna esteira_nova (lista de nomes). Nada liga sozinho: o DW3 segue com a esteira de hoje, e a nova vai
para um projeto de validação, para a comparação ficar limpa.

    visual_fechada   a conferência visual que não viu os quadros (sem o MCP visao, sem chamar ver_frame, ou o passo que
                     falhou) é inconclusiva: o item não junta sozinho, uma pessoa aprova (graph.visual_inconclusiva).
    gate_uma_passada o item que fecha um marco roda os gates numa passada só, com o cache dos grupos que não mudaram, em
                     vez da suíte inteira sem cache (e de duas passadas nas correções) (graph.modo_do_cache).
    smoke_antes      os gates rodam antes o smoke do vvbuilder.json (a evidência barata); se ele falha ou grava
                     nao_alcancado, o passo vai ao Fixer sem a suíte nem o contrato (worker steps.smoke_do_gate).
    fix_exige_diff   a rodada do Fixer que não mexe no que bloqueou (nenhum arquivo, só documentação, ou fora dos arquivos
                     e pastas que os bloqueantes do Revisor citam) volta ao Planner, uma vez por job, e o Fixer roda de
                     novo com o plano novo (graph.after_fix, graph.replan).
    reserva_estimativa  o despacho reserva, para cada item rodando, a estimativa dele (a mediana do custo por turno dos
                     feitos da mesma classe, marco ou comum, vezes os turnos do item) menos o que ele já gastou, em vez da média dos feitos vezes os rodando; e o log do
                     projeto avisa a 50% e a 90% do teto (projetos.reserva_por_estimativa, projetos.alertar_gasto).
    vigia            o vigia de eventos do projeto (status.py): avisos de item feito, falha, espera, passo lento, projeto
                     parado e o resumo periódico, em /api/projetos/{id}/avisos e no VVBUILDER_AVISOS_URL.
    descobrir        no item marcado ("descobrir": true ou "marco": true no backlog), o passo discover confere as suposições
                     do plano no oráculo, no guia e no decompilado antes do código, e as descobertas vão no fim do plano
                     (graph.descobrir).
    documentar       o item que entra ganha a ficha: tempo, custo, rodadas e modelos, a mídia das evidências conferida
                     (a imagem abre e tem tamanho) e a frase de achado do Revisor, em /api/projetos/{id}/fichas e no aviso
                     de item feito do vigia (ficha.py). O texto do paper fica com o dono.
    auto_cura        o item parado por tempo ou pela máquina (TEMPO_MAX vezes seguidas, fora a cota) volta sozinho para a
                     fila, como no Retomar, até projetos.AUTO_CURA_MAX vezes (padrão 2), projetos.AUTO_CURA_ESPERA_S
                     depois de parar (padrão 600) e só com um worker saudável no ar; enquanto isso o projeto espera em
                     vez de parar (projetos.curavel, projetos._curar_parados_por_tempo).
    regulador        o ajuste de CPUs do worker (worker ajuste.py) aplica a recomendação nos jobs do projeto, dentro da
                     faixa do dono e do teto global (as variáveis do ajuste no worker), com o worker em "observar" para o resto
                     (graph.extra_do_passo manda "ajuste": "aplicar").
    delegacao        a política de delegação do projeto vale (delegacao.py): retomar, aprovar seguindo o Revisor,
                     corrigir infraestrutura e atualizar em folga, com prazo e escopo; o teto, o critério, os testes e o
                     Docker do PC ficam com o dono.
    criterio_auditado depois do Revisor aprovar, o Auditor da prova (outro agente, sessão nova) confere se o código que
                     prova o critério mede o que ele pede: cada frase com campo e trecho, a ação pela entrada real, os
                     campos medidos (não copiados nem lidos duas vezes), nenhum atalho só da prova e a mídia mostrando a
                     ação; mais as perguntas do item ("auditoria" no backlog). "Não" com o trecho volta ao Fixer
                     (grafo_auditoria.py).
    escalar_modelo   duas rodadas do Fixer sem avanço medido (o mesmo bloqueio antes e depois de cada uma) e a próxima vai
                     no modelo forte ("modelo_forte" do item ou o irmão forte do modelo, deepseek-flash -> deepseek-v4-pro),
                     dentro do teto; quando o bloqueio muda, volta ao modelo de antes (grafo_escalar.py).
    criterio_no_plano cada frase do critério do item vira, no plano e antes do código, um teste com a fonte da medida (a
                     entrada, a RAM ou a tela de cada instância, o servidor), nunca um hook ou variável só da prova; faltando,
                     o Planner reescreve a tabela; o Auditor confere a fonte declarada (grafo_criterio.py).
    explorador       o MCP oraculo ganha a ferramenta explorar no plano, no código e na correção: até 8 sequências de
                     botões (tocar ou segurar por N quadros) a partir do mesmo save state, cada uma comparada com a rodada
                     sem entrada, e a tabela entrada -> bytes da RAM e tela que mudaram (worker oraculo_explorar.py).
    memoria_itens    cada item que entra grava a prova (o critério, os arquivos de teste, ferramenta e evidência do diff, o
                     mapeamento da auditoria e o resumo do Revisor); o plano e o discover do item novo recebem as provas
                     mais parecidas do projeto (provas.py, GET /api/projetos/{id}/provas).

    nota_viva        a nota do gerente chega à sessão viva do agente: o worker para a CLI na próxima volta de ferramenta (a
                     nota urgente, na hora) e retoma a mesma sessão com a nota, pedindo que o agente confirme no log que
                     leu; e o log do agente com "bloqueio", "reverti", "desisti" ou "fora do escopo" vira alerta no "Precisa
                     de você" (worker nota_viva.py, notas_gerente.alertar). DW3, 05/11: a nota 128 chegou ao 421 às 12:57
                     e o fix-7 desistiu às 12:59 sem lê-la.
    dividir          o item que patina (4 rodadas do Fixer ou mais no item, contando as tentativas anteriores, as correções
                     no fim com 3 ou mais, ou o custo 3 vezes a mediana dos itens feitos) se divide: o Planner propõe de 2 a
                     4 pedaços com dependência, cada frase do critério num deles; o item fica com o primeiro (este job
                     segue com ele) e os outros entram na fila, com o caderno e as notas do item, pelo backlog na
                     principal (grafo_dividir.py, projetos_divisao.py). DW3, 05/11: o 28 e o 62 patinaram a madrugada até
                     a divisão à mão.

    mapa_fluxo       em todo item de projeto, antes do plano, o passo fluxo mapeia o fluxo inteiro do critério (estados,
                     sinais, endereços e o que cada lado entrega) e o valida de ponta a ponta numa cópia até o critério
                     passar; o mapa vai no prompt do Planner e no fim do plano, e com ele no do Coder e no do Fixer
                     (grafo_plano.mapear_fluxo). DW3, 05/11: o item 28 levou ~22 h e 21 rodadas indo de etapa em etapa.

    verificar_bloqueantes  todo bloqueante do Revisor passa por um modelo barato (o irmão barato do modelo do Revisor, ou
                     a regra "verificador") antes de ir ao Fixer; o que ele não confirma vira importante, marcado em
                     rebaixado (grafo_revisao.verificacao, worker passo_agente.verificar_seguranca). Um bloqueante falso
                     custa uma rodada do Fixer (~US$ 0,43 e 10 a 40 min no DW3).

    teto_revisor     a 3ª revisão com bloqueante no job não vai direto a outro fix: o job fica aguardando a nota do gerente,
                     uma vez por job (grafo_revisao.teto_do_revisor, espera_nota.py). As duas vêm do post de code review
                     do time do Claude Code (média de revisões até passar de 2,08 para 1,32; PRs com 5+ de 8,9 a 1,5%).

    fatos_projeto    o registro dos fatos do projeto, com selo (MEDIDO com a fonte, NÃO MEDIDO, CAIU com o motivo): o agente
                     escreve na seção "## Fatos" do NOTAS.md do caderno, quem acompanha pelo POST /api/projetos/{id}/fatos,
                     e todo passo de agente do item (plan, code, fix, critique, analyze) recebe os fatos do item e os mais
                     parecidos do projeto antes da parte do job, com teto de ~1.500 tokens (fatos.py). DW3, 06/11: o 427
                     voltou ao fix pela batalha que trava o Item, que o mapa e a nota 198 já davam como caída; o endereço
                     0x8009EA74 foi consultado no oráculo em 3 passos do 425.

    plano_revisado   em sombra: depois do plano, um "plan" numa sessão nova, sem a conversa do Planner, confere se o plano
                     está pronto para o Coder (zero decisões em aberto, os arquivos citados existem, nada que o repo já
                     tenha ou a issue não peça) e só registra o veredito (grafo_plano_revisao.py). Do elephant-goldfish do
                     Google; a medida é o "refazer" contra as rodadas de correção, GET /api/esteira/plano-revisao.

    especificar      spec driven: depois do plano e antes do Coder, o passo spec grava a especificação no workspace VVPost
                     pelas ferramentas do MCP vvpost (a página de proposta, os requisitos, o contrato e os cenários ligados
                     a eles, ainda falhando) e o resumo vai no fim do plano; o Coder implementa até os cenários passarem
                     (grafo_plano.especificar). Mudança só de tela, texto ou refatoração responde "Nada a especificar".
                     Auditoria de 09/12: o Planner não gravava nada e o Coder escrevia o contrato junto com o código.

    etapas_conversam o mecanismo canal ligado (mecanismos.py): todo passo de agente tem o MCP canal, conversa no canal do
                     job (o chat do balão do plugin), pergunta e delega a outra etapa (canal_perguntar, canal_delegar) e
                     recebe o bloco "Canal do job". Pedido do Victor, 09/12; o modo local sobe com ela.

VVBUILDER_ESTEIRA_NOVA (nomes separados por vírgula) liga para todo projeto; "todas" liga tudo.
"""

from __future__ import annotations

import os

from . import db

MUDANCAS = ("visual_fechada", "gate_uma_passada", "smoke_antes", "fix_exige_diff", "reserva_estimativa", "vigia", "descobrir",
            "documentar", "auto_cura", "regulador", "delegacao",
            "criterio_auditado", "escalar_modelo", "criterio_no_plano", "explorador", "memoria_itens",
            "nota_viva", "dividir", "mapa_fluxo", "verificar_bloqueantes", "teto_revisor", "fatos_projeto",
            "plano_revisado", "especificar", "etapas_conversam")


def _do_ambiente() -> set[str]:
    nomes = {n.strip() for n in (os.environ.get("VVBUILDER_ESTEIRA_NOVA") or "").split(",") if n.strip()}
    return set(MUDANCAS) if "todas" in nomes else nomes & set(MUDANCAS)


def ligadas(projeto: int | str | None, item: object = None) -> set[str]:
    """As mudanças ligadas no projeto: as do ambiente, as que o núcleo subiu sozinho (nucleo_esteira.py; em guarda, só na
    metade intercalada dos itens) e as que o dono ligou. Fora de projeto, só as do ambiente."""
    nomes = _do_ambiente()
    if projeto in (None, ""):
        return nomes
    from . import nucleo_esteira
    nomes = nomes | nucleo_esteira.ligadas(projeto, item)
    try:
        row = db.one("SELECT esteira_nova FROM projetos WHERE id = %s", int(projeto)) or {}
    except (ValueError, TypeError):
        return nomes
    return nomes | {n for n in (row.get("esteira_nova") or []) if n in MUDANCAS}


def ligada(ticket: dict | None, nome: str) -> bool:
    """A mudança está ligada para o job deste ticket? Só itens de projeto (e o ambiente) ligam."""
    t = ticket or {}
    return nome in ligadas(t.get("projeto") if t.get("kind") == "projeto" else None, t.get("item"))


def normalizar(nomes: list[str]) -> list[str]:
    """A lista que o PATCH do projeto grava: só nomes conhecidos, sem repetição, na ordem de MUDANCAS."""
    pedidas = {str(n).strip() for n in nomes}
    desconhecidas = pedidas - set(MUDANCAS)
    if desconhecidas:
        raise ValueError(f"mudança desconhecida: {', '.join(sorted(desconhecidas))} (conhecidas: {', '.join(MUDANCAS)})")
    return [n for n in MUDANCAS if n in pedidas]

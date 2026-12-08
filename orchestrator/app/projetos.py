"""Projetos: um objetivo grande levado pela esteira do começo ao fim, num repositório (vazio ou não), no modo de
investigação.

O caso que motivou é o benchmark de engenharia reversa: um repositório vazio, uma ideia ("multiplayer online para um
jogo de PS1") e a ROM do usuário na entrada do worker (worker/vvbuilder_worker/entrada.py). Um projeto tem duas fases:

    planejamento  um job só, que não implementa o objetivo: escreve a visão, a arquitetura e as decisões no VVPost,
                  define os gates no vvbuilder.json (com um esqueleto que já passa neles) e o backlog em
                  projeto/backlog.json. Esse job é o único que pode criar os arquivos dos gates (o worker reverte a
                  mudança deles em qualquer outro) e sempre espera a aprovação de uma pessoa no painel: o plano e os
                  gates decidem o resto do projeto.
    execução      cada item do backlog vira um job comum da esteira. Gates e Revisor seguem valendo; aprovado sem
                  achado bloqueante, o PR entra sozinho e o próximo item começa. Um item começa quando os de que ele
                  depende (depende_de) entraram; sem depende_de no arquivo, ele depende do anterior (a ordem). Até
                  `paralelo` itens rodam juntos (1 por padrão: um por vez, na ordem). Depois de cada item, o backlog é
                  lido de novo da branch principal: o item que descobriu que o plano estava errado ajusta os itens que
                  ainda não começaram (os feitos ficam). O PR que não entra por conflito com outro item que entrou antes
                  volta sobre a branch nova, sem contar como falha (até CONFLITOS vezes).

Todos os jobs do projeto rodam no modo de investigação (o mecanismo "investigacao": o REA com DeepSeek) e com o mesmo
agente e modelo. O teto do projeto (teto_usd) soma o gasto de agentes de todos os jobs dele: antes de cada passo, o
budget.check para o job no teto (budget_exceeded), e nenhum item novo começa. O teto do próprio job (o gasto por job,
os turnos de um passo) para só o item ("parado"): os outros seguem, os que dependem dele esperam, e o Retomar do job o
devolve. O projeto para ("parado", com o motivo) no teto dele ou do cliente, quando o plano é recusado ou quando um item
falha duas vezes; POST /api/projetos/{id}/retomar segue de onde
parou (com teto novo, se veio).

Repositório vazio: o worker faz o commit inicial (steps.start_empty) antes do primeiro passo. O repositório precisa
ser do GitHub (kind github, com conexão): o backlog é lido pela API e os PRs entram pelo merge.

Este arquivo tem as constantes, o schema e o init; o resto mora nos projetos_*.py, por fluxo: os prompts
(projetos_prompts), o backlog e a vez de quem conflita (projetos_backlog), o tick que conduz o projeto
(projetos_conducao), o fim de cada item com a auto-cura e o merge pendente (projetos_fim) e a API (projetos_api). Tudo o
que eles definem volta para cá no fim do arquivo, e eles chamam um ao outro por projetos.X, como no graph.py.
"""

from __future__ import annotations

import os
import re
import time  # noqa: F401 - os testes trocam projetos.time
from typing import Callable

from fastapi import APIRouter

# Os módulos que os submódulos usam ficam importados aqui também: os testes trocam projetos.db, projetos.github...
from . import cotas, db, delegacao, esteira_nova, ficha, github, recursos, roteador  # noqa: F401

router = APIRouter()

BACKLOG = "projeto/backlog.json"
TICK_S = 10.0
# Um item que falhou volta uma vez, com o motivo da falha no prompt; na segunda, o projeto para.
TENTATIVAS = 2
# O PR de um item que não entrou por conflito (outro item entrou antes na mesma parte) volta sem contar como falha.
CONFLITOS = 3
# O PR aprovado que conflitou não é refeito: um job junta a branch principal na branch do PR, resolve só o conflito e
# passa de novo pelos gates e por uma passada do Revisor no que o conflito mexeu. Replaneja só depois de RESOLUCOES
# resoluções que não deram certo. VVBUILDER_PROJETO_RESOLVER_CONFLITO=0 volta a replanejar sempre.
RESOLUCOES = 2
RESOLVER_CONFLITO = (os.environ.get("VVBUILDER_PROJETO_RESOLVER_CONFLITO") or "1") != "0"
# O teto de itens juntos por projeto (paralelo): 4 por padrão; a máquina com folga sobe por VVBUILDER_PROJETO_PARALELO_MAX.
PARALELO_MAX = max(1, min(int(os.environ.get("VVBUILDER_PROJETO_PARALELO_MAX") or "4"), 32))

SCHEMA = """
CREATE TABLE IF NOT EXISTS projetos (
  id serial PRIMARY KEY,
  repo text NOT NULL,
  objetivo text NOT NULL,
  agent text NOT NULL,
  model text,
  teto_usd double precision NOT NULL,
  max_itens int NOT NULL DEFAULT 30,
  status text NOT NULL DEFAULT 'planejando',
  motivo text,
  plano_job int REFERENCES jobs(id),
  itens jsonb NOT NULL DEFAULT '[]',
  note text,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz
);
-- Passadas do Revisor nos jobs do projeto: '1', '2' ou 'auto'; NULL segue o repositório, e sem regra lá, 'auto'.
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS revisor_passadas text;
-- Quantos itens rodam juntos (os prontos: tudo de depende_de já entrou). 1 é um por vez, na ordem.
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS paralelo int NOT NULL DEFAULT 1;
-- O modelo da visão (worker/vvbuilder_worker/visao.py): liga o MCP visao nos jobs do projeto. NULL é sem visão.
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS modelo_visao text;
-- Teto de chamadas de visão por passo. NULL deriva do teto de turnos do passo (visao.teto_do_passo, no worker).
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS visao_max int;
-- O cache dos testes dos gates (worker/vvbuilder_worker/cache_gates.py). NULL segue o repositório (cache_gates no esteira.yaml).
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS cache_gates boolean;
-- O modelo do Revisor nos jobs do projeto (graph.reviewer_for), com o agente do projeto. NULL é o modelo do projeto; o
-- "modelo_revisor" de um item do backlog vale acima dele.
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS modelo_revisor text;
-- Os achados que o Revisor adiou (regua.py: critério provado, só teste ou documentação): entram no prompt do próximo item.
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS pendencias jsonb NOT NULL DEFAULT '[]';
-- O Revisor junto com os gates, no mesmo diff (graph.revisor_junto); null ou false: depois da evidência.
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS revisor_paralelo boolean;
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS aprovacao_automatica text;
-- O deliver junta a principal que mudou código e roda os gates sobre o merge, sem job de conflito (graph.juntar_com_gates).
-- NULL segue VVBUILDER_JUNTAR_COM_GATES (ligado).
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS juntar_com_gates boolean;
-- O conflito adiantado (adiantar_conflitos): o job de resolução abre na hora, sem esperar vaga, e o item que espera a vez no
-- merge ensaia o merge com a principal nova. NULL segue VVBUILDER_ADIANTAR_CONFLITOS (ligado).
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS adiantar_conflitos boolean;
-- O que a última releitura do backlog deixou de fora (itens além do max_itens) ou por que não releu; null: tudo na fila.
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS aviso_backlog text;
-- O trem de merge (trem.py): os PRs aprovados entram em lote, com a suíte pesada uma vez por lote. NULL ou false: desligado.
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS trem boolean;
-- Quantos PRs formam um lote e quanto o mais antigo espera (s) antes de o lote sair menor; NULL: trem.LOTE e trem.ESPERA_S.
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS trem_lote int;
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS trem_espera_s int;
-- As mudanças da esteira nova (esteira_nova.py) ligadas no projeto, por nome. Vazio: a esteira de hoje.
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS esteira_nova jsonb NOT NULL DEFAULT '[]';
-- A mistura de tarefas do projeto no benchmark sintético (sintetico_tipos.MISTURAS), que o núcleo usa como evidência da
-- esteira nova (nucleo_esteira.py). NULL é a do DW3, a única calibrada no real.
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS mistura text;
-- A política de delegação (delegacao.py): o que a esteira e o gerente fazem sem perguntar, por classe de ação.
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS delegacao jsonb NOT NULL DEFAULT '[]';
-- O que a entrega tem à mão (faltantes.py): os recursos que o gerente registrou e os que a esteira decidiu (o protótipo), e
-- os pedidos (Espera você tipado) dos itens que esperam um recurso.
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS recursos jsonb NOT NULL DEFAULT '[]';
ALTER TABLE projetos ADD COLUMN IF NOT EXISTS pedidos jsonb NOT NULL DEFAULT '[]';
"""

# Os itens que a releitura do backlog não mexe: os feitos, os que rodam e os que esperam o trem de merge (trem.py).
FIXOS = ("feito", "rodando", "parado", "no_trem", "aguardando_recurso")
# O job terminou bem quando o PR entrou; estes param o item. "awaiting_approval", "paused" e "budget_exceeded" esperam
# uma pessoa (aprovar, desligar o botão, subir o teto e retomar o job).
FALHOU = ("rejected", "failed", "gates_failed", "release_failed", "release_rejected", "cancelled")
ENTREGUE = ("delivered", "released")
# O job que terminou sem falhar: cancelado por uma pessoa, ou o Planner viu que não há o que fazer agora (o item depende de
# outro que ainda não entrou). O item volta para a fila sem gastar tentativa; no nothing_to_do, espera outro item entrar.
SEM_TENTATIVA = {"cancelled": "cancelado", "nothing_to_do": "nada_a_fazer"}
# O job que falhou por tempo ou pela máquina (o agente morto com -9, o passo sem resposta do worker, a infraestrutura,
# a cota do provedor que acabou)
# não gasta tentativa do item nem para o projeto: a próxima tentativa parte do checkpoint dele. Depois de TEMPO_MAX
# seguidas, só o item para (o Retomar do projeto o devolve).
TEMPO_MAX = 3
# O IdP ou o Control Plane do tenant subindo (502/503/504 no token do tenant ou na API dos workers, depois de um reboot)
# também é da máquina (DW3, 03/11).
POR_TEMPO = re.compile(r"saiu com -9\b|tempo esgotado|sem resposta do worker|parou de responder|infraestrutura|"
                       r"sandbox saiu com|n[ãa]o subiu|no space left|recusou: cota esgotada|"
                       r"HTTP 50[234] em \S*/api/worker/|IdP do tenant n[ãa]o respondeu|Control Plane n[ãa]o respondeu|"
                       r"GitHub respondeu 5\d\d\b|GitHub inacess[íi]vel", re.I)


def falha_por_tempo(job_id: int | None) -> str | None:
    """O erro do job, quando é de tempo, da máquina ou da esteira, e não do código. A esteira: o job que caiu por uma
    exceção do orquestrador fora de um passo (conducao.drive grava result.falha com esteira: true), como no reinício dele.
    Senão, o erro com que o job caiu ou o do último passo que falhou."""
    if not job_id:
        return None
    falha = ((db.one("SELECT result->'falha' AS f FROM jobs WHERE id = %s", job_id) or {}).get("f")) or {}
    if isinstance(falha, dict) and falha.get("esteira"):
        return f"esteira: {str(falha.get('erro') or '')[:300]}"
    t = db.one("SELECT error FROM tasks WHERE job_id = %s AND status = 'failed' ORDER BY id DESC LIMIT 1", job_id)
    for erro in (str(falha.get("erro") or "") if isinstance(falha, dict) else "", str((t or {}).get("error") or "")):
        if erro and POR_TEMPO.search(erro):
            return erro
    return None


def herdar_checkpoint(de: int, para: int) -> bool:
    """A tentativa nova do item parte da pasta da anterior (o checkpoint do worker, base e patch), em vez do zero. A chave
    ganha "herdado:": o worker que não consegue aplicar parte da principal em vez de falhar (steps.herdado)."""
    return bool(db.one("""INSERT INTO job_checkpoints (job_id, base, ref, patch, merge_head, task_key, worker, updated_at)
                          SELECT %s, base, ref, patch, merge_head,
                                 CASE WHEN task_key LIKE 'herdado:%%' THEN task_key ELSE 'herdado:' || coalesce(task_key, '?') END,
                                 NULL, now() FROM job_checkpoints WHERE job_id = %s
                          ON CONFLICT (job_id) DO NOTHING RETURNING job_id""", para, de))

def herdar_de(it: dict | None) -> int | None:
    """O job cujo checkpoint a tentativa nova do item herda: a última, quando parou por tempo, ou a marcada pelo Retomar."""
    if not it:
        return None
    marcada = it.pop("herdar", None)
    anterior = it.get("tentativas") or []
    return anterior[-1]["job_id"] if anterior and anterior[-1].get("status") in ("tempo", "gates_failed") else marcada


_start: Callable[[int], None] | None = None


def init(start: Callable[[int], None]) -> None:
    """start: conducao.start, para os jobs do projeto entrarem no grafo como os outros."""
    global _start
    _start = start
    db.script(SCHEMA)
    from . import replicas

    replicas.leader_loop("projetos", tick, TICK_S)


# O que mora nos submódulos volta para cá: quem chama projetos.X (e os testes que trocam projetos.X) acha X aqui,
# e o código dos submódulos chama projetos.X, então a troca vale para eles também.
from .projetos_prompts import (  # noqa: E402, F401
    EVENTOS_DA_ANTERIOR, a_resolver, prompt_conflito, prompt_item, prompt_plano, prompt_trem, resumo_da_tentativa,
)
from .projetos_backlog import (  # noqa: E402, F401
    ADIANTAR_CONFLITOS, BacklogInvalido, MODELO, PASSOS_DO_MODELO_DO_ITEM, SMOKE_CAMPOS, VEZ_CONFLITOS, VEZ_MAX_S,
    _ciclo, _com_campos_vivos, _deps, _escopo, _modelo_revisor, _modelo_revisor_dos_itens, _smoke, adiantar_conflitos, avisos_implicitos,
    backlog_do_repo, dono_da_vez, espera_entrega, juntar, ler_backlog, modelo_do_item, modelo_revisor, n_conflitos,
    prontos, smoke_do_backlog,
)
from .projetos_conducao import (  # noqa: E402, F401
    ALERTAS_GASTO, LER_ATE, RELER_S, _alertados, _atualizar_vivos, _avisar, _criar_job, _job, _na_hora_de_reler, _parar, _reler,
    _entregue_no_parado, _relido, _salvar, _teto_geral, _tick_execucao, _tick_plano, alertar_gasto, aviso_de_fora, conflitos,
    custo_por_item, entrou, estimativas, gasto, reserva_por_estimativa, teto, tick,
)
from .projetos_fim import (  # noqa: E402, F401
    AUTO_CURA_ESPERA_S, AUTO_CURA_MAX, MERGE_PENDENTE_ESPERA_S, MERGE_PENDENTE_MAX, _curar_parados_por_tempo,
    _devolver_parados_por_cota, _entrega, _fim_do_item, _largar_passos, _por_tempo, _repetir_merge, curavel,
    documentar, worker_saudavel,
)
from .projetos_api import (  # noqa: E402, F401
    AjusteInput, CancelarInput, ProjetoInput, RecursoInput, RetomarInput, _memoria, adotar, cancelar, criar, get_projeto,
    item_do_job, list_projetos, patch_projeto, post_cancelar, post_projeto, post_recurso, post_retomar, refazer_job, retomar, ver,
)

"""Largada escalonada dos passos de agente com o mesmo prefixo (aprendizados do Claude Code, W5).

O cache de prompt do provedor só serve a quem chega depois de o primeiro gravar o prefixo. O Claude Code, num leque de
agentes com o mesmo modelo, ferramentas e pasta, segura todos menos o primeiro por até 5 segundos, para os outros lerem o
que ele gravou (https://code.claude.com/docs/en/workflows#prompt-caching-in-a-fan-out). Aqui, a mesma coisa na fila:
quando a central (ou um projeto) abre várias frentes do mesmo papel de uma vez, o primeiro passo sai e os outros com o
mesmo repositório, passo, CLI e modelo esperam até ele ter LARGADA_S segundos; depois saem todos juntos.

O cache esfria em CACHE_S (5 minutos, o padrão do provedor): só segura o grupo cujo primeiro passo dentro dessa janela
saiu há menos de LARGADA_S. Passo que já tem um igual mais velho na janela (o cache quente) sai na hora; a conversa,
que tem alguém esperando, nunca espera. O worker (adaptadores.CLAUDE_ISOLADO) tira do prompt de sistema o que varia por
máquina (--exclude-dynamic-system-prompt-sections), para o mesmo prefixo valer entre os workers.
"""

from __future__ import annotations

LARGADA_S = 5
CACHE_S = 300
# Os passos de agente que esperam o primeiro (a conversa, não: tem uma pessoa do outro lado).
PASSOS = ("plan", "spec", "code", "fix", "critique", "analyze")


def _agente(t: str) -> str:
    return (f"(CASE WHEN {t}.step = 'critique' THEN COALESCE({t}.payload->'reviewer'->>'agent', {t}.payload->'job'->>'agent')"
            f" ELSE {t}.payload->'job'->>'agent' END)")


def _modelo(t: str) -> str:
    return (f"(CASE WHEN {t}.step = 'critique' THEN {t}.payload->'reviewer'->>'model'"
            f" ELSE {t}.payload->'job'->>'model' END)")


def sql_solta(t: str, j: str) -> str:
    """Condição do claim: o passo t (do job j) não está segurado pela largada de um igual que acabou de sair."""
    if LARGADA_S <= 0:
        return "TRUE"
    passos = ", ".join(f"'{p}'" for p in PASSOS)
    return f"""({t}.step NOT IN ({passos}) OR NOT EXISTS (
        SELECT 1 FROM tasks tl JOIN jobs jl ON jl.id = tl.job_id
         WHERE tl.claimed_at > now() - interval '{int(CACHE_S)} seconds' AND tl.id <> {t}.id AND tl.step = {t}.step
           AND jl.repo = {j}.repo AND {_agente('tl')} IS NOT DISTINCT FROM {_agente(t)}
           AND {_modelo('tl')} IS NOT DISTINCT FROM {_modelo(t)}
         HAVING min(tl.claimed_at) > now() - interval '{int(LARGADA_S)} seconds'))"""

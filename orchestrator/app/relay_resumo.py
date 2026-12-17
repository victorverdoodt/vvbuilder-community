"""O resumo da execução de uma etapa do relay em markdown, preenchido pelo servidor (Relay v2, adendo 4).

O chat do relay responde à pessoa num formato fixo: quem está executando, a etapa e uma tabela das ações. Os dados vêm
daqui (a fila do relay, relay_fila.py), não da memória do modelo: as respostas de acoes, aguardar, entregar e etapa
trazem `resumo_md`, e o pegar e a etapa trazem `modelo_resposta`, o texto que diz ao chat como usá-lo.

O modelo é configurável no esteira.yaml (desenvolver.relay_resumo, até MODELO_MAX caracteres), com estes placeholders:

    {papel} {etapa} (o passo) {job} {repo}
    {linhas}    uma linha da tabela por ação da etapa, em ordem, as LINHAS_MAX últimas ("… N anteriores" antes)
    {arquivos}  os caminhos de escrever e trocar (únicos; a troca que falhou não tocou nada), ou "nenhum"
    {comandos}  os comandos de rodar com ✅/❌ (⏳ sem resultado ainda), os COMANDOS_MAX últimos, ou "nenhum"
    {tempo}     desde o pegar ("12 min")

O placeholder desconhecido fica como está. Só metadados: nada do conteúdo de arquivo, dos argumentos de escrita ou da
saída de comando entra no resumo. Funções puras (sem banco).
"""

from __future__ import annotations

import re
from typing import Any

from . import relay_regras

# As linhas da tabela, os comandos e o tamanho do alvo de um comando no resumo; o tamanho do modelo no esteira.yaml.
LINHAS_MAX = 30
COMANDOS_MAX = 10
ALVO_MAX = 80
MODELO_MAX = 4000

MODELO_PADRAO = """**Operador:** relay · {papel} · **Etapa:** {etapa} · **Job:** #{job} ({repo})

| # | Ação | Alvo | Resultado | Tempo |
| --- | --- | --- | --- | --- |
{linhas}

**Arquivos tocados:** {arquivos}
**Comandos e testes:** {comandos}
**Tempo na etapa:** {tempo}"""

MODELO_RESPOSTA = ("Ao falar com a pessoa durante esta etapa, mostre o bloco resumo_md da última resposta como está (é "
                   "preenchido pelo servidor), e depois, em no máximo 3 linhas, o que você fez e o próximo passo.")

NENHUM = "nenhum"
PLACEHOLDER = re.compile(r"\{(\w+)\}")


class Invalido(ValueError):
    pass


def validar(valor: Any, onde: str = "relay_resumo") -> str:
    """O modelo do esteira.yaml: um texto não vazio de até MODELO_MAX caracteres."""
    if not isinstance(valor, str) or not valor.strip() or len(valor) > MODELO_MAX:
        raise Invalido(f"{onde}: o modelo do resumo da execução em markdown (texto de 1 a {MODELO_MAX} caracteres), com "
                       "{papel} {etapa} {job} {repo} {linhas} {arquivos} {comandos} {tempo}.")
    return valor


def tempo(segundos: Any) -> str:
    """ "3 s", "12 min", "2 h 5 min"; sem valor, "—"."""
    try:
        s = max(int(float(segundos)), 0)
    except (TypeError, ValueError):
        return "—"
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min"
    h, m = divmod(s // 60, 60)
    return f"{h} h {m} min" if m else f"{h} h"


def _celula(texto: Any) -> str:
    """Uma célula da tabela: sem quebra de linha e com o | escapado."""
    t = " ".join(str(texto if texto is not None else "").split())
    return t.replace("\\", "\\\\").replace("|", "\\|") or "—"


def _corta(texto: Any, n: int = ALVO_MAX) -> str:
    t = " ".join(str(texto or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def alvo(tipo: str, args: Any) -> str:
    """Do que a ação trata, só o metadado: o caminho, o padrão, o comando (até ALVO_MAX) ou servidor/ferramenta."""
    a = args if isinstance(args, dict) else {}
    if tipo in ("ler", "escrever", "trocar", "listar"):
        return _corta(a.get("caminho") or ("." if tipo == "listar" else ""), 300)
    if tipo == "buscar":
        return _corta(a.get("padrao"), 300)
    if tipo == "rodar":
        return _corta(a.get("comando"))
    if tipo.startswith("mcp_"):
        servidor, ferramenta = str(a.get("servidor") or ""), str(a.get("ferramenta") or a.get("nome") or "")
        return _corta("/".join(p for p in (servidor, ferramenta) if p) or "*", 200)
    return ""


def resultado(acao: dict) -> str:
    """✅ / ❌ pelo ok; ⏳ sem resultado ainda (na fila ou rodando)."""
    if acao.get("estado") in ("fila", "rodando") or acao.get("ok") is None:
        return "⏳"
    return "✅" if acao.get("ok") else "❌"


def _linhas(acoes: list[dict]) -> str:
    antes = max(len(acoes) - LINHAS_MAX, 0)
    out = [f"| … | {antes} anteriores |  |  |  |"] if antes else []
    for n, a in enumerate(acoes[antes:], start=antes + 1):
        tipo = str(a.get("tipo") or "")
        out.append(f"| {n} | {_celula(tipo)} | {_celula(alvo(tipo, a.get('args')))} | {resultado(a)} | {tempo(a.get('segundos'))} |")
    return "\n".join(out) or "| — | nenhuma ação ainda |  |  |  |"


def _codigo(texto: str) -> str:
    return f"`{texto.replace('`', chr(39))}`"


def _arquivos(acoes: list[dict]) -> str:
    vistos: dict[str, None] = {}
    for a in acoes:
        args = a.get("args") if isinstance(a.get("args"), dict) else {}
        if a.get("tipo") in ("escrever", "trocar") and a.get("ok") is not False and (c := _corta(args.get("caminho"), 300)):
            vistos[c] = None
    return ", ".join(_codigo(c) for c in vistos) or NENHUM


def _comandos(acoes: list[dict]) -> str:
    rodar = [a for a in acoes if a.get("tipo") == "rodar"][-COMANDOS_MAX:]
    return ", ".join(f"{_codigo(alvo('rodar', a.get('args')))} {resultado(a)}" for a in rodar) or NENHUM


def resumo_md(tarefa: dict, acoes: list[dict], modelo: str | None = None) -> str:
    """O resumo da etapa no modelo (o do esteira.yaml, senão MODELO_PADRAO).

    tarefa: {passo, etapa?, papel?, job_id, repo, na_etapa_s (segundos desde o pegar)}.
    acoes: as da etapa, em ordem: {tipo, args, estado, ok, segundos}."""
    papel = tarefa.get("papel") or relay_regras.papel(tarefa.get("etapa"))
    valores = {"papel": papel, "etapa": tarefa.get("passo") or tarefa.get("etapa") or "—",
               "job": tarefa.get("job_id") if tarefa.get("job_id") is not None else "—", "repo": tarefa.get("repo") or "—",
               "linhas": _linhas(acoes), "arquivos": _arquivos(acoes), "comandos": _comandos(acoes),
               "tempo": tempo(tarefa.get("na_etapa_s"))}
    texto = modelo if isinstance(modelo, str) and modelo.strip() else MODELO_PADRAO
    return PLACEHOLDER.sub(lambda m: str(valores[m.group(1)]) if m.group(1) in valores else m.group(0), texto)

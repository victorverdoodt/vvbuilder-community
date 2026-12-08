"""Os prompts dos jobs do projeto: o do plano, o de cada item (com o resumo da tentativa anterior), o do conflito e o do trem."""

from __future__ import annotations

from . import db, faltantes, projetos


# ------------------------------------------------------------------ prompts

def prompt_plano(p: dict) -> str:
    return (f"Planejamento do projeto #{p['id']}. Objetivo:\n\n{p['objetivo']}\n\n"
            "Este job não implementa o objetivo: prepara o repositório para a esteira chegar lá, um item por job. "
            "Entregue, neste PR:\n"
            "1. A documentação no VVPost (pasta vvpost/, pelo MCP do VVPost): a visão (o objetivo, o que conta como pronto, "
            "o que fica de fora), a arquitetura (C4 de contexto e de contêineres) e uma decisão (ADR) para cada escolha que "
            "muda o rumo, com as hipóteses que ainda precisam ser provadas e como o projeto prova cada uma.\n"
            "2. O vvbuilder.json com os gates que todo item vai passar (test, app com health, setup) e um esqueleto mínimo "
            "que já passa neles. Só este job pode criar os gates; depois dele, nenhum job os muda.\n"
            f"3. O backlog em {projetos.BACKLOG}: {{\"itens\": [{{\"id\": \"1\", \"titulo\": \"...\", \"descricao\": \"...\", "
            f"\"criterio\": \"...\", \"depende_de\": [], \"marco\": false, \"turnos\": 40}}]}}, na ordem de execução, no máximo {p['max_itens']} itens. Cada item "
            "cabe num job (um PR revisável), diz o que muda e tem um critério de pronto que os gates verificam. depende_de "
            "lista os ids que precisam ter entrado antes dele; escreva sempre o campo, mesmo [] quando não depende de nenhum (sem "
            "ele, o item depende do anterior, e inserir um item no meio muda isso). {\"qualquer_de\": [\"5\", \"6\"]} dentro do "
            "depende_de basta um dos dois ter entrado (dois caminhos para a mesma hipótese). Itens independentes podem rodar juntos: só deixe sem dependência o que mexe em arquivos diferentes "
            "e não precisa do que o outro descobre. Os primeiros provam as hipóteses mais arriscadas, e o que depende de "
            "uma hipótese depende do item que a prova; o último prova o objetivo inteiro ou mostra, com a evidência, que "
            "ele não é viável. marco: true no item que fecha um marco (prova uma hipótese ou uma etapa inteira): nele os "
            "gates rodam todos os testes, sem o cache. turnos: quantos turnos de agente (cada leitura, edição ou comando) o "
            "Coder precisa para o item, de 5 a 400; a esteira escolhe o teto de turnos por ela. recursos (opcional): "
            "{\"memoria\": \"8g\"} no item que precisa de mais memória que o normal (um emulador, captura e visão juntos); "
            "o job vai para a máquina que comporta (e o item fica na arquitetura em que começou). arquitetura (opcional): "
            "\"fixa\" no item leve cujo resultado depende da máquina (um binário, o sha dele na evidência), \"qualquer\" no "
            "item pesado que não depende. Para o cache servir, divida os testes em grupos no vvbuilder.json "
            "(test.grupos: nome, command e depende, os caminhos que o grupo exercita), um por marco. recursos_necessarios "
            "(opcional): o que o item precisa ter à mão antes de começar, de " + ", ".join(faltantes.RECURSOS) + " (texto, ou "
            "{\"tipo\": \"produto\", \"para\": \"gravar as telas do app\"}); a esteira confere o que o projeto tem, pede ao gerente "
            "o que falta antes de abrir o item e, sem produto para gravar, prototipa ou pergunta, conforme a receita. produz "
            "(opcional): os caminhos de apoio que o item deixa no git além do pedido (protótipo, pesquisa, roteiro, documentação: "
            "[\"prototipo/*\", \"roteiro.md\"]); o worker exige que existam no PR e o painel os lista como entregáveis.\n\n"
            "Antes de decidir, entenda a entrada com as ferramentas de investigação; o que você descobrir vai para a "
            "documentação, nunca os arquivos da entrada.")


def prompt_item(p: dict, item: dict, anterior: dict | None) -> str:
    feitos = sum(1 for i in p["itens"] if i["status"] == "feito")
    texto = (f"Projeto #{p['id']}, item {item['id']} ({feitos + 1} de {len(p['itens'])}): {item['titulo']}\n\n"
             f"Objetivo do projeto: {p['objetivo']}\n\n{item['descricao']}\n\nCritério de pronto: {item['criterio']}\n\n"
             "A visão, a arquitetura e as decisões estão na documentação do VVPost; o backlog inteiro, em "
             f"{projetos.BACKLOG}. Se este item mostrar que o plano está errado, registre a descoberta na documentação (a decisão "
             "nova ou a hipótese que caiu) e ajuste no backlog os itens que ainda não começaram; os feitos ficam.")
    from . import regua
    texto += regua.pendencias(p)
    texto += faltantes.nota(p, item)
    if anterior and anterior["status"] in ("conflito", "resolucao_falhou"):
        texto += (f"\n\nA tentativa anterior deste item (job #{anterior['job_id']}) passou, mas o PR conflitou com outro item que "
                  "entrou antes: refaça sobre a branch principal de agora, juntando o que o outro item mudou.")
    elif anterior and anterior["status"] == "gates_failed":
        texto += (f"\n\nA tentativa anterior deste item (job #{anterior['job_id']}) escreveu o código e parou só nos gates. O código "
                  "dela está no repositório, sobre a branch principal de agora (veja `git status` e `git diff`): rode os gates "
                  "primeiro, porque a principal pode já ter corrigido o que falhava, e corrija só o que ainda falha, sem refazer "
                  "o item.")
        if resumo := projetos.resumo_da_tentativa(anterior["job_id"]):
            texto += f"\n\n{resumo}"
    elif anterior and anterior["status"] in ("tempo", "tempo_retomado"):
        texto += (f"\n\nA tentativa anterior deste item (job #{anterior['job_id']}) parou por tempo ou pela máquina, não pelo "
                  "código. O que ela já tinha mudado está no repositório (veja `git status` e `git diff`): continue de onde ela "
                  "parou, sem refazer o que já está feito, e prefira comandos com tempo limite (`timeout 300 ...`).")
        if resumo := projetos.resumo_da_tentativa(anterior["job_id"]):
            texto += f"\n\n{resumo}"
    elif anterior:
        texto += f"\n\nA tentativa anterior deste item (job #{anterior['job_id']}) parou com {anterior['status']}: comece pelo que a fez parar."
        if resumo := projetos.resumo_da_tentativa(anterior["job_id"]):
            texto += f"\n\n{resumo}"
    return texto


EVENTOS_DA_ANTERIOR = 8


def resumo_da_tentativa(job_id: int | None) -> str:
    """O que a tentativa anterior deixou: o fim do resumo do Coder ou do Fixer e os últimos eventos do job (o erro, o
    tempo esgotado, as continuações). O que ela aprendeu em detalhe fica no caderno do item, que o worker põe no prompt."""
    if not job_id:
        return ""
    try:
        job = db.one("SELECT result FROM jobs WHERE id = %s", job_id) or {}
        eventos = db.q("SELECT step, kind, text FROM job_events WHERE job_id = %s AND kind IN ('error', 'warn', 'info') "
                       "ORDER BY id DESC LIMIT %s", job_id, projetos.EVENTOS_DA_ANTERIOR)
    except Exception as e:  # o resumo ajuda, mas não segura o item
        db.log("projetos", f"resumo do job #{job_id} não lido: {e}", "warn")
        return ""
    r = job.get("result") or {}
    resumo = str((r.get("code") or {}).get("summary") or "").strip()
    partes = []
    if resumo:
        partes.append("O fim do que o agente disse na tentativa anterior:\n" + resumo[-1500:])
    if eventos:
        linhas = [f"- {e.get('step') or '-'} ({e['kind']}): {str(e['text'])[:300]}" for e in reversed(eventos)]
        partes.append("Os últimos eventos da tentativa anterior:\n" + "\n".join(linhas))
    return "\n\n".join(partes)


def prompt_conflito(p: dict, item: dict, anterior: dict, principal: str) -> str:
    return (f"Projeto #{p['id']}, item {item['id']}: {item['titulo']}\n\n"
            f"O PR #{anterior.get('pr')} deste item (job #{anterior['job_id']}) passou nos gates e no Revisor, mas não entrou: outro "
            f"item entrou antes na {principal} e mexeu nos mesmos arquivos. A pasta do job é a branch do PR "
            f"({anterior.get('branch')}) com `git merge --no-commit origin/{principal}` em andamento.\n\n"
            "Resolva só o conflito: em cada arquivo com os marcadores `<<<<<<<` e `>>>>>>>`, fique com a intenção dos dois "
            f"lados (o que este item fez e o que entrou na {principal}). Não refaça nem amplie o item, e não mexa no que não "
            "conflitou. Sem marcadores, não há o que resolver. Não faça commit nem `git merge --abort`: a entrega faz o commit "
            "de merge, no mesmo PR. Depois, os gates rodam de novo e o Revisor lê o que o conflito mexeu.\n\n"
            f"Critério de pronto do item, que continua valendo: {item['criterio']}")


def prompt_trem(p: dict, item: dict, anterior: dict, principal: str) -> str:
    return (f"Projeto #{p['id']}, item {item['id']}: {item['titulo']}\n\n"
            f"O PR #{anterior.get('pr')} deste item (job #{anterior['job_id']}) passou nos gates do item e no Revisor, mas "
            f"quebrou o lote do trem de merge (job #{anterior.get('trem')}): com a {principal} e os PRs que entraram antes "
            f"dele, falhou {', '.join(anterior.get('falhou') or []) or 'nos gates'}. A pasta do job é a branch do PR "
            f"({anterior.get('branch')}) com `git merge --no-commit origin/{principal}` em andamento; agora os gates rodam "
            "também os grupos de lote.\n\n"
            "Conserte só o que quebrou, sem refazer nem ampliar o item. Não faça commit nem `git merge --abort`: a entrega faz "
            "o commit no mesmo PR, que volta para o próximo lote.\n\n"
            f"A saída dos gates que falharam no lote (o fim):\n```\n{str(anterior.get('saida') or '')[-1500:]}\n```\n\n"
            f"Critério de pronto do item, que continua valendo: {item['criterio']}")


def a_resolver(item: dict) -> dict | None:
    """A tentativa cujo PR conflitou e pode ser resolvido no lugar (branch e PR conhecidos), ou None para replanejar:
    desligado, sem PR, ou depois de RESOLUCOES resoluções que não deram certo desde o último job que replanejou."""
    # A tentativa que parou pela máquina (status "tempo": o worker fora, o erro no código do próprio worker) não diz nada
    # sobre o conflito: a resolução segue no mesmo PR. Sem isso o item era refeito do zero e abria um PR novo, com o
    # antigo esquecido em conflito (DW3, item 68, 07/11: o job 469 abriu o #99 no lugar de atualizar o #95).
    tentativas = [t for t in item.get("tentativas") or [] if t.get("status") != "tempo"]
    if not projetos.RESOLVER_CONFLITO or not tentativas:
        return None
    ultima = tentativas[-1]
    # "trem": o PR que quebrou o lote do trem de merge (trem.py) é consertado no lugar, como o conflito.
    if ultima.get("status") == "resolucao_falhou":
        alvo = next((t for t in reversed(tentativas) if t.get("status") in ("conflito", "trem")), None)
    else:
        alvo = ultima if ultima.get("status") in ("conflito", "trem") else None
    if not alvo or not alvo.get("branch") or not alvo.get("pr"):
        return None
    # As resoluções seguidas desde o último job que fez o item do zero.
    falhas = 0
    for t in reversed(tentativas):
        if not t.get("resolucao"):
            break
        falhas += t.get("status") == "resolucao_falhou"
    return None if falhas >= projetos.RESOLUCOES else alvo

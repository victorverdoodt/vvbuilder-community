"""Recursos de um item do projeto: a memória que o job dele pede e para quais máquinas ele vai.

O item do backlog declara "recursos": {"memoria": "8g"} (ou "pesado": true, que vale PESADO,
8g por padrão). A memória vai no ticket do job (memoria_mb). Cada worker anuncia no heartbeat o maior sandbox que dá a
um passo (comporta_mb, worker/vvbuilder_worker/carga.py). O despacho manda o job só para quem comporta; se nenhuma
máquina viva comporta, qualquer uma pega e o sandbox fica com o que ela comporta (o job não fica parado sem aviso).
O worker que pega dá ao sandbox do job a memória pedida.

A arquitetura: o que um item grava (um binário do emulador, o sha dele na evidência) depende da máquina em que rodou. O
primeiro job do item pesado (ou com "arquitetura": "fixa") marca no ticket a arquitetura do worker que o pegou (arch do
heartbeat); o item leve, ou com "arquitetura": "qualquer", vai para qualquer worker. Os jobs seguintes do mesmo
item (outra tentativa, a resolução de conflito, o passo seguinte quando a máquina some) só vão para worker dessa
arquitetura. Se nenhum dela que comporta o item deu sinal nas últimas ESPERA_H horas (24), qualquer
um pega e o job registra o aviso; quando uma dela volta, o job volta para ela. Os testes leem a arquitetura em VVBUILDER_ARCH.
"""

from __future__ import annotations

import os
import re

from . import db, leases

PESADO = "8g"
# Os passos que rodam o código do item (o emulador, os testes): só eles pedem a memória do item e só eles vão para a
# máquina que comporta. Plan, analyze e critique leem e escrevem texto: ficam com a memória comum do passo e não esperam a
# reserva de outro item pesado. Igual ao VVBUILDER_PASSOS_DA_MEMORIA do worker (sandbox.py).
PASSOS_DA_MEMORIA = tuple(x.strip() for x in (os.environ.get("VVBUILDER_PASSOS_DA_MEMORIA") or "code,fix,gates,evidence,oracle").split(",") if x.strip())


_PASSOS_SQL = "ARRAY[" + ", ".join(repr(x) for x in PASSOS_DA_MEMORIA) + "]::text[]"


def pede_memoria(step: str | None) -> bool:
    return step in PASSOS_DA_MEMORIA


def sql_migra(job: str, worker_param: str = "%s", step: str = "t.step") -> str:
    """O passo pesado de um job que está numa máquina que não o comporta (pegou um passo leve antes, ou caiu na volta)
    muda para esta, se esta comporta: a pasta volta do checkpoint, como quando a máquina some."""
    pede = f"({job}.ticket->>'memoria_mb')::int"
    return (f"({step} = ANY({_PASSOS_SQL}) AND {pede} IS NOT NULL"
            f" AND COALESCE((SELECT (wm.info->>'comporta_mb')::int FROM workers wm WHERE wm.name = {job}.worker), 0) < {pede}"
            f" AND COALESCE((SELECT (wn.info->>'comporta_mb')::int FROM workers wn WHERE wn.name = {worker_param}), 0) >= {pede})")
MAX_MB = 256 * 1024
# Quanto tempo o item espera a máquina da arquitetura dele (horas desde o último sinal de uma que o comporta) antes de
# cair em outra com aviso. 0 volta ao antigo: só espera enquanto ela está viva.
ESPERA_H = 24.0


def mb_de(valor: object) -> int | None:
    """"8g", "512m", "1.5g" ou um número de MB; None se não for memória válida."""
    if isinstance(valor, bool):
        return None
    if isinstance(valor, (int, float)):
        mb = int(valor)
    else:
        m = re.fullmatch(r"\s*([\d.]+)\s*([mg]?)b?\s*", str(valor).lower())
        if not m:
            return None
        try:
            mb = int(float(m.group(1)) * (1024 if m.group(2) == "g" else 1))
        except ValueError:
            return None
    return mb if 0 < mb <= MAX_MB else None


def do_item(item: dict) -> int | None:
    """A memória (MB) que o item pede, ou None. Levanta ValueError quando o campo existe e não é memória."""
    recursos = item.get("recursos")
    if recursos is not None:
        if not isinstance(recursos, dict):
            raise ValueError("recursos precisa ser um objeto, como {\"memoria\": \"8g\"}")
        if "memoria" in recursos:
            mb = mb_de(recursos["memoria"])
            if mb is None:
                raise ValueError(f"recursos.memoria inválida: {recursos['memoria']!r} (use \"8g\" ou \"512m\")")
            return mb
    if item.get("pesado") is True:
        return mb_de(PESADO)
    return None


def sql_comporta(job: str, worker_param: str = "%s", step: str | None = None) -> str:
    """Condição do claim: o job não pede memória (ou o passo não é dos que a usam), ou o worker comporta, ou nenhuma
    máquina viva comporta."""
    pede = f"({job}.ticket->>'memoria_mb')::int"
    # O passo leve de um job já com máquina vai para ela (leases); o primeiro passo do job escolhe a máquina dos
    # seguintes, então ele também precisa caber (um plan no operador prenderia o code do item pesado lá).
    leve = f" OR (NOT ({step} = ANY({_PASSOS_SQL})) AND {job}.worker IS NOT NULL)" if step else ""
    return (f"(({job}.ticket->>'memoria_mb') IS NULL{leve}"
            f" OR COALESCE((SELECT (wc.info->>'comporta_mb')::int FROM workers wc WHERE wc.name = {worker_param}), 0) >= {pede}"
            f" OR NOT EXISTS (SELECT 1 FROM workers wv WHERE {leases.alive_sql('wv.name')} AND COALESCE((wv.info->>'comporta_mb')::int, 0) >= {pede}))")


def sql_fixa(job: str) -> str:
    """SQL: o item fica na arquitetura em que começou. Só o item pesado (memória declarada: o emulador, a recomp) ou o que
    declara "arquitetura": "fixa"; "qualquer" solta mesmo o pesado. O item leve (só servidor) vai para qualquer worker
    com vaga: no DW3, três itens leves fixados no operador arm64 esperavam a vaga dele com o PC x86 ocioso."""
    return (f"(COALESCE({job}.ticket->>'arquitetura_item', '') <> 'qualquer'"
            f" AND ({job}.ticket ? 'memoria_mb' OR {job}.ticket->>'arquitetura_item' = 'fixa'))")


def _arch_do_item(job: str) -> str:
    """SQL: a arquitetura marcada no job ou, num item de projeto, no job mais recente do mesmo item que a marcou; NULL
    quando o item não fica preso a uma arquitetura (sql_fixa)."""
    return (f"CASE WHEN {sql_fixa(job)} THEN COALESCE({job}.ticket->>'arquitetura', (SELECT ja.ticket->>'arquitetura' FROM jobs ja WHERE ja.ticket->>'kind' = 'projeto'"
            f" AND {job}.ticket->>'item' IS NOT NULL AND ja.ticket->>'projeto' = {job}.ticket->>'projeto' AND ja.ticket->>'item' = {job}.ticket->>'item'"
            f" AND ja.ticket ? 'arquitetura' ORDER BY ja.id DESC LIMIT 1)) END")


def sql_arquitetura(job: str, worker_param: str = "%s") -> str:
    """Condição do claim: o item não tem arquitetura, ou o worker é dela, ou nenhum worker dela que comporta o item (a
    memória que ele pede; sem memória, qualquer um dela serve) deu sinal nas últimas ESPERA_H horas. Desligado, o item
    espera a máquina dele: um item x86 que migrava para o operador arm64 com o PC fora gastava os turnos refazendo o que
    estava no cache da outra arquitetura (o fix-1 do 313 parou no teto de turnos)."""
    arch = _arch_do_item(job)
    pede = f"COALESCE(({job}.ticket->>'memoria_mb')::int, 0)"
    serve = (f"wv2.info->>'arch' = {arch} AND COALESCE((wv2.info->>'comporta_mb')::int, 0) >= {pede}"
             f" AND {_recente('wv2.last_seen')}")
    return (f"({arch} IS NULL"
            f" OR {arch} = (SELECT wa.info->>'arch' FROM workers wa WHERE wa.name = {worker_param})"
            f" OR NOT EXISTS (SELECT 1 FROM workers wv2 WHERE {serve}))")


def _recente(coluna: str) -> str:
    if ESPERA_H <= 0:  # o modo antigo: só um worker vivo da arquitetura segura o item
        return f"{coluna} > now() - make_interval(secs => {leases.LEASE_S})"
    return f"{coluna} > now() - make_interval(secs => {int(ESPERA_H * 3600)})"


def sql_worker_do_repo(repo: str, worker_param: str = "%s") -> str:
    """Condição do claim: o repositório sem a regra "workers" (esteira.yaml, desenvolver.workers) vai para qualquer
    worker; com ela, só para os workers da lista. Sem saída de emergência: o DW3 tem a ROM, a BIOS e os saves só no PC do
    Victor (25/11), e um passo dele em outra máquina não pode rodar; com o PC fora, o passo espera."""
    regra = f"{repo}.esteira->'regras'->'workers'"
    return f"(jsonb_typeof({regra}) IS DISTINCT FROM 'array' OR {regra} ? {worker_param})"


# Os passos que só rodam em x86_64: o aapt2 que o plugin do Android baixa para o AAB não existe para arm64
# (worker passo_play.plataforma_do_build). Sem isto o envio à Play caía no operador arm64 e falhava (job 662).
PASSOS_X86 = ("app_play",)
ARCHS_X86 = ("x86_64", "amd64")


def sql_passo_da_arquitetura(task: str, worker_param: str = "%s") -> str:
    """Condição do claim: o passo que só roda em x86_64 (PASSOS_X86) vai só para um worker x86_64; os outros passos,
    para qualquer um. Um worker que não informa a arquitetura não pega esses passos."""
    passos = ", ".join(f"'{p}'" for p in PASSOS_X86)
    archs = ", ".join(f"'{a}'" for a in ARCHS_X86)
    return (f"({task}.step NOT IN ({passos})"
            f" OR (SELECT wx.info->>'arch' FROM workers wx WHERE wx.name = {worker_param}) IN ({archs}))")


def sql_volta_arquitetura(job: str, worker_param: str = "%s") -> str:
    """O job que caiu numa máquina de outra arquitetura (a volta de quando nenhuma da dele servia) volta para uma da
    arquitetura do item assim que ela pega: a pasta vem do checkpoint, como numa migração."""
    arch = _arch_do_item(job)
    return (f"({arch} IS NOT NULL AND {arch} = (SELECT wa.info->>'arch' FROM workers wa WHERE wa.name = {worker_param})"
            f" AND {arch} IS DISTINCT FROM (SELECT wj.info->>'arch' FROM workers wj WHERE wj.name = {job}.worker))")


def marcar_arquitetura(job_id: int, worker: str, key: str, step: str | None = None) -> None:
    """Depois do claim: o job de item de projeto guarda a arquitetura do item (a do worker, se o item ainda não tem) e
    avisa quando caiu em outra (nenhum worker vivo da arquitetura do item). Só um passo que roda o código do item fixa a
    arquitetura (um plan não grava binário), e só num worker que comporta a memória do item: um item pesado fixado numa
    máquina que não o comporta não teria para onde ir."""
    row = db.one(f"""SELECT j.ticket->>'kind' AS kind, j.ticket->>'item' AS item, {_arch_do_item('j')} AS item_arch,
                            (j.ticket->>'memoria_mb')::int AS pede,
                            (SELECT info->>'arch' FROM workers WHERE name = %s) AS arch,
                            (SELECT (info->>'comporta_mb')::int FROM workers WHERE name = %s) AS comporta,
                            {sql_fixa('j')} AS fixa
                     FROM jobs j WHERE j.id = %s""", worker, worker, job_id)
    if not row or row["kind"] != "projeto" or not row["item"] or not row["arch"] or not row["fixa"]:
        return
    if row["item_arch"] is None:
        if (step is not None and not pede_memoria(step)) or (row["pede"] and (row["comporta"] or 0) < row["pede"]):
            return
        db.q("UPDATE jobs SET ticket = jsonb_set(ticket, '{arquitetura}', to_jsonb(%s::text)) WHERE id = %s", row["arch"], job_id)
        db.event(job_id, "info", f"{key}: o item fica em {row['arch']} (a arquitetura de {worker}); os próximos jobs dele vão para ela", key)
    elif row["item_arch"] != row["arch"] and not db.one(
            "SELECT 1 FROM job_events WHERE job_id = %s AND position('nenhum worker dessa arquitetura' IN text) > 0", job_id):
        db.event(job_id, "info", f"{key}: o item é de {row['item_arch']}, mas nenhum worker dessa arquitetura que o comporta deu sinal em {ESPERA_H:g} h; {worker} ({row['arch']}) "
                                 "pegou: o que depende da máquina (um binário, o sha dele) pode diferir", key)


# O item leve de projeto (sem memória declarada: servidor, Python, docs) prefere estas máquinas (nomes dos workers,
# separados por vírgula), para não disputar a memória da que roda o emulador e a recomp. Preferência, não trava: outra
# máquina pega o primeiro passo dele depois de LEVES_ESPERA_S na fila, ou quando nenhuma preferida está viva e fora de
# drenagem. Vazio, como antes: qualquer worker com vaga.
LEVES_PREFEREM = [n for n in re.split(r"[,\s]+", os.environ.get("VVBUILDER_LEVES_PREFEREM") or "") if re.fullmatch(r"[\w.@-]{1,100}", n)]
LEVES_ESPERA_S = 60


def sql_preferencia(job: str, task: str, worker_param: str = "%s", preferem: list[str] | None = None) -> str:
    """Condição do claim: o item não é leve de projeto, ou o job já tem máquina, ou este worker é preferido, ou o passo
    esperou LEVES_ESPERA_S, ou nenhuma preferida está viva e fora de drenagem."""
    from . import drenagem
    nomes = LEVES_PREFEREM if preferem is None else preferem
    if not nomes:
        return "TRUE"
    lista = "ARRAY[" + ", ".join("'" + n.replace("'", "") + "'" for n in nomes) + "]::text[]"
    return (f"(COALESCE({job}.ticket->>'kind', '') <> 'projeto' OR {job}.ticket ? 'memoria_mb' OR {job}.worker IS NOT NULL"
            f" OR {worker_param} = ANY({lista})"
            f" OR {task}.created_at < now() - make_interval(secs => {LEVES_ESPERA_S})"
            f" OR NOT EXISTS (SELECT 1 FROM workers wp WHERE wp.name = ANY({lista}) AND {leases.alive_sql('wp.name')}"
            f" AND NOT {drenagem.sql_drenando('wp.name')}))")


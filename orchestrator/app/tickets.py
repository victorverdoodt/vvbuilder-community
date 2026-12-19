"""Fontes de tickets: de onde vêm os jobs.

GitHub Issues: a cada POLL_S segundos o VVBuilder lê as issues abertas com a etiqueta
configurada (padrão "vvbuilder") nos repositórios conectados. Cada issue nova vira um job com as
regras da aba "Agentes e regras", e o VVBuilder comenta na issue com o número do job. A consulta
periódica dispensa endereço público para webhook, o que vale para a instalação no cliente.

Com o webhook do app ligado (hooks.py), a issue chega na hora pelo mesmo take_issue, e a consulta das fontes daquela
conexão cai para a cada FALLBACK_S, só para pegar uma entrega perdida.

Jira, Linear e GitLab (trackers.py) entram pelo mesmo create_job_from_ticket, com a chave do ticket no título.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Callable

from . import db, esteira, github, replicas, saidas, trackers

POLL_S = 30
OPS_LABEL = os.environ.get("VVBUILDER_OPS_LABEL", "vvbuilder-operacao").strip()
# Conexão com webhook recebendo eventos: a consulta vira rede de segurança, neste intervalo.
FALLBACK_S = 300


# Situações em que o job já terminou (o Cancelar não vale mais).
FINISHED = ("delivered", "rejected", "failed", "released", "release_rejected", "release_failed", "gates_failed", "analyzed", "dismissed", "cancelled", "nothing_to_do", "observed")


def cancel_job(job_id: int, by: str, motivo: str = "") -> list[str]:
    """Encerra o job: os passos na fila saem dela e o worker que roda um passo dele para o processo do agente (ele vê o
    cancelamento ao mandar o log). Devolve as chaves dos passos parados."""
    db.set_job(job_id, status="cancelled", current_step=None)
    stopped = db.q("UPDATE tasks SET status = 'cancelled', error = %s, finished_at = now() WHERE job_id = %s AND status IN ('queued', 'running', 'aguardando_pessoa') "
                   "RETURNING key, worker", f"cancelado por {by}", job_id)
    running_on = [t["worker"] for t in stopped if t["worker"]]
    db.event(job_id, "info", f"Cancelado por {by}{f' ({motivo})' if motivo else ''}." +
             (f" O worker {', '.join(running_on)} para o passo que estava rodando." if running_on else ""))
    db.log("orchestrator", f"job #{job_id} cancelado por {by}")
    return [t["key"] for t in stopped]


def issue_closed(connection_id: int, full_name: str, issue: dict, by: str) -> list[int]:
    """A issue do GitHub de um job fechou. Job que ainda não entregou é cancelado (a mudança não é mais pedida, ou uma
    pessoa resolveu). Job entregue com o PR ainda aberto, sem deploy em andamento, tem o PR fechado com uma frase: o
    "Closes #N" do próprio PR fecha a issue só no merge, e aí o PR já não está aberto. Devolve os jobs que mexeu."""
    number = issue.get("number")
    rows = db.q("""SELECT j.id, j.status, j.result FROM jobs j JOIN repos r ON r.name = j.repo
                   WHERE r.connection_id = %s AND lower(r.full_name) = lower(%s)
                     AND j.ticket->>'kind' = 'github_issues' AND j.ticket->>'external_id' = %s""",
                connection_id, full_name, f"#{number}")
    touched = []
    for job in rows:
        if job["status"] not in FINISHED:
            cancel_job(job["id"], by, f"a issue #{number} foi fechada")
            touched.append(job["id"])
            continue
        pr = ((job["result"] or {}).get("delivery") or {}).get("pr_number")
        if job["status"] != "delivered" or not pr or (job["result"] or {}).get("release"):
            continue
        try:
            if github.pull_request(connection_id, full_name, int(pr)).get("state") != "open":
                continue
            github.comment(connection_id, full_name, int(pr), f"Fechando este PR: a issue #{number} foi fechada por @{by}.")
            github.close_pull_request(connection_id, full_name, int(pr))
            db.event(job["id"], "info", f"PR #{pr} fechado: a issue #{number} foi fechada por {by}.")
            touched.append(job["id"])
        except github.GitHubError as e:
            db.log("tickets", f"não fechou o PR #{pr} do job #{job['id']}: {e}", "warn")
    return touched


def create_job_from_ticket(source: dict, repo: dict, external_id: str, url: str | None, title: str, body: str, start: Callable[[int], None],
                           labels: list[str] | None = None) -> int | None:
    ticket = db.one("INSERT INTO tickets (source_id, external_id, url, title) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id",
                    source["id"], external_id, url, title)
    if ticket is None:
        return None
    s = esteira.regras(repo["name"])
    agent = source["config"].get("agent") or esteira.agente_padrao(repo["name"], s)
    issue = f"{body or '(sem descrição)'}\n\nTicket: {url or external_id}"
    job = db.one("INSERT INTO jobs (title, issue, repo, agent, max_fixes, require_approval, ticket) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
                 title[:200], issue[:20000], repo["name"], agent, int(s["max_fixes"]), bool(s["require_approval"]),
                 # As etiquetas entram no ticket: vvbuilder:simples ou vvbuilder:complexa escolhem o nível do roteador.
                 db.j({"kind": source["kind"], "source_id": source["id"], "external_id": external_id, "url": url,
                       **({"labels": labels} if labels else {})}))
    assert job is not None
    db.q("UPDATE tickets SET job_id = %s WHERE id = %s", job["id"], ticket["id"])
    db.event(job["id"], "info", f"Job criado pelo ticket {url or external_id} ({repo['name']}, agente {agent})")
    db.log("tickets", f"{source['kind']} {external_id} em {repo['name']} virou o job #{job['id']}")
    start(job["id"])
    return job["id"]


def take_issue(row: dict, issue: dict, start: Callable[[int], None]) -> int | None:
    """Uma issue aberta de uma fonte github_issues (row: a fonte com o repositório). Vira job e comenta, se ainda não
    virou; issue de operação (OPS_LABEL) é para uma pessoa e fica de fora. Usado pela consulta e pelo webhook."""
    if OPS_LABEL and any((l.get("name") if isinstance(l, dict) else l) == OPS_LABEL for l in issue.get("labels") or []):
        return None
    source = {"id": row["id"], "kind": row["kind"], "config": row["config"]}
    job_id = create_job_from_ticket(source, {"name": row["name"]}, f"#{issue['number']}", issue.get("html_url"), issue["title"], issue.get("body") or "", start,
                                   labels=[str(l.get("name") if isinstance(l, dict) else l) for l in issue.get("labels") or []])
    # A confirmação sai depois do Planner, dizendo o que vai mudar (graph.plan), em vez de um "peguei" genérico agora.
    return job_id


def poll_once(start: Callable[[int], None], force: bool = False, connection_id: int | None = None) -> None:
    # Fonte de uma conexão que recebe webhooks: só a cada FALLBACK_S (ou com force, o "Consultar agora" e o webhook).
    # A conexão da fonte é a dela (Jira, Linear, GitLab) ou, nas issues do GitHub, a do repositório.
    sources = db.q("""SELECT s.id, s.kind, s.config, s.connection_id AS source_connection_id, r.id AS repo_id, r.name, r.full_name, r.connection_id
                      FROM ticket_sources s JOIN repos r ON r.id = s.repo_id LEFT JOIN connections c ON c.id = COALESCE(s.connection_id, r.connection_id)
                      WHERE s.enabled AND (%s::int IS NULL OR c.id = %s::int)
                        AND (%s OR c.config->>'webhook_at' IS NULL OR s.last_poll_at IS NULL
                             OR s.last_poll_at < now() - make_interval(secs => %s))""", connection_id, connection_id, force, FALLBACK_S)
    for row in sources:
        try:
            if row["kind"] in trackers.SOURCE_KINDS:
                if not row["source_connection_id"]:
                    continue
                trackers.poll_source(row, create_job_from_ticket, start)
            elif row["kind"] != "github_issues" or not row["connection_id"]:
                continue
            else:
                label = row["config"].get("label") or None
                for issue in github.open_issues(row["connection_id"], row["full_name"], label):
                    take_issue(row, issue, start)
            db.q("UPDATE ticket_sources SET last_poll_at = now(), last_error = NULL WHERE id = %s", row["id"])
        except Exception as e:
            db.q("UPDATE ticket_sources SET last_poll_at = now(), last_error = %s WHERE id = %s", str(e)[:1000], row["id"])
            db.log("tickets", f"fonte {row['id']} ({row['full_name']}): {e}", "error")


def destino(job_id: int) -> dict | None:
    """Onde o job fala com quem pediu: o PR da continuação (conversa.py), o ticket do Jira, Linear ou GitLab, ou a issue
    do GitHub. None para job sem ticket (pedido no painel, projeto, benchmark)."""
    job = db.one("SELECT j.ticket, r.connection_id, r.full_name FROM jobs j JOIN repos r ON r.name = j.repo WHERE j.id = %s", job_id)
    if not job or not job["ticket"]:
        return None
    t = job["ticket"]
    cont = t.get("continuacao") or {}
    if cont.get("pr") and job["connection_id"]:
        return {"kind": "github", "connection_id": job["connection_id"], "repo": job["full_name"], "number": int(cont["pr"])}
    if t.get("kind") in trackers.SOURCE_KINDS:
        return {"kind": "tracker", "source_id": int(t["source_id"]), "external_id": t["external_id"]}
    if t.get("kind") == "github_issues" and job["connection_id"]:
        return {"kind": "github", "connection_id": job["connection_id"], "repo": job["full_name"], "number": int(str(t["external_id"]).lstrip("#"))}
    return None


def notify(job_id: int, text: str) -> None:
    """Comenta no ticket de origem do job, pela fila de saída (saidas.py): grava agora, envia em ordem e com reenvio.
    Nunca derruba o job."""
    try:
        d = destino(job_id)
        if d:
            saidas.enfileirar(job_id, d, text)
    except Exception as e:
        db.log("tickets", f"não enfileirou o comentário do job #{job_id}: {e}", "warn")


def link(job_id: int) -> str:
    return f"{github.PUBLIC_URL}/#job-{job_id}"


def close(job_id: int) -> None:
    """Fecha a issue do GitHub de origem quando o PR do job entra no repositório. O "Closes #N" do PR só fecha a issue
    num merge na branch padrão: com deploy por branch o PR entra na de staging (develop) e a promoção para a padrão
    não leva a referência, então quem fecha é o VVBuilder. Nunca derruba o job."""
    job = db.one("SELECT j.ticket, r.connection_id, r.full_name FROM jobs j JOIN repos r ON r.name = j.repo WHERE j.id = %s", job_id)
    if not job or not job["ticket"] or job["ticket"].get("kind") != "github_issues" or not job["connection_id"]:
        return
    try:
        github.close_issue(job["connection_id"], job["full_name"], int(job["ticket"]["external_id"].lstrip("#")))
    except Exception as e:
        db.log("tickets", f"não fechou o ticket do job #{job_id}: {e}", "warn")


def start_poller(start: Callable[[int], None]) -> None:
    def loop() -> None:
        while True:
            if not replicas.wait_leader(replicas.ELECTION_S):
                continue  # só o líder consulta as fontes; o webhook consulta na réplica que o recebe
            try:
                poll_once(start)
            except Exception as e:
                db.log("tickets", f"consulta das fontes falhou: {e}", "error")
            time.sleep(POLL_S)

    threading.Thread(target=loop, daemon=True, name="tickets").start()

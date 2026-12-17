"""Estado do VVBuilder no Postgres: jobs, passos (a fila dos workers), log, evidências, workers e a
configuração do cliente (conexões, repositórios, fontes de tickets e regras)."""

from __future__ import annotations

import os
from typing import Any

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://vvbuilder:vvbuilder@localhost:5432/vvbuilder")

pool = ConnectionPool(DATABASE_URL, min_size=1, max_size=20, kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row}, open=False)

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  id serial PRIMARY KEY,
  title text NOT NULL,
  issue text NOT NULL,
  repo text NOT NULL,
  agent text NOT NULL,
  status text NOT NULL DEFAULT 'queued',
  current_step text,
  max_fixes int NOT NULL DEFAULT 2,
  require_approval boolean NOT NULL DEFAULT true,
  score int,
  result jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS tasks (
  id serial PRIMARY KEY,
  job_id int NOT NULL REFERENCES jobs(id),
  key text NOT NULL,
  step text NOT NULL,
  payload jsonb NOT NULL,
  status text NOT NULL DEFAULT 'queued',
  result jsonb,
  error text,
  worker text,
  created_at timestamptz NOT NULL DEFAULT now(),
  claimed_at timestamptz,
  finished_at timestamptz,
  UNIQUE (job_id, key)
);
CREATE TABLE IF NOT EXISTS job_events (
  id bigserial PRIMARY KEY,
  job_id int NOT NULL REFERENCES jobs(id),
  at timestamptz NOT NULL DEFAULT now(),
  step text,
  kind text NOT NULL,
  text text NOT NULL
);
CREATE INDEX IF NOT EXISTS job_events_job ON job_events (job_id, id);
CREATE TABLE IF NOT EXISTS artifacts (
  id serial PRIMARY KEY,
  job_id int NOT NULL REFERENCES jobs(id),
  task_id int REFERENCES tasks(id),
  name text NOT NULL,
  kind text NOT NULL,
  content text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS connections (
  id serial PRIMARY KEY,
  kind text NOT NULL,
  name text NOT NULL,
  config jsonb NOT NULL DEFAULT '{}',
  secret bytea,
  status text NOT NULL DEFAULT 'pending',
  state text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS repos (
  id serial PRIMARY KEY,
  name text UNIQUE NOT NULL,
  kind text NOT NULL DEFAULT 'local',
  connection_id int REFERENCES connections(id) ON DELETE CASCADE,
  full_name text,
  clone_url text,
  html_url text,
  default_branch text NOT NULL DEFAULT 'main',
  vvpost_project text,
  vvpost_workspace text NOT NULL DEFAULT 'vvpost',
  vvpost_environment text NOT NULL DEFAULT 'vvbuilder',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ticket_sources (
  id serial PRIMARY KEY,
  kind text NOT NULL,
  repo_id int NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
  config jsonb NOT NULL DEFAULT '{}',
  enabled boolean NOT NULL DEFAULT true,
  last_poll_at timestamptz,
  last_error text,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS tickets (
  id serial PRIMARY KEY,
  source_id int NOT NULL REFERENCES ticket_sources(id) ON DELETE CASCADE,
  external_id text NOT NULL,
  url text,
  title text NOT NULL,
  job_id int REFERENCES jobs(id),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (source_id, external_id)
);
CREATE TABLE IF NOT EXISTS settings (
  key text PRIMARY KEY,
  value jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS service_logs (
  id bigserial PRIMARY KEY,
  at timestamptz NOT NULL DEFAULT now(),
  source text NOT NULL,
  level text NOT NULL DEFAULT 'info',
  text text NOT NULL
);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS ticket jsonb;
-- Quem abriu a frente: "central" quando foi a central do VVPost (central.py conta os tetos e o disjuntor por ela).
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS origem text;
-- Fonte de outro sistema (Jira, Linear, GitLab: trackers.py): a conexão de onde vêm os tickets; a do GitHub é a do repositório.
ALTER TABLE ticket_sources ADD COLUMN IF NOT EXISTS connection_id int REFERENCES connections(id) ON DELETE CASCADE;
-- VVCloud: o app (e o serviço do template) onde o repositório roda; vazio = sem deploy.
ALTER TABLE repos ADD COLUMN IF NOT EXISTS vvcloud_app text;
ALTER TABLE repos ADD COLUMN IF NOT EXISTS vvcloud_service text NOT NULL DEFAULT 'api';
-- Espelhos do deploy por branch (pipeline.py): o mesmo commit sobe também em apps do VVCloud de outros clientes,
-- [{"cliente": "outro-cliente", "vvcloud": "app", "servico": "api"}]. Vem da etapa staging da esteira.
ALTER TABLE repos ADD COLUMN IF NOT EXISTS deploy_mirrors jsonb;
-- Deploy por branch ({"staging": "develop", "production": "main"}) e versão do app de celular: a configuração fica no
-- repositório; quem age é a extensão de entrega (extensoes.implantacao).
ALTER TABLE repos ADD COLUMN IF NOT EXISTS deploy_branches jsonb;
ALTER TABLE repos ADD COLUMN IF NOT EXISTS mobile_release jsonb;
-- Deploy pelo GitHub Actions do próprio repositório ({workflow, staging, production, environment}, deploy_actions.py).
ALTER TABLE repos ADD COLUMN IF NOT EXISTS deploy_actions jsonb;
-- Deploy no Kubernetes do cliente ({branch, imagem, staging: {cluster, namespace, deployment, container}, producao}, deploy_kubernetes.py).
ALTER TABLE repos ADD COLUMN IF NOT EXISTS deploy_kubernetes jsonb;
-- Clientes do VVBuilder do operador: cada um com o próprio VVCloud (endereço, login do agente no realm do cliente,
-- robô do registro, chave da documentação) e o segredo do webhook (clients.py). config guarda o que não é segredo;
-- secret, cifrado com VVBUILDER_SECRET_KEY, o resto. Repositório e job sem cliente usam a configuração única do .env.
CREATE TABLE IF NOT EXISTS clients (
  id serial PRIMARY KEY,
  name text UNIQUE NOT NULL,
  display_name text,
  config jsonb NOT NULL DEFAULT '{}',
  secret bytea,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE repos ADD COLUMN IF NOT EXISTS client_id int REFERENCES clients(id);
ALTER TABLE connections ADD COLUMN IF NOT EXISTS client_id int REFERENCES clients(id);
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS client_id int REFERENCES clients(id);
-- Retomar apaga os passos que falharam (budget.resume, api_jobs.retry, projetos): o artefato fica no job, sem o passo. Com a
-- referência sem ON DELETE, o artefato de um passo falho (o caderno, a evidência) dava 500 no retomar.
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'artifacts_task_id_fkey' AND confdeltype <> 'n') THEN
    ALTER TABLE artifacts DROP CONSTRAINT artifacts_task_id_fkey;
    ALTER TABLE artifacts ADD CONSTRAINT artifacts_task_id_fkey FOREIGN KEY (task_id) REFERENCES tasks(id) ON DELETE SET NULL;
  END IF;
END $$;
-- O job é do cliente do repositório no momento em que nasce (todo INSERT de job passa por aqui).
CREATE OR REPLACE FUNCTION jobs_client() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.client_id IS NULL THEN
    SELECT client_id INTO NEW.client_id FROM repos WHERE name = NEW.repo;
  END IF;
  RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS jobs_client ON jobs;
CREATE TRIGGER jobs_client BEFORE INSERT ON jobs FOR EACH ROW EXECUTE FUNCTION jobs_client();
CREATE TABLE IF NOT EXISTS workers (
  name text PRIMARY KEY,
  last_seen timestamptz NOT NULL,
  info jsonb NOT NULL
);
-- O último boot do worker (POST /api/worker/boot): conta como mudança de estado em mesmo_estado.py.
ALTER TABLE workers ADD COLUMN IF NOT EXISTS boot_em timestamptz;
-- A capacidade que falta a um worker num repositório (ambiente.py): os gates dele não vão mais para essa máquina.
CREATE TABLE IF NOT EXISTS worker_lacunas (
  worker text NOT NULL,
  repo text NOT NULL,
  grupo text NOT NULL,
  motivo text,
  job_id int,
  em timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (worker, repo, grupo)
);
-- Worker esvaziando para atualizar (drenagem.py): vale para o processo (boot) que estava no ar.
CREATE TABLE IF NOT EXISTS drenagem (
  name text PRIMARY KEY,
  boot text,
  autor text NOT NULL,
  desde timestamptz NOT NULL DEFAULT now()
);
-- Drenagem com pausa: os passos que rodam param e voltam para a fila (POST /api/worker/tasks/<id>/pausar).
ALTER TABLE drenagem ADD COLUMN IF NOT EXISTS pausar boolean NOT NULL DEFAULT false;
-- Drenagem com prazo ({"expira_s": N}): passado o prazo, vale como desfeita (o DELETE do script que não chegou).
ALTER TABLE drenagem ADD COLUMN IF NOT EXISTS ate timestamptz;
-- Drenagem fixa ({"fixa": true}): vale para qualquer processo do worker (o contêiner recriado, o orquestrador reiniciado)
-- e só sai com DELETE ...?fixa=true; a drenagem com prazo e o DELETE do script de troca não a desfazem.
ALTER TABLE drenagem ADD COLUMN IF NOT EXISTS fixa boolean NOT NULL DEFAULT false;
-- A cota do provedor que acabou (cotas.py): o painel e o /api/espera mostram por algumas horas.
CREATE TABLE IF NOT EXISTS cotas (
  provedor text PRIMARY KEY,
  modelo text,
  erro text,
  job_id int,
  em timestamptz NOT NULL DEFAULT now()
);
-- A hora em que o provedor disse que a cota volta (limites.py): a marca vale até ela.
ALTER TABLE cotas ADD COLUMN IF NOT EXISTS volta timestamptz;
-- Os limites de uso dos planos lidos do provedor (limites.py): a janela, o uso, o reset e o saldo.
CREATE TABLE IF NOT EXISTS limites (
  provedor text NOT NULL,
  janela text NOT NULL,
  usado real,
  reset timestamptz,
  saldo real,
  moeda text,
  bloqueado boolean NOT NULL DEFAULT false,
  fonte text,
  maquina text,
  em timestamptz NOT NULL,
  PRIMARY KEY (provedor, janela)
);
"""


def init() -> None:
    pool.open(wait=True, timeout=60)
    with pool.connection() as c:
        c.execute(SCHEMA, prepare=False)


def script(sql: str) -> None:
    """Vários comandos de uma vez (esquema): sem parâmetros e sem prepared statement, como no init."""
    with pool.connection() as c:
        c.execute(sql, prepare=False)


def q(sql: str, *args: Any) -> list[dict]:
    with pool.connection() as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else []


def one(sql: str, *args: Any) -> dict | None:
    rows = q(sql, *args)
    return rows[0] if rows else None


def j(value: Any) -> Jsonb:
    return Jsonb(value)


DEFAULT_SETTINGS = {"default_agent": "simulado", "max_fixes": 2, "require_approval": True, "auto_approve_score": 101,
                    # Tetos dos agentes (budget.py): sem teto por job até alguém pôr um; 80 turnos por execução, como era fixo no worker.
                    "job_budget_usd": None, "agent_max_turns": 80, "agents_paused": False,
                    # Revisor independente (graph.critique): "auto" escolhe uma CLI diferente da do job; "off" desliga.
                    "reviewer_agent": "auto",
                    # Passo de plano (graph.plan): "sempre" roda o Planner antes do Coder; "nunca" vai direto ao Coder.
                    "plan_step": "sempre",
                    # Sem produto para gravar (faltantes.py): pedir ao gerente, prototipar ou parar.
                    "sem_produto": "pedir",
                    # Roteador do agente "auto" (roteador.py): {niveis, teto}; None usa os níveis padrão.
                    "roteador": None,
                    # Job parado (alerta_parado.py): minutos de job rodando sem evento novo até contar como parado (0 desliga);
                    # tentativas automáticas por job e tipo de parada antes de chamar o dono, e os minutos entre elas.
                    # Sem worker no ar: minutos esperando o sinal e pedidos de reinício ao vigia local antes de chamar o dono.
                    "alerta_sem_evento_min": 30, "alerta_tentativas_max": 2, "alerta_espaco_min": 10,
                    "alerta_worker_espera_min": 5, "alerta_worker_reinicios_max": 2,
                    # Turnos da conversa do painel respondendo ao mesmo tempo, somando as máquinas (api_worker.claim) e
                    # as vagas da faixa conversa de cada worker (vagas_conversa.py, pelo heartbeat).
                    "conversas_em_paralelo": 3,
                    # Só o relay opera (relay_modo.py): auto (ativo enquanto o chat usa o relay), ligado ou desligado.
                    "relay_modo": "auto"}


def settings() -> dict:
    rows = q("SELECT key, value FROM settings")
    return {**DEFAULT_SETTINGS, **{r["key"]: r["value"] for r in rows}}


def log(source: str, text: str, level: str = "info") -> None:
    """Log dos componentes (aba Logs do painel); também vai para a saída do contêiner."""
    print(f"[{source}] {text}", flush=True)
    try:
        q("INSERT INTO service_logs (source, level, text) VALUES (%s, %s, %s)", source, level, text[:8000])
    except Exception:
        pass


def event(job_id: int, kind: str, text: str, step: str | None = None) -> None:
    q("INSERT INTO job_events (job_id, kind, text, step) VALUES (%s, %s, %s, %s)", job_id, kind, text, step)


def set_job(job_id: int, **fields: Any) -> None:
    sets = ", ".join(f"{k} = %s" for k in fields)
    values = [j(v) if isinstance(v, (dict, list)) else v for v in fields.values()]
    q(f"UPDATE jobs SET {sets}, updated_at = now() WHERE id = %s", *values, job_id)


def job_rodando(job_id: int, **fields: Any) -> bool:
    """Põe o job em running (com os campos dados) só se ninguém o cancelou: False quando ele está cancelado. O set_job
    sem condição desfazia o Cancelar que chegasse entre a checagem do começo do passo e a fila (DW3, 09/11: o job 521,
    cancelado pela adoção enquanto o prompt do plano levava 59 s, voltou a running e o passo entrou na fila)."""
    sets = "".join(f", {k} = %s" for k in fields)
    values = [j(v) if isinstance(v, (dict, list)) else v for v in fields.values()]
    return bool(q(f"UPDATE jobs SET status = 'running'{sets}, updated_at = now() WHERE id = %s AND status <> 'cancelled' "
                  "RETURNING id", *values, job_id))


def merge_result(job_id: int, patch: dict) -> None:
    q("UPDATE jobs SET result = result || %s, updated_at = now() WHERE id = %s", j(patch), job_id)

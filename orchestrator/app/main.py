"""API e painel do control plane do VVBuilder."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from langgraph.checkpoint.postgres import PostgresSaver

from . import extensoes  # noqa: E402  (antes dos módulos: a nuvem se registra aqui)
from . import agent_keys, alerta_parado, ambiente, parada, recuperacao_worker, ao_vivo, limpeza_midia, api_cliente, api_jobs, api_worker, assumir, autoajuste, autoajuste_proponente, benchmark, budget, canal, canal_espera, canal_retencao, clients, codigo, conducao, condutancia, condutancia_trajetos, condutor, conflicts, conversa_painel, curvas, db, decisoes, decisoes_ao_vivo, delegacao, drenagem, eficiencia, entrega, errada, espera_nota, grafo_plano_revisao, esteira, esteira_stream, externo, fatos, ficha, forja, gargalos, grafo, graph, hooks, leases, mecanismos, memory, metrics, notas_gerente, nucleo, nucleo_conectoma, nucleo_fluxo, observability, projetos, provas, registro, regressao, replicas, repo_vvpost, rodadas, saida_sombra, saidas, servico, sintetico_busca, sintetico_nucleo, sintetico_real, sintetico_trajetos, sonho, status, teto_turnos, tickets, trackers, turnos
from .contexto import api as contexto_api, bracos as contexto_bracos, indice as contexto_indice



@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    replicas.init()
    esteira.init()
    for iniciar in extensoes.iniciar:  # as máquinas pareadas da nuvem (extensoes.py)
        iniciar()
    notas_gerente.init()
    espera_nota.init()
    agent_keys.init()
    leases.init()
    budget.init(conducao.resume_job)
    memory.init()
    saidas.init()
    observability.init()
    metrics.init()
    ao_vivo.init()
    conversa_painel.init()
    canal.init()
    canal_retencao.init()
    saver = PostgresSaver(db.pool)
    saver.setup()
    conducao.compiled = graph.build(saver)
    # Os jobs que esta réplica conduzia quando parou continuam já; os das outras réplicas que caíram, o líder adota
    # quando o sinal delas vence (replicas.py).
    conducao.adopt(db.q("SELECT id, agent, ticket FROM jobs WHERE status IN ('queued', 'running') AND driver = %s", replicas.NAME))
    replicas.leader_loop("adoption", lambda: conducao.adopt(replicas.orphans()), 10)
    tickets.start_poller(lambda job_id: conducao.start(job_id, None))
    hooks.init(lambda job_id: conducao.start(job_id, None), conducao.start)
    trackers.init(lambda job_id: conducao.start(job_id, None))
    for no_ar in extensoes.no_ar:  # o pipeline de deploy e os eventos do VVCloud (ext_vvcloud.py)
        no_ar()
    conflicts.init(lambda job_id: conducao.start(job_id, None))
    benchmark.init(lambda job_id: conducao.start(job_id, None))
    autoajuste.init()
    condutor.init()
    decisoes.init()
    nucleo.init()
    decisoes_ao_vivo.init()
    esteira_stream.init()
    projetos.init(lambda job_id: conducao.start(job_id, None))
    externo.init()
    ficha.init()
    provas.init()
    fatos.init()
    sonho.init()
    status.init()
    alerta_parado.init()
    repo_vvpost.init()
    recuperacao_worker.init()
    codigo.init()
    teto_turnos.init()
    registro.init()
    db.log("orchestrator", "control plane no ar")
    yield
    db.pool.close()


app = FastAPI(title="VVBuilder", lifespan=lifespan)
extensoes.carregar()
for router in extensoes.routers:  # as rotas das extensões (nuvem, VVCloud) entram primeiro
    app.include_router(router)
app.include_router(servico.router)
app.include_router(notas_gerente.router)
app.include_router(espera_nota.router)
app.include_router(errada.router)
app.include_router(grafo_plano_revisao.router)
app.include_router(eficiencia.router)
app.include_router(drenagem.router)
app.include_router(limpeza_midia.router)
app.include_router(alerta_parado.router)
app.include_router(parada.router)
app.include_router(repo_vvpost.router)
app.include_router(assumir.router)
app.include_router(recuperacao_worker.router)
app.include_router(grafo.router)
app.include_router(agent_keys.router)
app.include_router(clients.router)
app.include_router(esteira.router)
app.include_router(regressao.router)
app.include_router(saida_sombra.router)
app.include_router(hooks.router)
app.include_router(budget.router)
app.include_router(memory.router)
app.include_router(mecanismos.router)
app.include_router(condutancia.router)
app.include_router(benchmark.router)
app.include_router(autoajuste.router)
app.include_router(autoajuste_proponente.router)
app.include_router(gargalos.router)
app.include_router(condutor.router)
app.include_router(decisoes.router)
app.include_router(decisoes_ao_vivo.router)
app.include_router(esteira_stream.router)
app.include_router(curvas.router)
app.include_router(sintetico_busca.router)
app.include_router(sintetico_real.router)
app.include_router(contexto_api.router)
app.include_router(contexto_bracos.router)
app.include_router(contexto_indice.router)
app.include_router(sintetico_trajetos.router)
app.include_router(sintetico_nucleo.router)
app.include_router(entrega.router)
app.include_router(condutancia_trajetos.router)
app.include_router(forja.router)
app.include_router(turnos.router)
app.include_router(rodadas.router)
app.include_router(nucleo.router)
app.include_router(nucleo_fluxo.router)
app.include_router(nucleo_conectoma.router)
app.include_router(ambiente.router)
app.include_router(projetos.router)
app.include_router(externo.router)
app.include_router(conversa_painel.router)
app.include_router(canal.router)
app.include_router(canal_retencao.router)
app.include_router(canal_espera.router)
app.include_router(ao_vivo.router)
app.include_router(status.router)
app.include_router(ficha.router)
app.include_router(provas.router)
app.include_router(fatos.router)
app.include_router(sonho.router)
app.include_router(delegacao.router)
app.include_router(codigo.router)


# O que a nuvem monta no app (o painel web e o filtro da porta mTLS, extensoes.py); o motor sozinho não tem painel.
for montar in extensoes.montar:
    montar(app)


# As rotas do painel e dos workers vêm depois das dos módulos, na ordem de antes (a primeira que casa vale).
app.include_router(api_jobs.router)
app.include_router(api_cliente.router)
app.include_router(api_worker.router)
# Por último: POST /api/connections/{kind} (Jira, Linear, GitLab) não pode tomar o lugar de POST /api/connections/github.
app.include_router(trackers.router)

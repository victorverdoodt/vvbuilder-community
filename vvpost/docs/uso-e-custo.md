## Uso da IA e Langfuse

Cada execução de um agente vira um registro no orquestrador (`agent_runs`): prompt, resposta, duração, cada ferramenta
com entrada e saída e os tokens (entrada, saída e cache) por modelo, nas quatro CLIs. Cada uma roda com a saída em JSON,
um evento por linha (Claude Code `--output-format stream-json`, Codex `exec --json`, Gemini `--output-format stream-json`
e OpenCode `run --format json`), então a saída ao vivo do painel mostra o texto do agente e as ferramentas enquanto ele
trabalha (`→ Bash npm test`, `← erro: …`) e fecha com os turnos, os tokens e o custo.

O Claude Code e o OpenCode informam o custo. O Codex e o Gemini só informam os tokens: o orquestrador estima o custo
pela tabela de preços dele (`PRICES` em `orchestrator/app/observability.py`, preço público por milhão de tokens) e o
painel mostra com `≈`. Modelo fora da tabela fica "sem preço", nunca com um preço chutado; para acrescentar um modelo ou
trocar um preço, `VVBUILDER_PRECOS` no `.env`, com entrada, cache lido, cache gravado e saída em US$ por milhão:
`VVBUILDER_PRECOS={"gpt-5.5": [1.25, 0.125, 0, 10]}`. O Codex não diz o modelo na saída: vale o do passo (esteira.yaml)
ou o `model` do `~/.codex/config.toml`. No OpenCode, as subtarefas (ferramenta `task`) não entram na conta.

O painel lê o uso pela API, com ou sem Langfuse: a aba **Uso e custo** abre com os quatro números da janela (V por
job, acerto, US$ por job e horas por job, `GET /api/metrics/resumo?days=7`, cada um com a variação contra a janela
anterior do mesmo tamanho; acerto e V contam o mesmo conjunto, os jobs que a condutância julga, e a entrega errada
que a produção marcou (revert, issue reaberta ou o gerente, `errada.py`) não é acerto e custa no V) e traz o desempenho da esteira, o gasto por dia, por agente, repositório e passo, e a prova
(o benchmark e o sintético do núcleo, que roda num subprocesso, um por vez, com o resultado guardado por uma hora:
enquanto roda, o painel mostra "rodando…" e relê); cada execução tem a aba **Uso e custo** com os passos e o link do trace.

O **desempenho** conta os jobs de código criados no período (issues, painel e conflitos; sem deploys nem análises de
erro), no total e por agente:

- **taxa de acerto**: entregues (PR aberto) sobre os decididos (entregues, recusados, parados nos gates ou com falha);
- **sem intervenção**: entregues com aprovação automática e sem retomada manual (o painel conta cada "Retomar");
- **gates de primeira**: a primeira rodada dos gates passou, sem correção; e as correções por job em média;
- **tempo até o PR** (mediana e p90, da criação ao fim da entrega, com a fila e a espera da aprovação) e o tempo de máquina;
- **custo por entrega**: tudo o que os agentes gastaram, inclusive nos jobs que não entregaram, sobre as entregas;
- **tokens por entrega**: entrada, cache lido e gravado e saída, contados do mesmo jeito, e a fração da entrada que veio
  do cache;
- **reprovações por gate** (rodadas, reprovações, as da primeira rodada e quantos jobs) e **tempo por passo** (mediana,
  p90 e espera na fila);
- **tokens por passo** (plan, code, fix, critique..., com as rodadas e as novas tentativas juntas): total, mediana por
  execução, saída, fração do cache e voltas. Mostra onde o job gasta antes de mexer nos prompts.

| Rota | O que traz |
| --- | --- |
| `GET /api/jobs` | `cost_usd`, `tokens_in`, `tokens_out` e `duration_s` (tempo do agente) por job; `null` sem execução |
| `GET /api/jobs/page` | a lista do painel em páginas (`page`, `size`), com filtro por `status` (separados por vírgula), `repo` e busca `q`; traz `total`, `counts` por status e `repos` |
| `GET /api/jobs/{id}/usage` | `total` e `steps` (passo, rodada, agente, modelo, tokens, cache, custo, turnos, duração) e `trace_url` |
| `GET /api/usage?days=30` | `series` por dia (jobs, custo, tokens, custo estimado e chamadas sem preço) e as quebras `by_agent`, `by_repo` e `by_step` |
| `GET /api/metrics?days=30` | o desempenho: `total`, `by_agent`, `by_origin` e `by_repo` (jobs, entregues, `success_rate`, `autonomous_rate`, `first_gates_rate`, `fixes_avg`, `to_pr_p50_s`, `to_pr_p90_s`, `machine_p50_s`, `cost_per_delivery`, `tokens`, `tokens_per_delivery`, `cache_rate`), `gates`, `steps` e `tokens` (por passo) |

Com o Langfuse ligado, cada job é um trace (sessão = repositório, usuário = cliente, tags com repositório, agente e
origem): um span por passo do worker com a duração, o resultado e o erro; dentro do passo, o agente, uma generation por
modelo com tokens e custo, as ferramentas (as do subagente dentro da ferramenta `Task`) e o texto do agente; e os
eventos do job (aprovação, entrega, falhas). O envio é pela API OpenTelemetry do Langfuse
(`/api/public/otel/v1/traces`), por um exportador do orquestrador que marca o que mandou: Langfuse fora do ar só
atrasa. O que sai passa pela mesma limpeza das issues (sem CPF, e-mail, telefone nem credencial).

Para subir o Langfuse junto (web, worker, ClickHouse, Redis e MinIO, com o Postgres do VVBuilder): no `.env`,
`COMPOSE_PROFILES=langfuse` e `LANGFUSE_HOST=http://langfuse-web:3000`, rode `./setup.sh` (gera as chaves do projeto e
os segredos) e `docker compose up -d`. Entra em http://localhost:3000 com `LANGFUSE_ADMIN_EMAIL` e
`LANGFUSE_ADMIN_PASSWORD`; o projeto "Esteira" já nasce com as chaves do `.env`. Para um Langfuse de fora, só
`LANGFUSE_HOST`, `LANGFUSE_PUBLIC_URL` e as chaves do projeto dele. Precisa de cerca de 2 GB de memória a mais.

### O contexto bloco a bloco

Cada execução grava também o prompt partido nos blocos que a esteira monta (`agent_runs.data.blocos`,
`orchestrator/app/contexto/blocos.py`): as regras do papel, os gates, o mapa, a memória, os jobs parecidos, a issue, o
plano, os trechos, o histórico das rodadas, as falhas, a passagem, as notas e o diff. O segmentador corta o prompt nas
linhas com que cada bloco começa, então vale também para as execuções de antes, pelo prompt guardado. Por bloco: a
estabilidade (papel, repositório, job, rodada), a classe (prefixo, o que vem antes do primeiro bloco que muda por job e
pode vir do cache entre jobs, ou variável), os caracteres, os tokens estimados (caracteres / 3,5 no Claude, / 4 nos
outros), quantos arquivos ele cita e quantos desses o agente abriu, editou ou citou num comando; e da execução, quantos
arquivos ela tocou e quantos nenhum bloco citava (o que o agente teve de ir buscar). Os blocos que um passo entrega ao
seguinte levam a aresta (`planner→coder`, `gates→fixer`, `fixer→fixer`, `coder→revisor`).

| Rota | O que traz |
| --- | --- |
| `GET /api/esteira/contexto?dias=30&repo=` | `blocos` por passo e bloco (execuções, tokens, mediana, citados, usados e a fração `uso`), `arestas`, `passos` (prompt mediano, fração do prefixo, arquivos lidos e fora, tokens reais e US$ medianos) e `sobra_cli`: por agente, o contexto do pedido menos o nosso prompt nas execuções de um turno (o system prompt da CLI e os esquemas das ferramentas) |
| `GET /api/jobs/{id}/contexto` | os blocos de cada execução do job, com os tokens reais |

No painel, o nó escolhido na página **Esteira** mostra o **contexto por bloco** daquele passo: bloco grande com uso baixo é o candidato do orçamento de
contexto. O **replay de contexto** (`python3 -m app.contexto.replay --dias 30 [--exportar casos.json]`) transforma cada
execução num caso só com números e nomes de bloco e pontua uma política pelo que teria servido: bloco servido e usado é
acerto, servido e não usado é desperdício (os tokens dele), não servido e usado é falta (2.500 tokens por arquivo, a
leitura e o turno a mais). `hoje` serve tudo, `oraculo` só o usado (o teto do que um compositor pouparia) e `sem_<bloco>`
mostra quanto um bloco vale por passo.

## Teto de gasto e botão de parar os agentes

O gasto dos agentes tem teto (`orchestrator/app/budget.py`), pelo mesmo custo do `agent_runs` (o informado pelo
Claude Code e pelo OpenCode e o estimado do Codex e do Gemini; execução sem preço não conta):

- **por job**: `job_budget_usd` nas regras do painel (0 = sem teto) e `job_usd` do cliente; vale o menor;
- **por cliente no mês**: `month_usd` do cliente (`PUT /api/clients/<cliente>/limits {"job_usd": 5, "month_usd": 200}`;
  `null` apaga um teto); `GET /api/budget` mostra os tetos e o gasto do mês de cada cliente;
- **por projeto**: `teto_usd` do projeto (Projetos, acima), sobre todos os jobs dele;
- **turnos por execução**: `agent_max_turns` nas regras (padrão 80).

Antes de cada passo de agente (plano, código, correção, análise), o orquestrador soma o gasto: no teto, o passo não
sai para a fila e o job para como **teto de gasto** (`budget_exceeded`), com o motivo nos eventos. Dentro do passo, o
worker recebe os turnos e o que resta do orçamento: o Claude Code roda com `--max-turns` e `--max-budget-usd`; o Codex,
o Gemini e o OpenCode param pelo worker quando os turnos (ou as ferramentas chamadas) passam do teto e, no OpenCode,
quando o custo informado ao vivo passa do que resta. O Codex e o Gemini só têm o custo no fim, pela estimativa; o teto
deles vale do passo seguinte. Subiu o teto, **Retomar** continua o job do último checkpoint.

**Teto de turnos vira continuação**: a execução que chega no teto de turnos não perde o passo. O worker retoma a sessão
dela (ou abre uma nova com o prompt, na CLI sem sessão) com o aviso de continuar do que já mudou no repositório, até
`agents.CONTINUACOES` vezes (padrão 2), se sobram 3 minutos do passo e orçamento. A próxima execução recebe o que
restava do orçamento menos o que a parada gastou. Só depois disso o passo para pelo teto. O teto de custo para na hora,
como antes. Cada continuação vira um evento do job e uma execução própria no registro dos agentes.

**Tempo da execução vira continuação**: a execução que chega no tempo máximo (o worker mata a CLI e o que ela abriu)
também não perde o passo, se fez ao menos um turno e sobra orçamento. O worker retoma a sessão numa janela nova do mesmo
tamanho, com o aviso de continuar do que já mudou e de usar comandos com tempo limite, até `agents.CONTINUACOES_TEMPO`
vezes (padrão 2; `0` desliga). Um passo vai a no máximo três vezes o tempo de uma execução. Vira um evento do job.
Esgotadas as continuações, o passo termina com o que já mudou em vez de morrer com `-9`: no `code` e no `fix`, as
mudanças seguem para os gates e para o checkpoint (o Fixer ainda tem a vez dele), com `tempo_esgotado` no resultado e um
aviso no job; no `plan`, segue o plano escrito até ali, com o aviso de que pode estar incompleto (sem nada escrito, o
passo falha dizendo o tempo). O plano devolve a pasta como a encontrou, com o que a tentativa anterior do item deixou.
Um passo de código que falha por outro motivo também grava o checkpoint antes de terminar.

**Teto de turnos pela estimativa do plano**: o Planner termina o plano com `Turnos: N`, quantos turnos o Coder precisa,
e o backlog de um projeto traz `turnos` em cada item (de 5 a 400). O teto do Coder passa a ser 1,5 vez a estimativa
(`graph.TURNOS_FOLGA`), entre 15 e o dobro do `agent_max_turns`: o ajuste pequeno não roda 80 turnos em círculo, e
o módulo grande não para no meio. Vale a do Planner do job e, sem ela, a do item; sem nenhuma, o teto das regras. O
evento do passo diz o teto escolhido.

**Teto de turnos que se ajusta sozinho** (`teto_turnos.py`): o passo que passa do teto de turnos depois das
continuações não para mais o job. Ele roda de novo (`code-t1`, `code-t2`, até `teto_turnos.RETOMADAS` vezes) a partir do
que ficou no repositório, com a nota de conferir o `git diff` e terminar o que falta, e com um teto maior. O teto maior
vem de um fator aprendido por agente, modelo e passo (tabela `teto_turnos`): ele sobe 1,5 vez a cada passo que bate no
teto (até 4) e desce 3% a cada passo que termina dentro dele (nunca abaixo de 1). O fator multiplica o teto que o passo
teria (o das regras ou o da estimativa do plano), e o evento do passo diz o fator usado. Só depois das retomadas o job
para pelo teto, como antes. O teto de custo não muda: dinheiro continua parando o job na hora. Veio do benchmark de
07/11, em que dois casos do MiniMax pararam com 23 e 38 turnos contra tetos de 21 e 36, sem código errado.

**Erro passageiro do provedor**: a CLI que sai com erro e termina com 429, 5xx, "overloaded" ou falha de rede roda de
novo uma vez (`agents.RETRIES`, padrão 1), depois de `agents.RETRY_WAIT_S` (padrão 45 s), no tempo que
sobrou do passo e com o aviso de continuar do que já mudou. Cota acabada ou chave recusada não repete. Cada tentativa é
uma execução própria no registro dos agentes.

**Cota do provedor acabou no meio do passo**: a CLI que repete em silêncio a chamada recusada (o OpenCode Go com "Go
usage limit exceeded") ficava muda até o tempo do passo e morria com `-9`. O worker lê a saída ao vivo e, depois de
`agents.COTA_REPETICOES` (padrão 3) recusas por cota sem uma ferramenta no meio ("usage limit exceeded", "insufficient
balance", "insufficient_quota", "quota exceeded"...), para a CLI na hora com `provedor: <cli> (<modelo>) recusou: cota
esgotada (...)`. Com modelo de reserva (`VVBUILDER_MODELO_RESERVA`, pares `de=para` de prefixos; o padrão
troca o DeepSeek do OpenCode Go pela API do DeepSeek: `opencode-go/deepseek-v4.1-flash` vai para `deepseek/deepseek-flash`,
que é o flash da API direta, e o resto troca só o prefixo (`opencode-go/deepseek-v4-pro` → `deepseek/deepseek-v4-pro`); `nenhuma` desliga), o
passo segue nele uma vez, com o que já mudou, e o job ganha um evento. A CLI que sai com 0 depois da recusa, sem
usar ferramenta (o OpenCode com "Insufficient Balance" da API do DeepSeek), também é cota. Sem reserva, no agente `auto`
o roteador tenta o próximo candidato; com o modelo fixo, o passo **espera a cota voltar** no mesmo job
(`esperando_cota` no resultado, um aviso no job): de `graph.COTA_ESPERA_S` (60) em 60 s olha se o provedor saiu de
`cotas` (o teste da chave no worker, de `agent_keys.TESTE_S` em 1800 s, ou a chave nova colada no painel) e roda
o passo de novo (`<passo>-c2`), sem execução nova nem tentativa do item. Passado `graph.COTA_ESPERA_MAX_S` (86400;
`0` sem limite), o passo falha, e num projeto conta como da máquina. O item de projeto que parou por tempo com a cota
(antes desta espera) volta sozinho para a fila quando a cota volta, com a contagem zerada. O provedor e a hora ficam na tabela `cotas`: o bloco "Espera você" do painel e o `GET /api/espera` mostram
"cota esgotada em <provedor> às HH:MM UTC" por `cotas.COTA_AVISO_H` horas (padrão 6) depois da última recusa. Enquanto o aviso vale, o
roteador (agente `auto`) deixa os candidatos desse provedor para o fim do nível: o simples com o Go sem cota vai direto
para `deepseek/deepseek-flash`, e o motivo da rota diz "cota esgotada em opencode-go". O teste da chave que volta a passar
tira o aviso; o `GET /api/roteador/condutancia` traz `sem_cota` e o `hoje` de cada contexto já sem o provedor esgotado.

**Limites dos planos, como o provedor diz** (`worker/vvbuilder_worker/limites.py`, `orchestrator/app/limites.py`; ideia
do t3code, MIT): o portão do worker lê os cabeçalhos de toda resposta dos provedores, então vale para qualquer CLI e
qualquer plano que informe o limite. A assinatura do Claude manda as janelas de 5 h e de 7 dias (uso e reset), o
ChatGPT no Codex manda a primária e a secundária, o OpenRouter manda o limite diário dos modelos grátis, e qualquer 429
traz a hora de volta pelo `Retry-After`, pelo `x-ratelimit-reset` ou pelo texto do corpo (o `retryDelay` do Gemini,
"reset after 2h3m"). O teste da chave soma o saldo da DeepSeek e o crédito do OpenRouter. As leituras vão no heartbeat
para a tabela `limites` e aparecem em **Uso e custo** e no `GET /api/limites`. Com elas: a cota registrada ganha a hora
em que volta (`cotas.volta`), a marca vale até ela em vez de `COTA_AVISO_H`, e a espera do passo vai até esse reset
(mais 15 minutos), mesmo além de `COTA_ESPERA_MAX_S`; e o roteador (`auto`) passa a vez, dentro do mesmo nível, ao
candidato de outro provedor quando uma janela do plano está acima de `limites.ALTO` (90%) ou recusando, sem descer de
nível por isso. Um 429 sem hora de volta ou que volta em menos de 10 minutos é o limite por minuto e não conta. Provedor
que não diz nada (a NVIDIA, a API da OpenAI fora do ChatGPT) fica como antes: a cota descoberta pela recusa.

**Parar todos os agentes** (painel, Regras; ou `POST /api/agents/pause {"paused": true}`, com `"client": "<cliente>"`
para um só) tira da fila e para na hora os passos de agente que estão rodando; os jobs ficam como **agentes parados**
(`paused`) e nenhum passo de agente sai enquanto o botão estiver ligado. Gates, entrega e deploy em andamento seguem.
Desligado (`{"paused": false}`), os jobs parados por ele continuam de onde estavam.

**Efeito por passo.** `GET /api/esteira/efeito-por-passo?dias=7&repo=` soma, por passo, as execuções, os tokens (entrada,
saída e leitura de cache, o mesmo recorte do relatório do SWE-bench) e o US$, e conta quanto do gasto mudou o rumo do
job (`eficiencia.py`): a revisão que não aprovou (achou o que corrigir), a correção cujos gates seguintes passaram, o code
cujos primeiros gates passaram. O resto é `tokens_sem_efeito`, o que custou sem mudar nada, e é por ele que os cortes
começam, medidos pelo juiz. "Sem efeito" quer dizer que não mudou o rumo, não que foi inútil: a revisão que aprova é o
seguro contra a entrega errada, e antes de cortá-la a conta é a fração dos jobs que ela aprovou e viraram entrega errada
(`errada.py`). Para fix e code a medida é direta. O piloto do SWE-bench (08/11) mostrou a esteira com 5 a 7 vezes os tokens do agente sozinho,
sem nenhuma correção e com o Revisor aprovando tudo.

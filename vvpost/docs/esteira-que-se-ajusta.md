## A esteira que se ajusta sozinha (observando por padrão)

Cada software pede uma esteira diferente: um tem gates pesados de CPU numa máquina pequena, outro erra sempre o mesmo
teste, outro gasta demais com um modelo que não precisa. A esteira aprende o que funciona para o trabalho que ela tem,
mirando três coisas ao mesmo tempo: **qualidade** (entregas certas), **custo** (por entrega) e **tempo** (até o fim).
Como numa fábrica (ou no Factorio): primeiro achar o gargalo, depois mexer no recurso certo, e só manter o que provou que
melhora.

São quatro camadas, cada uma num arquivo, e cada uma pode ser ligada sozinha:

```text
 medir                    decidir                      provar                         aplicar
 gargalos.py  ───────►    condutor.py   ───────►      autoajuste.py  ───────►         regras do painel
 onde o job espera,       qual regulador mexe         a mudança no benchmark:         (ou a recomendação para
 onde a máquina           no gargalo, aprendendo      treino e prova, sem perder      o worker e a operação)
 trabalha, retrabalho     com o efeito (Physarum)     nada (Self-Harness)
                                                       ▲
                          condutancia.py (o roteador)  │ autoajuste_proponente.py: o modelo lê as falhas
                          e o ajuste de CPUs do worker │ e escreve as propostas
                          apontam a direção ───────────┘
```

Duas ideias sustentam tudo:

- **Physarum** (o mofo que acha o menor caminho): o caminho que entrega bem engrossa, todo peso afina com o tempo, e uma
  parte pequena do tráfego sempre testa o caminho fraco. É a conta da condutância do roteador e do condutor (uma Beta com
  decaimento de 30 dias e 10% de exploração).
- **Self-Harness** (Zhang et al., [arXiv 2606.09498](https://arxiv.org/abs/2606.09498)): o modelo e o avaliador ficam
  fixos e só o "arreio" muda. As falhas viram grupos, o modelo propõe mudanças pequenas e diferentes, e uma mudança só
  fica se não perde acerto em nenhum dos dois grupos de casos do benchmark (treino e prova) e ganha em algum.

O regulador contínuo diz para onde ir; a regra de não regressão decide se vai. O painel mostra as três decisões ao vivo
(veja [A esteira ao vivo](operacao.md#a-esteira-ao-vivo)).

### Medir: os gargalos

`GET /api/esteira/gargalos?dias=7&repo=<nome>` (`orchestrator/app/gargalos.py`) só lê.

- **Por passo**, a partir de `tasks`:
  - **fila:** do pedido ao claim, com p50, p90 e horas somadas. O que ainda espera conta até agora.
  - **serviço:** do claim ao fim.
  - **paralelo:** o pico rodando ao mesmo tempo.
  - **ocupação:** o serviço sobre janela × paralelo.
  - **retrabalho:** a fração do serviço que foi correção ou gates de novo depois dela.
- **Gargalo:** o passo com mais horas de fila (onde o trabalho se acumula na entrada). Sem fila relevante, o que mais
  ocupa a máquina.
- **Por repositório:** qualidade (entregues sobre decididos), custo por entrega e o p50 do tempo até o fim.
- **Recomendações:** cruzam o gargalo com a carga das máquinas do heartbeat. Cada uma aponta um regulador:

| Situação | Regulador |
| --- | --- |
| Fila com a máquina folgada | `vagas`: mais vagas na faixa (`WORKER_LANES`) |
| Fila com a máquina cheia | `maquinas`: mais máquina, ou um passo mais leve na frente |
| Gates com ocupação de 80% ou mais | `cpus`: o ajuste de CPUs do sandbox no worker |
| Retrabalho de 30% ou mais | `autoajuste`: as regras da esteira |

### Decidir: o condutor

`orchestrator/app/condutor.py`, com `VVBUILDER_CONDUTOR` em `0`, `observar` (padrão do Compose) ou `aplicar`. A cada hora, para
cada repositório com trabalho na semana:

- **Perfil:** grava o retrato aprendido do repositório (`condutor_perfis`): o gargalo e, por passo, a fila, o serviço, a
  ocupação e o retrabalho, mais qualidade, custo e tempo. Ninguém escreve à mão que um repositório tem gates pesados com
  a máquina cheia.
- **Decisão:** uma por vez por repositório. Entre os reguladores que o mapa recomenda, escolhe o de maior condutância
  naquele repositório e passo; em 10% das vezes, o menos tentado.
- **Avaliação:** depois de `condutor.AVALIAR_H` (24 h), mede de novo o mesmo passo. O efeito é a melhora
  relativa da métrica do gargalo (a fila p90, o serviço p50 ou o retrabalho, conforme o regulador) menos 2 × a queda da
  qualidade. Com menos de 3 passos depois, espera até 3 × o prazo e então marca `sem_dado`.
- **Condutância:** sucesso 0,5 + efeito, Beta(1 + Σw·s, 1 + Σw·(1 − s)), meia-vida de 30 dias. O regulador que alivia
  aquele gargalo naquele repositório engrossa, o que não alivia afina, e nenhum some.
- **Ação (só no `aplicar`):** o autoajuste chama o Proponente com `validar`, se `VVBUILDER_CONDUTOR_AGENTE`
  (`cli:modelo`, ou `auto` para o roteador entrar) e `VVBUILDER_CONDUTOR_TETO_USD` estão definidos, o autoajuste está
  ligado e não há outro ciclo em validação. Vagas, máquinas e CPUs são do worker e da operação: ficam como recomendação,
  e o efeito delas também é medido.

`GET /api/esteira/condutor?repo=` mostra o modo, os perfis, as decisões e a condutância.

### Provar: o autoajuste

`orchestrator/app/autoajuste.py`, com `VVBUILDER_AUTOAJUSTE` em `0` (só as leituras), `observar` (padrão do Compose:
valida e grava a decisão) ou `aplicar` (também grava nas regras). Um ciclo nunca começa sozinho: o benchmark gasta, e quem cria é
um `POST` ou o condutor no `aplicar`, sempre com teto em dólar.

- **Fraquezas:** `GET /api/autoajuste/fraquezas?dias=30` agrupa os jobs de produção que falharam por assinatura exata:
  causa (`gates:<nomes>`, `revisor`, `humano`, `orcamento`, `passo`), estado (`primeira`, `persistente`, `regrediu`) e
  passo. Descreve a falha, não diz o que mudar.
- **Superfícies:** o que uma proposta pode mudar, uma por proposta.

| Superfície | Valor | Observação |
| --- | --- | --- |
| `mecanismos` | `{"mapa": false}` | os de `mecanismos.py` |
| `plano` | `sempre` ou `nunca` | o passo do Planner |
| `max_fixes` | 0 a 5 | as rodadas de correção |
| `roteador` | `{"simples": ["cli:modelo", ...]}` | a ordem dos candidatos de um nível; só num ciclo com o agente `auto` |
| `regras` | `[{"nome": "fixer forte", "quando": {"etapa": ["fix"], "rodada": 2}, "usar": ["codex:gpt-5"]}]` | regras do roteador ([Roteador](roteador.md)) que entram antes das de hoje, toda uma com nome (a de hoje com o mesmo nome sai); mudam um passo só sem mexer no nível inteiro; só com o agente `auto` |

- **Ciclo:** `POST /api/autoajuste/ciclos` com o agente, o teto e até 4 propostas, cada uma com a auditoria (`alvo`,
  `efeito`, `risco`). A que não muda nada ou repete outra é recusada na hora. O benchmark roda a base e cada proposta nos
  mesmos casos, com 2 repetições, e o teto se divide entre as rodadas. A rodada leva `mecanismos`, `plano`, `max_fixes` e
  `roteador` ou `regras` (estes só nos jobs do benchmark, por cima das regras do painel).
- **Divisão:** treino e prova fixos, um caso a cada três de cada nível na prova (hoje 6 e 3).
- **Regra:** aceita quando nenhum grupo perde acerto, algum ganha e nenhum ganha entrega errada (o PR errado que
  passaria). Ganhar no treino e perder na prova é recusado, mesmo com o total maior. Rodada com combinações faltando não
  decide.
- **Mescla:** as aceitas em chaves diferentes entram juntas; na mesma chave (o mesmo mecanismo, o mesmo nível do
  roteador, a regra com o mesmo nome), fica a de maior ganho.
- **Proponente:** `POST /api/autoajuste/propor` com o agente (o mesmo do ciclo, como no paper) cria um job de um passo de
  leitura (`autoajuste_proponente.py`). O prompt (`autoajuste_prompt.md`, fora de `prompts/` para não mudar a versão que
  o benchmark compara) traz as superfícies, as fraquezas, o histórico dos ciclos e, com o agente `auto`, as sugestões da
  condutância. As propostas inválidas ficam no job com o motivo; com `validar` e `teto_usd`, as válidas viram um ciclo.
- **Sugestões do roteador:** `GET /api/autoajuste/sugestoes` transforma a condutância que diverge da ordem de hoje (sem
  contar a troca só pelo prior) em propostas prontas: no Coder, `roteador` (a ordem do nível); no Planner, no Fixer e no
  Revisor, uma regra `condutancia <passo>/<nível>` só daquele passo e nível; e no passo que uma regra com nome escolheu,
  a mesma regra com o `usar` na nova ordem. A condutância mede essas regras no contexto `<passo>/regra:<nome>` (as de
  `usar` só com `cli:modelo`; grupo e dificuldade ficam de fora).

`GET /api/autoajuste` mostra o modo, a divisão e os ciclos com as propostas e a decisão de cada uma.

### Registrar: as decisões

Cada ponto em que a esteira escolhe alguma coisa grava a escolha em `decisoes` (`decisoes.py`). O registro guarda o
contexto (só números, categorias e nomes), as opções, o que a regra de hoje escolhe, o que a sombra escolheria e o que
foi feito. O fechamento (a cada 5 min, pelo líder) preenche o resultado e a recompensa quando o horizonte do ponto chega;
o que não fecha em 7 dias vira `sem_dado`.

O **aprendiz** (`aprendiz.py`) aprende com essa tabela, para qualquer ponto e sem regra de projeto. Cada opção tem uma Beta
com o que o projeto viu inteiro mais o que a frota viu, encolhido para no máximo 10 observações: o projeto novo parte da
frota, o com histórico decide pelo dele. A escolha é por Thompson sampling, e a probabilidade dela vai para a `propensao`
da decisão. Com isso, o valor do aprendiz e o da regra saem das decisões fechadas sem rodar nada (SNIPS, cada decisão
avaliada só com as anteriores). O ponto sem modelo próprio grava na sombra o que o aprendiz escolheria. No núcleo, o alvo
`aprendiz:<ponto>` sobe de sombra para guarda com 30 decisões fechadas (o aprendiz explora 10% delas), de guarda para
aplicado (ainda explorando 3%) quando o limite de baixo do valor dele (o valor menos 1,64 erro padrão) passa o da
regra com amostra efetiva de 30, e volta para sombra sozinho quando fica 3 pontos abaixo. O sorteio vem do job e do ponto,
para o replay reproduzir a escolha. O ponto entra pelo `aprendiz.decidir(ponto, regra, opcoes, ...)`. O ponto `caro` (errar custa um item parado ou um
job, como parar e dividir) nunca explora: a regra decide e o aprendiz só grava o que faria. O `repetir` entra assim, e os
trilhos (o mesmo estado, o dobro do teto) continuam fora do aprendiz. `GET /api/esteira/nucleo/aprendiz` mostra cada ponto.

O **catálogo dos alvos** (`alvos.py`) classifica cada constante numérica do orquestrador: engenharia (fica constante),
estimador (deveria ser um quantil de uma medida que já existe, sem exploração), decisão (o aprendiz, com a escada; a cara
nunca explora) e núcleo (hiperparâmetro do próprio aprendizado, que some no juiz único). A constante nova entra
classificada (as tabelas com números também, como o orçamento B e os priors do sintético), ou o `test_alvos` falha. `GET /api/esteira/nucleo/alvos` mostra os grupos e a medida de cada estimador e
decisão.

O **registro** (`registro.py`) guarda, por alvo e chave de contexto, as estatísticas suficientes com meia-vida de 30 dias
(peso, soma, soma dos quadrados e um histograma de 64 faixas em escala log, com o peso e a soma dos valores de cada
faixa), atualizadas a cada evento em vez de reler o
histórico. O decaimento é para a frente (o evento entra com peso 2^(idade desde 01/01/2026 / meia-vida) e a leitura
divide pelo de agora): a soma é um UPDATE atômico, e o evento fora de ordem conta igual. Cada execução de agente soma os turnos e os tokens não cacheados nas chaves agente|modelo|passo, agente|passo
e passo (os turnos também em agente|modelo|passo|pN, com a estimativa do Planner em potência de 2 como tamanho do plano).
`registro.quantil(alvo, chaves, q)` lê a célula mais específica com peso efetivo de 8 ou mais e devolve a média dos
valores da faixa em que o quantil cai (exata quando os valores são iguais). Com pouco peso, o quantil pedido vira
min(q, 1 − 1/peso): com 8 observações, um p99 seria o máximo da amostra, e o fator de quem chama cobre o resto. `python3 -m
app.registro` refaz a projeção do zero a partir de `agent_runs`.

Os **estimadores** (`estimadores.py`) põem o quantil ao lado do número de hoje, em sombra, sem mudar o comportamento:

| Estimador | Medida | Quantil | Número de hoje |
|---|---|---|---|
| Teto de turnos | turnos por agente, modelo, passo e tamanho do plano | p95 × 1,3 | regras, estimativa do plano e fator do `teto_turnos` |
| Tempo limite | duração do passo por repositório e passo | p99 × 1,5 | `STEP_TIMEOUT_S` |
| Orçamento B | preço do prompt (os blocos medidos, prefixo a 0,1) dos passos de jobs que passaram nos gates de primeira, por passo e nível | p75 | tabela `ORCAMENTO` do contexto |
| Limiares dos MCPs | partida e memória de todos os MCPs pela ponte | p75 | `PARTIDA_MIN_S` e `MEMORIA_MIN_MB` |

O despacho registra no job o teto de turnos e o tempo limite que o quantil daria. `GET /api/esteira/nucleo/estimadores`
mostra as células e, por estimador, o de hoje contra o quantil. A entrada não cacheada somada dos turnos do passo fica
noutro alvo, `entrada_passo`, para a conta de turnos × contexto. Quem troca um pelo outro é o juiz, num passo seguinte.

A **taxonomia dos turnos** (`turnos.py`) diz em que o agente gasta cada chamada de ferramenta, por passo, a partir dos
eventos que o registro já guarda: leitura de arquivo que o prompt já citava, outra leitura, busca, edição, verificação
(teste, build, lint), espera de comando longo, repetição da mesma chamada sem edição entre as duas e o resto. Ela aponta qual alavanca puxar
por tipo: leitura citada pede contexto melhor, repetição e espera pedem ferramenta, e muitos turnos pedem sessão nova.
Quando a espera passa de 5% das chamadas do passo, o passo marca `esperar` (a receita que troca a sondagem por uma
chamada que volta quando o comando termina). O sinal de progresso, em sombra, só no code e no fix (os passos que editam), é a cauda
de cada execução que bateu no teto de turnos: as chamadas depois da última edição, fora a verificação. Cauda longa é o que parar por falta de progresso pouparia; cauda
curta diz que o teto cortou um agente que ainda editava. `GET /api/esteira/turnos?repo=dono/r&dias=30` mostra o
relatório. Cada execução também soma no registro as chamadas de cada tipo (alvo `turno_tipo`) e, no code e no fix, a
cauda (alvo `cauda`), para o juiz ler sem varrer os eventos de novo. Nos gates, a duração de cada grupo de teste entra
em repositório|gates|grupo, a chave mais específica do tempo limite.

- **Por projeto:** cada decisão leva o projeto e o repo. A esteira aprende por projeto (o desafio do ACME não é o do
  DW3), e o resumo, o grafo e o terminal filtram por `projeto` ou `repo`.
- **Triagem da falha dos gates** (`triagem.py`, ponto `triagem`): dá nome à falha (infra, parado, tempo,
  não alcançado, revisor, código) pelos sinais que o worker já devolve. A mesma falha em 3 rodadas sugere replanejar, a
  não ser que tenha chegado nota nova do gerente. A sombra não muda o grafo.
- **Não repetir o mesmo estado** (`mesmo_estado.py`, ponto `repetir`): o item que para por tempo leva o hash do que
  importa (item, nota mais nova, itens já entregues, esteira, agente, modelo, boot do worker, erro sem números). Duas
  seguidas com o mesmo hash param o item na hora, e a auto-cura só o devolve quando algo mudou. O Retomar do projeto
  sempre devolve.
- **Contexto do passo** (`contexto/orcamento.py` e `contexto/compositor.py`, ponto `contexto`, D13, em sombra): os
  blocos do prompt (os de `contexto/blocos.py`) numa mochila por passo. O orçamento B(passo, nível) parte da tabela do
  plano (Coder simples 20K, média 40K, complexa 60K, máxima 80K tokens; o Fixer sobe 25 % por rodada até o fix do nível
  seguinte), em tokens não cacheados equivalentes: o bloco do prefixo custa um décimo. As regras, a issue, os gates e o
  que o passo precisa (o plano no Coder, as falhas no Fixer, o diff no Revisor) entram inteiros; o resto entra por
  utilidade sobre preço, em degraus de ¼, ½ e 1 para os blocos de tamanho variável (mapa, trechos, memória, parecidos,
  histórico), com ganho √x. A utilidade de um bloco num passo é a fração dos arquivos que ele cita e que o agente tocou,
  com meia-vida de 30 dias, encolhida para o prior com 5 pseudo-execuções. Cada execução de plan, code, fix e critique
  grava a decisão (regra `tudo`, sombra com os blocos que cortaria, como `mapa:50,memoria:0`) e a fecha na hora, porque
  o uso já está medido: tokens poupados, arquivos que faltariam (2.500 tokens cada) e a recompensa (saldo de hoje menos o
  da sombra, sobre o de hoje). O prompt de hoje continua saindo; `compositor.montar` com tudo inteiro devolve o mesmo
  prompt byte a byte, e é ele que a guarda liga depois. `GET /api/esteira/contexto` traz a sombra por passo, e o replay
  de contexto tem a política `orcamento`.
- **Protocolo entre os agentes** (`protocolo.py`, a mesma cópia no orquestrador e no worker): o pacote tipado de cada
  aresta, com vocabulário fechado em português e teto. Planner → Coder: objetivo, arquivos (com o papel e as linhas),
  até 7 passos com verbo do vocabulário (criar, mudar, remover, mover, testar, medir, documentar, configurar, conferir),
  critério, até 3 riscos e a dúvida em até 100 palavras, em 1.500 caracteres. Gates → Fixer: por gate que falhou, a
  classe, o arquivo e a linha, as últimas 20 linhas, a mensagem, a hipótese e o que já foi tentado, em 3.000 caracteres.
  `espera_voce`: a pergunta em até 100 palavras e 600 caracteres, com as opções fechadas. Em sombra: o Fixer dos gates
  leva o pacote no payload (o worker não lê; o prompt segue com as falhas em texto), o plano escrito é lido para o
  pacote, a pergunta do Planner ganha o pacote ao lado do texto (`result.question.pacote`), e o registro de cada
  execução mede os caracteres do texto e do pacote e se o pacote está no esquema (`agent_runs.data.protocolo`).
  `GET /api/esteira/protocolo` dá a taxa de `fora_do_esquema` por aresta e CLI (a fase 1 pede menos de 5 %), os
  tamanhos medianos, os esquemas e o vocabulário. Os esquemas estritos ficam em `esquemas.POR_ARESTA` no worker, para o
  `--json-schema` quando a fase 5 ligar o pacote entre CLIs.
- **Falha de gate pelo ambiente do worker** (`ambiente.py`): o grupo de teste que falha por uma capacidade que a máquina
  não tem (GPU, display, a coleta que não alcança) não vai para o Fixer. A falha conta como do ambiente quando todo gate
  que falhou é o de testes com grupos e cada grupo que falhou mostra a capacidade ausente na saída, ou passou em outro
  worker do mesmo repositório nos últimos 7 dias e já tinha falhado neste em outro job. A lacuna (worker, repositório,
  grupo) fica gravada por 7 dias: os gates do repositório não vão mais para essa máquina enquanto houver outra viva sem
  ela, e o job preso a ela muda no passo dos gates (a pasta volta do checkpoint). Os gates refazem na hora, em outra
  máquina (`gates-N-amb`), sem rodada do Fixer; se os mesmos grupos falham lá também, era o código: a lacuna sai e segue
  para o Fixer. Sem outra máquina viva, o resultado vai para o Fixer com o aviso no começo das falhas (conferir se o
  código depende de algo da máquina antes de mexer na lógica), as lacunas de outra máquina nos mesmos grupos saem (duas
  máquinas falhando no mesmo grupo é o código), e nenhuma lacuna é gravada: parar não entrega nada, e a "capacidade ausente" pode ser do código (no job 465 do DW3, o teste
  procurava o ICD do SwiftShader num caminho fixo do Chromium da imagem velha). O grupo que passa numa máquina tira a
  lacuna dela. Veio do job 429 do DW3, em que os testes de GPU falharam duas vezes na VM e o Fixer gastou as duas
  rodadas em código certo. `GET /api/ambiente/lacunas` lista as ativas, e `DELETE /api/ambiente/lacunas?worker=&repo=`
  as tira quando a causa era do código e já foi corrigida.
- **Braços do benchmark do orquestrador token-eficiente** (`contexto/bracos.py`): cada fase acrescenta o braço dela,
  um conjunto de mecanismos desligados por padrão (fase 2: `filtro_saida` e `ferramentas_evidencia`), e a campanha roda
  todos de uma vez com a base ao lado, nos mesmos casos e com os mesmos prompts. `POST /api/esteira/token-eficiente
  {"agentes": [{"agent": "claude"}], "teto_usd": 60}` cria uma rodada por braço (o teto se divide igual entre elas;
  `"bracos": ["filtro_saida", "tudo"]` escolhe quais, e `tudo` liga todos juntos). `GET /api/esteira/token-eficiente`
  lista os braços e, por campanha, cada braço contra a base: acerto, correções, custo e tokens por acerto e tempo, com a
  variação relativa e se o braço ganhou. Nada roda sem o POST.
- **Replay** (`decisoes_replay.py`, casos em `replay/casos-<projeto>.json`): as políticas contra decisões reais, em
  segundos e sem gasto. É o primeiro degrau antes de uma política sair da sombra. `cd orchestrator && python3 -m
  app.decisoes_replay` mostra a tabela. Nos 6 casos de triagem do DW3, a regra acerta 2 e a sombra acerta 4 (mais uma
  parcial).
- **Benchmark sintético** (`sintetico.py`, tipos em `sintetico_tipos.py`): o degrau entre o replay e o benchmark com
  LLM. Um gerador cria tarefas com a verdade conhecida, de 12 tipos de demanda que nasceram dos casos do DW3 e do
  operador (bug pequeno, feature média, exige medir antes, infra instável, teste fora do critério, divisível, gates
  pesados, visual, desbloqueador, grande no meio dos pequenos, Fixer em loop, modelo errado para o passo), e um autômato
  leva cada tarefa do plano à entrega com a receita da esteira e uma política de decisão. A sorte é
  `ε = U(blake2b(semente, tarefa, passo, tentativa))`: a mesma semente dá o mesmo resultado em qualquer máquina e duas
  políticas veem a mesma sorte no mesmo passo, então a comparação é pareada. Três réguas: `regra` (o que a esteira fazia
  no DW3), `sombra` (o que o plano propõe: na triagem, o `triagem.classificar` de verdade sobre um resultado de gates
  sintético, então o mesmo código decide no simulador e na esteira; a divisão que lê a nota; barato no Coder e forte no
  Revisor; visão vazia como erro; a curva de núcleos) e `oraculo` (lê a verdade: o teto). Por tarefa, o valor é a moeda
  do plano (`1[acertou] − US$/2,50 − horas/4 − 3·1[entrega errada]`); por decisão, a nota do replay. A saída diz
  **quanto** cada política vale por tipo de tarefa e **onde** erra (acerto e perda por ponto de decisão, e a distância
  ao oráculo). `cd orchestrator && python3 -m app.sintetico` roda as três misturas de referência (`dw3`, `operador`,
  `uniforme`) em menos de um segundo; `--mistura`, `--tarefas`, `--sementes` e `--json`. Os 12 casos de decisão do
  replay são teste do gerador (cada um é uma tarefa do tipo dele no mesmo estado, com a mesma ação certa), e a esteira
  de hoje na mistura `dw3` reproduz a ordem de grandeza do DW3 (gasto em fix, rodadas, gates). Na primeira rodada, a
  sombra ganha da regra no DW3 (+0,5 por tarefa; o oráculo, +2,3) e empata no operador: a distância ao oráculo está
  quase toda na triagem dos tipos que exigem medir antes, que é o `falta_medir` da fase 3 da esteira que decide sozinha.
- **O núcleo no sintético** (`sintetico_nucleo.py`): réguas que aprendem tarefa a tarefa com o código do aprendiz de
  produção (`aprendiz.escolher` no degrau aplicado, sobre `beta_hierarquico` com o ponto na frota e o contexto
  observável por baixo, e a raiz no prior da regra). `nucleo` recebe a nota de cada decisão (o teto); `nucleo_job`, o V
  da tarefa; `nucleo_imediata`, o custo do trecho seguinte e a entrega na última decisão; as `nucleo_prod*` deixam
  triagem e dividir na regra, como em produção, e valem como regressão. Leituras de 07/11 (300 × 3): a recompensa do job
  sem custo fazia o aprendiz escolher a opção cara, e com o V a perda no operador cai de −0,29 para −0,06 (no dw3,
  +0,52 sobre a regra); com a triagem livre, o V ensina a desistir cedo das tarefas difíceis (acerto de 48 % no dw3),
  uma pergunta sobre os λ da moeda, não um defeito do aprendiz (o Victor decidiu: o peso da entrega vira alvo por tipo
  e repositório). A imediata tem a forma da do D14 (os gates seguintes à decisão passaram, menos o custo do trecho;
  `gates_seguintes` em cada decisão do sintético): sem restrição, ela fica entre a nota e o V (dw3 −0,42 com 80 % de
  acerto, contra −0,25 e 48 % do V); com triagem e dividir na regra, ainda abaixo da do job (−2,25 contra −1,96).
  A `mista` adianta a imediata e a troca pelo V do job quando ele fecha (`ATRASO_JOB` = 20 tarefas depois); contra o
  V atrasado, com os pontos caros na regra, ela ganha no dw3 (−2,01 contra −2,16) e empata no operador e no uniforme
  (−0,06 e −1,09 contra −0,06 e −1,05): ainda não é o desenho provado para a recompensa dos pontos de decisão.
- **A escada no sintético** (`sintetico_escada.py`): o aprendiz começa na guarda (ele decide 10 % das tarefas, por
  hash da tarefa, todos os pontos do mesmo lado; nas outras decide o plano, a política `sombra`) e o juiz, a cada 25
  tarefas, o sobe ou o desce. O juiz vê só o que a produção vê (`observavel`, a forma de `condutancia.resultado`:
  entregue de primeira 1, com correção 0,5, não entregue 0; a entrega errada conta como entregue). Duas escadas:
  a binária (guarda e aplicado, `juiz.julgar` de produção) e a de ε (guarda, 25 %, 50 % e aplicado; sobe um degrau
  com P(não pior) > 0,5, desce com P(pior) ≥ 0,9), esta no observável e no V do job (a normal com a variância
  agrupada, `juiz.p_nao_pior_normal`, com o observável de trava). Com os pontos caros na regra, 600 tarefas × 3
  sementes, a diferença para a `sombra`, que é o lado sem da escada:

  | mistura | binária | ε no observável | ε no V | aprendiz direto no aplicado |
  |---|---|---|---|---|
  | dw3 | −0,03 (12 %) | −0,10 (62 %) | −0,06 (26 %) | −0,27 |
  | operador | −0,02 (9 %) | −0,08 (56 %) | −0,04 (29 %) | −0,13 |
  | uniforme | −0,01 (9 %) | −0,14 (68 %) | −0,05 (26 %) | −0,16 |

  (entre parênteses, a fração das tarefas em que o aprendiz decidiu). No sintético o aprendiz não ganha do plano em
  nenhuma mistura: quanto mais ele decide, pior. O ganho da escada sobre a `regra` (+0,63 no dw3) é todo do plano, que
  é o lado sem. A binária é a que menos perde porque quase nunca sobe (uma vez, no dw3, na tarefa 550). A de ε no
  observável sobe sem ver a perda, que é custo (dw3, uniforme) e entrega errada (operador), e o observável não vê
  nenhum dos dois: a trava do observável não protege disso. A de ε no V desce várias vezes e perde a metade, mas o V
  aqui chega na hora (em produção ele atrasa). Fica a binária; a de ε não entra em produção enquanto o aprendiz não
  ganhar do plano no sintético. O que falta é o aprendiz (a recompensa e a célula), não a escada.
  `python3 -m app.sintetico_nucleo --mistura dw3 --tarefas 600`.
- **O peso da entrega contra o "parar cedo"** (`sintetico_peso.py`): o aprendiz com a triagem livre ganha do plano
  porque desiste cedo. A varredura multiplica o peso de todo nível (entrega.py) por 0,5 a 8 e mede, contra a
  `sombra`, o V naquele peso e o abandono indevido (a fração das tarefas que o oráculo entrega certo e a política não
  entrega, o que vira retrabalho humano). 600 tarefas × 3 sementes, o aprendiz só na triagem com o V atrasado:

  | mistura | 0,5× | 1× | 2× | 4× | 8× |
  |---|---|---|---|---|---|
  | dw3 | +1,91 (69 %) | +1,72 (47 %) | +1,60 (35 %) | +1,70 (28 %) | +1,91 (26 %) |
  | operador | +0,29 (44 %) | +0,12 (36 %) | −0,13 (24 %) | −0,47 (19 %) | −0,72 (12 %) |
  | uniforme | +0,88 (53 %) | +0,59 (41 %) | +0,37 (27 %) | +0,18 (21 %) | −0,01 (17 %) |

  (o ganho de V sobre a sombra e, entre parênteses, o abandono indevido; o da sombra é 19 % no dw3, 0 no operador e
  8 % no uniforme). Em nenhum peso o aprendiz ganha do plano com abandono indevido de até 10 %: o que ele aprende é
  parar, não a triagem do oráculo, que entrega 96 % e fica muito acima dele no dw3 (+4,9 sobre a sombra a 8×, contra
  +1,9). Subir o peso reduz o abandono devagar e, no operador, já a 2× o aprendiz perde do plano. A triagem segue na
  regra; o teto do dw3 pede um plano com mais contexto (a nota do Fixer, o progresso dos turnos) antes de um bandit.
  `python3 -m app.sintetico_peso --mistura dw3`.
- **A vizinhança no sintético** (`sintetico_vizinhanca.py`, seção 4.4 da revisão do núcleo), em sombra: a posterior de
  cada decisão pelos K = 20 jobs mais parecidos (kernel exp((cos − 1) / TAU) sobre um vetor da tarefa com o tipo e a
  dificuldade escondidos mais ruído), com a célula encolhida a `FROTA_MAX` como prior, contra a posterior pela célula,
  medidas pelo log-loss da recompensa da decisão antes de aprender com a tarefa. No dw3, no operador e no uniforme a
  vizinhança ganha menos de 0,1 % com o texto realista (ruído 0,3) e menos de 1 % mesmo com o tipo e a dificuldade
  exatos: no sintético, o que decide a recompensa de uma decisão é a sorte da tarefa e o estado observável do ponto, que
  a célula já tem. Não entra como célula por enquanto; a medida no replay de produção (com o embedding da issue) é o
  próximo passo, se o texto lá carregar mais do que o tipo carrega aqui. `python3 -m app.sintetico_vizinhanca --mistura dw3`.
- **A entrega vale tudo** (`entrega.py`, decisão do Victor, 07/11): custo e tempo nunca compram a desistência. A
  tarefa que demora pede diagnóstico (quebrar mais a tarefa, a ferramenta que falta, a infra com defeito), não parada;
  só quando entregar é impossível de verdade o custo inteiro conta como perda. A moeda é lexicográfica: `chave`
  ordena errada < não entregue < entregue e só depois o custo; o escalar (`valor`, para a Beta do aprendiz e a
  condutância) dá à entrega `PESO` = 10, acima do custo de um job plausível (US$ 25 ou 40 h da esteira), e
  `normalizado` divide por ele. Esse 10 é o piso: a cada volta do núcleo, o peso vivo passa a max(o peso de antes, 10,
  3 × o p99 do custo dos jobs dos últimos 30 dias, com 20 ou mais), para o escalar seguir a ordem da chave quando os jobs
  encarecem. É uma catraca (só sobe; baixar é decisão da pessoa) e fica em `settings`, lido por todas as réplicas e
  depois do restart. O job
  com custo acima do peso de então ("fora do regime": ali o escalar preferia desistir) é acusado no log do painel
  (fonte `entrega`). `GET /api/esteira/entrega` mostra o peso vivo, o p99 e os jobs fora do regime. A errada segue em 3
  entregas. As horas por repositório e nível saíram (a pergunta "quantas
  horas vale uma entrega" deixou de existir). No sintético, com essa moeda e sem a opção de parar (só o teto de rodadas
  para), o aprendiz na triagem com o V atrasado, 600 tarefas × 3 sementes, contra a `sombra`:

  | mistura | entregou (sombra → aprendiz) | abandono indevido | V |
  |---|---|---|---|
  | dw3 | 78 % → 91 % | 19 % → 5 % | +2,21 |
  | operador | 98 % → 98 % | 0 → 0 | −0,05 |
  | uniforme | 89 % → 94 % | 8 % → 2 % | +0,80 |

  Com a mesma moeda e a opção de parar, ele ainda desiste (dw3: 73 %, abandono 24 %). Sem poder parar, ele aprende a
  triagem (medir, replanejar, corrigir a infra) e chega perto do oráculo (96 %). `python3 -m app.sintetico_peso
  --mistura dw3` (a linha `lex`).

  Em produção, o aprendiz decide a triagem pela escada (`triagem.decidir`, alvo `aprendiz:triagem`): sem a opção de
  parar, partindo do que a esteira faz hoje (o classificador quando `decisao:triagem` age, senão o fix), e com a
  recompensa de `decisoes.resultado_triagem` (os gates seguintes passaram; sem eles, a entrega do job). O
  classificador segue gravado como a sombra (`escolha_modelo`), e o que o aprendiz escolheria vai para
  `contexto.aprendiz`. No sintético, com a escada de produção (o aprendiz começa na guarda, e o juiz o sobe), 600 × 3:

  | mistura | entregou (sombra → escada) | abandono indevido | o juiz |
  |---|---|---|---|
  | dw3 | 79 % → 85 % | 18 % → 12 % | sobe ao aplicado em 2 de 3 sementes (tarefa 125 a 275) |
  | operador | 98 % → 98 % | 0 → 0 | fica na guarda |
  | uniforme | 89 % → 89 % | 7 % → 7 % | fica na guarda |

  A recompensa dos gates seguintes e o V do job atrasado dão o mesmo resultado (as linhas `escada_sem_parar_gates` e
  `escada_sem_parar_job`). A distância até o aprendiz direto no aplicado (91 % no dw3, 94 % no uniforme) é o tempo na
  guarda: o juiz pede prova, e no uniforme o ganho é pequeno demais para ela chegar em 600 tarefas.

  Em produção o ponto ficou na guarda (`aprendiz.SO_GUARDA`) até o sintético validar a subida pelo critério de
  produção, o SNIPS do aprendiz, e não pelo juiz. O `sintetico_snips.py` faz isso com as peças de produção (o
  `aprendiz.escolher` com a propensão gravada, a recompensa de `resultado_triagem`, o `avaliar` e o `decidir_degrau` a
  cada 25 tarefas), a escada contra a guarda fixa nas mesmas tarefas, 600 × 5:

  | mistura | regra | degrau final | entregou (guarda → escada) |
  |---|---|---|---|
  | dw3 | fix | aplicado em 5 de 5 | 77,5 % → 86,2 % |
  | operador | fix | aplicado em 1, guarda ou sombra nas outras | 97,4 % → 97,4 % |
  | uniforme | fix | aplicado em 2 | 88,8 % → 89,6 % |
  | dw3 | o classificador | aplicado em 5 de 5 | 84,2 % → 88,5 % |
  | operador | o classificador | guarda ou sombra | 97,4 % → 97,4 % |
  | uniforme | o classificador | aplicado em 2 | 91,6 % → 91,5 % |

  Nenhuma mistura entrega menos, e a triagem saiu do `SO_GUARDA` (08/11). A rodada mostrou um defeito da escada: o
  ponto que voltou sozinho para a sombra subia de novo à guarda no tick seguinte (as fechadas já passavam de
  `MIN_FECHADAS`), e voltava no outro (26 idas e vindas em 600 tarefas no operador). Agora ele fica na sombra enquanto a
  avaliação disser que é pior (`aprendiz.decidir_degrau`). A saída da sombra é pelo tempo, não pela avaliação: na
  sombra a regra decide e o SNIPS não ganha dado novo das outras opções, então o "pior" só muda quando a janela
  (`aprendiz.DIAS`) renova e a exploração velha sai. Quem mexer no aprendiz ou na recompensa da triagem roda
  `python3 -m app.sintetico_snips` como roda os testes: o veredito (nenhuma mistura entregando mais de 0,5 ponto a
  menos que a guarda) é o critério registrado. Na
  primeira semana, a lente de decisões mostra a fração explorada e a recompensa por opção. Dívida, junto do sinal da
  errada: na última rodada antes do teto, "os gates seguintes passaram" dá 0 mesmo quando o diagnóstico do teto leva o
  job a entregar depois; o V do job atrasado corrige, e no sintético as duas recompensas empatam.
- **O teto de rodadas vira diagnóstico** (`teto.py`): os gates que ainda falham depois de `max_fixes` correções não
  param mais o job. Depois da divisão (que segue primeiro), o job ganha `RODADAS` = 2 correções e o próximo fix espera a
  nota do gerente (`espera_nota.py`: o job fica "paused" e diz por quê), com a causa que a triagem já lê (infra, agente
  parado, tempo, evidência não alcançada, Revisor, código). A nota manda dividir, corrigir a infra, apontar a
  ferramenta que falta, mudar o critério ou declarar a tarefa impossível (cancelar o job). Sem nota em
  `espera_nota.PRAZO_S` = 20 min, entra a nota que a própria esteira escreve pela causa (`teto.AUTO`: medir o tempo de
  cada teste e cortar, paralelizar ou dividir; trocar de abordagem; achar a ferramenta ou o dado que falta; responder
  ao Revisor com evidência; ou entregar a menor parte que passa), e o job anda: o 471 do DW3 ficou parado das 04:45 até
  a tarde (08/11) esperando uma nota que ninguém escreveu.
  A nota automática é a hipótese da esteira, não do gerente: no log do job ela aparece com o autor "esteira (sem
  resposta em 20 min)", e é por ela que o Fixer andou sem o gerente. A nota que uma pessoa escrever depois vale a partir
  da rodada seguinte.
  Depois de `DIAGNOSTICOS_MAX` = 3 diagnósticos sem entrega, o job para com a conta deles. A sombra da triagem nunca
  sugere parar. Nos pontos baratos (modelo, recursos, revisão) o aprendiz não explora em produção: só a triagem e o
  "repetir" do projeto (este na regra, `caro`) passam pelo `aprendiz.decidir`; o aprendiz da triagem sem "parar" sobe
  pela escada binária quando a produção tiver as decisões fechadas. O job que a própria esteira cria (benchmark,
  autoajuste, análise de log) para como antes, porque ninguém escreve a nota dele, e o mesmo teto reavaliado ao retomar
  do checkpoint não diagnostica duas vezes. O sintético segue a regra nova (`sintetico.TETO_EXTRA` = `RODADAS` ×
  `DIAGNOSTICOS_MAX`): no dw3, a sombra que diagnostica entrega 79,5 % contra 65,7 % da regra antiga; no V de antes
  (entrega = 1) as rodadas a mais custam mais do que entregam, e na moeda lexicográfica ganham.
- **O catálogo de receitas** (`sintetico_receitas.py`, D11): 12 formas da esteira montadas só com o que já existe (sem
  plano, mapa do fluxo, evidência antes do gate, Revisor junto, compactar, bloqueante verificado, fixes curtos, dividir
  cedo, 4 núcleos, as combinações), cada uma rodada nas mesmas tarefas. A tabela receita × tipo mostra o valor e a
  poda do Self-Harness: uma receita só é candidata se não perde da de hoje em valor **nem em acerto** em nenhum tipo e
  ganha em algum (sem a qualidade, "desistir cedo" ganharia: a moeda não cobra o item que volta para uma pessoa). Saem
  o mapa por tipo (a receita que D11 aplicaria se soubesse o tipo), a receita única entre as candidatas e o ganho de
  escolher por tipo; entre misturas, a receita robusta (menor arrependimento máximo) e a mistura adversária.
  `python3 -m app.sintetico_receitas [--politica] [--mistura]`. No DW3, `compactar` é a única receita que não regride
  em nada; `mapa_fluxo` e `medir_e_evidencia` zeram a perda de quem exige medir antes, mas custam um passo a quem não
  precisa (Z4, Z7): é por isso que a forma da esteira tem de ser por tipo (+0,86 por tarefa no DW3 ao escolher por tipo).
  Três receitas vêm dos aprendizados do Claude Code (14/12), com priors até o braço real: `gate_no_turno` (W2, o
  mecanismo `gate_stop`: a falha dos testes ligados corrigida no turno do Coder), `plano_no_coder` (W6: na tarefa fácil e
  média, o plano na sessão do Coder, no modelo dele, sem a passagem) e `fixer_com_conselheiro` (W7: o Fixer barato
  consulta um modelo forte a cada rodada, o advisor). Com os priors de 14/12, na mistura `dw3` o `gate_no_turno` ganha
  0,11 por tarefa e perde no Z5, o `plano_no_coder` empata (+0,04, sem regressão) e o conselheiro perde (−0,43: a consulta
  custa mais do que o acerto a mais paga); na `uniforme`, o `gate_no_turno` é a melhor receita isolada (+0,21).
- **Os trajetos** (`sintetico_trajetos.py`): a forma da esteira (as receitas) e o que cada passo recebe (os mecanismos
  do orquestrador token-eficiente) como uma escolha só, porque uma esteira mal montada gasta mais token que qualquer
  prompt inchado. Cada trajeto vem de um padrão publicado, com a fonte: contexto mínimo (as sete leis do token),
  Agentless (localizar e reparar sem laço longo), plano com índice (Plan-and-Solve), verificar no laço (SWE-agent,
  CodeAct), reflexão curta (Reflexion), revisor como portão (MetaGPT, ChatDev), dividir quando precisa (ADaPT), medir
  antes e tudo junto. O efeito de cada mecanismo nos tokens do passo (fator no prefixo, na leitura e nos turnos) tem a
  origem dita: um prior conservador com a fonte, ou o medido no registro (`calibrado=1`: o poupado do D13 em sombra, o
  corte do filtro de saída, os arquivos novos do replay do índice). O ranking é o das receitas, com tokens: a poda por
  não regressão, a melhor por tipo e a única para tudo. Os candidatos viram braços da campanha (`"bracos":
  ["trajeto:contexto_minimo"]`), só com o que a rodada sabe ligar. No DW3 com os priores, `contexto_minimo`,
  `reflexao_curta` e `dividir_quando_precisa` passam na poda, e escolher por tipo vale +1,1 por tarefa sobre a única.
  `GET /api/esteira/trajetos?mistura=dw3`; `python3 -m app.sintetico_trajetos --mistura dw3`.
- **A condutância dos trajetos** (`condutancia_trajetos.py`, em sombra): por projeto e nível (simples, média, complexa,
  máxima), que trajeto a rede engrossaria. O prior é o V do sintético naquele nível (vale 3 observações); por cima, as
  rodadas da campanha com braço `trajeto:<nome>` ou `base` e os jobs de produção, cada um no trajeto que seguiu de fato
  (plano e mecanismos do passo code). Toda observação está na moeda única (entrega − US$/2,5 − horas/4 − 3·errada) e
  afina com meia-vida de 30 dias. Diz qual escolheria e qual receberia o fio de exploração (o de menos peso); não muda
  job nenhum, e os tetos do painel valem por cima. `GET /api/esteira/trajetos/condutancia?repo=dono/r`.
- **A forja** (`forja.py`, em sombra): que ferramenta nova, ou que forma nova de uma ferramenta, daria mais na moeda
  única. Cada chamada do registro vira uma assinatura (a ferramenta e, nos comandos, o programa e o subcomando) com o
  que custou: o turno e a saída em tokens, o tempo e, pela série do passo que o worker grava em `medida.serie` (CPU,
  memória, disco gravado e a GPU da máquina a cada 20 s), CPU·s, pico de memória, disco e GPU·s da janela da chamada.
  Para cada assinatura cara, compara as formas em que ela cabe: script antes do agente, cache pelo estado da árvore,
  serviço de vida longa compartilhado, lote para chamadas simultâneas, incremental, resumo da saída e macro para a
  sequência que se repete. Cada forma tem uma fração de ganho com fonte (prior até o braço da forma forjada medir) e o
  ganho sai no mês em V e em capacidade (CPU·h, GB·h de RAM, GB de disco, GPU·h). Scripts antes de MCPs: as formas
  que o agente chama no passo (serviço e macro) viram MCP, e o ganho delas é líquido do catálogo (o esquema da
  ferramenta nova, pela mediana dos MCPs medidos, × os turnos medianos do passo × as execuções no mês, ao preço do
  token cacheado); a forma MCP diz também se cabe no teto de catálogo do passo, o p90 do que os passos que passaram
  de primeira carregaram (estimador `catalogo`); a que não cabe fica barrada e a próxima forma vence. O turno poupado
  e o catálogo estão na mesma base: o contexto relido ao preço do cache, só o que é novo ao preço cheio. Não forja
  nada: cada ferramenta forjada será um alvo do juiz, que olha a entrega antes da economia (a economia estimada só
  ordena as propostas).
  `GET /api/esteira/forja?repo=dono/r&dias=30`.
- **O núcleo de autoeficiência** (`nucleo.py`): sobe cada decisão sozinho pela escada, sem esperar ninguém. Quando o braço
  de um mecanismo vence a base numa campanha (ao menos 6 combinações válidas de cada lado, acerto e correções sem piorar
  além do ruído, menos tokens ou menos custo por acerto), o mecanismo passa para guarda e liga nos jobs. Em guarda, o
  núcleo compara o acerto dos jobs com ele contra o dos de antes: caiu mais de 10 pontos, volta sozinho para sombra; 30
  jobs sem regressão, fica aplicado. As regras do painel e do repositório valem por cima, e `VVBUILDER_NUCLEO=sombra`
  faz o núcleo só dizer o que faria. A meta é zero intervenção; os cartões existem para entender e corrigir o rumo:
  `GET /api/esteira/nucleo?repo=` dá um cartão por decisão (mecanismos, trajeto de cada nível, propostas da forja,
  lacunas de ambiente) com o degrau, o número e a fonte, e `POST /api/esteira/nucleo/pedidos` registra um pedido no
  cartão (recusar, reativar, ajustar o degrau ou texto livre, que fica aberto até a resposta por
  `PATCH /api/esteira/nucleo/pedidos/{id}`). O alvo recusado nunca sobe sozinho de novo. No painel, os cartões são a
  tabela **Alvos do núcleo**, embaixo do grafo da página Esteira com a lente núcleo, com o que pede atenção no título e dos alvos
  do repositório do projeto filtrado (sem projeto, todos; os trajetos são por repositório): uma linha por alvo (os cartões e os estimadores), com o
  degrau e desde quando, o número que sustenta (hoje × quantil no estimador), o juiz (P(não pior), tiques limpos,
  contradições), o próximo passo provável e os botões Recusar, Reativar, Ajustar e Pedir, que abrem o pedido na própria
  linha. A tabela abre pelo que pede uma pessoa (contradição do juiz, pedido aberto, alvo que voltou, pelo degrau anterior
  do cartão, `anterior`, guarda) e esconde
  os estimadores sem amostra até a pessoa pedir; filtra por tipo e degrau. As abas Sessão, Aprendiz, Forja, Entrega e
  Tique, embaixo dela, leem as rotas delas só quando abertas.
- **O juiz único** (`juiz.py`), em sombra ao lado de cada guarda (mecanismos, esteira, decisões e trem de merge): um
  teste sequencial bayesiano no lugar dos limiares fixos. Cada lado é uma Beta sobre o resultado do job; o juiz sobe
  quando P(com ≥ sem − 5 pontos) ≥ 0,95 e desce quando P(com < sem − 5 pontos) ≥ 0,90, com ao menos 8 jobs de cada
  lado. Um efeito grande fecha com 10 jobs; com acerto igual dos dois lados, aplicar pede uns 60 (a guarda de hoje
  aplica com 30). O veredito é lexicográfico, como a moeda: antes do resultado, o mesmo teste na entrega binária (o
  job entregou, com ou sem consertos). O alvo que perde entregas volta por mais barato que seja, o que ganha entregas
  sobe por mais consertos que custe, e só com a entrega empatada o resultado (que carrega o custo dos consertos)
  decide; e o resultado não sobe um alvo cuja entrega é mais provavelmente pior (`ENTREGA_DUVIDA`). É uma trava de
  segurança, não um ganho mensurável hoje: no sintético (dw3, operador e uniforme) os vereditos saem iguais aos do
  juiz anterior, e o teste da entrega nunca dispara. A potência medida: entrega de 60 % contra 80 % fecha com 32 jobs
  de cada lado; 70 % contra 80 % pede 212. O juiz vê a entrega e o sinal da entrega errada que a
  produção dá (`errada.py`): o push na branch padrão que reverte o PR do job (pelo número: "Reverts dono/repo#N",
  o "(#N)" do título do squash, ou o PR do commit de "This reverts commit <sha>", perguntado ao GitHub; pelo título
  só quando um único job entregue do repo o tem, porque as tentativas do mesmo item repetem o título), a issue do job
  reaberta por uma pessoa, ou o gerente (`POST /api/jobs/{id}/errada` com o motivo; o `DELETE` desfaz). O job marcado
  vale 0 em `condutancia.resultado`, como o que não entregou, e sai do acerto do painel; a marca não muda a data do
  job (o `updated_at`), para o juiz não o tomar como contemporâneo. A errada que ninguém marcou ainda conta como
  entregue. A triagem cujos gates seguintes falharam no teto (`teto_iteracoes`) espera o job: 0,5 se ele entregou
  depois do diagnóstico, 0 se não. Enquanto um mecanismo está em guarda, 10% dos jobs (3% em aplicado) rodam sem ele, escolhidos por
  hash do job: o juiz compara com os jobs da mesma época, e os de antes só entram como prior. Os dois lados do juiz só
  contam jobs que chegaram ao code: o job que a regra do repositório desligou ou que morreu antes não entra. A guarda de
  hoje continua decidindo; `GET /api/esteira/nucleo/juiz` mostra, por alvo, os dois vereditos e separa contradição (um
  aplicar, o outro voltar) de atraso (a guarda decidiu e o juiz ainda espera jobs). O juiz passa a decidir com zero
  contradições em 30 voltas seguidas de cada alvo, e só conta como limpa a volta em que o juiz deu veredito (a volta
  em que ele ainda espera jobs não avança a contagem).
- **O aprendiz hierárquico** (`aprendiz.beta_hierarquico` e `normal_hierarquico`, migração em `aprendiz_migracao.py`):
  as contas parciais (o modelo de cada passo e nível na condutância, o trajeto por repositório e o MCP ocioso por
  repositório) passam a ter uma conta só, em que a célula de baixo começa na de cima (a frota) encolhida a 10 jobs de
  peso: sem dado próprio, decide como a frota com pouca confiança; com dado próprio, diverge. Em sombra: a conta antiga
  continua decidindo, e `GET /api/esteira/nucleo/aprendiz/migracao` refaz as últimas 300 decisões de cada peça, cada
  uma na criação do job e só com os jobs que já tinham terminado, e mostra em quantas a conta nova escolheria o mesmo e as divergências. A peça
  troca de conta quando a concordância passa de 95%. No MCP, a conta nova leva junto o custo do catálogo por execução
  (a fração ociosa × os tokens do catálogo), que é o que o MCP ocioso gasta.
- **Retomar a sessão do Fixer ou começar nova** (`sessao.py`, D14), em sombra: hoje o mecanismo compactar decide (retoma
  enquanto o contexto couber no limite e o modelo não mudar). Do fix-2 em diante, o aprendiz hierárquico escolhe ao
  lado, pela recompensa imediata da rodada: os gates seguintes passaram (70%) e o que ela leu pelo preço, com as
  continuações (30%, zera em 1 M de tokens de entrada; o cache lido vale um décimo, para não punir o retomar). As células são a frota dos Fixers, a classe da falha (gates, Revisor ou o pedido de uma
  pessoa) com a faixa da rodada, e o repositório por cima. `GET /api/esteira/nucleo/sessao` mostra o replay (cada rodada
  refeita na criação do passo, só com as rodadas cujos gates já tinham terminado), a recompensa média de cada lado e o
  que a sombra gravou. Hoje a sessão nova só acontece quando o compactar disparou ou o modelo trocou, isto é, com a
  sessão já grande e falhando: o aprendiz aprende "nova é pior" por seleção, não por efeito. Por isso a concordância do
  replay não promove este alvo. O D14 só sobe para guarda com um ε próprio (uma fração das rodadas fix-2 em diante
  começa sessão nova à força, por hash do job) e com o tamanho do contexto da sessão como contexto da célula.
- **Um laço só** (`tique.py`): as nove tarefas de fundo do líder (adoção dos jobs, saídas, decisões, condutor,
  projetos, autoajuste, vigia, benchmark e núcleo) saem das threads com o próprio intervalo para uma fila de prazos
  única, com quatro executores e a regra de nunca rodar a mesma tarefa duas vezes ao mesmo tempo: a lenta não atrasa
  a adoção. As decisões fecham por evento: o passo que terminou (o aviso `vvb_task`) antecipa a volta delas para 5 s,
  em vez de esperar a varredura de 5 min. `GET /api/esteira/nucleo/tique` mostra cada tarefa com a cadência, a próxima
  volta e as falhas, e a trilha do que rodou, em ordem.
- **A esteira nova de cada projeto pelo núcleo** (`nucleo_esteira.py`): as 22 mudanças do estudo do DW3 deixam de
  depender de alguém ligar cada uma no projeto. O alvo é `esteira:<mudança>@<projeto>`. Sobe para guarda a mudança com
  receita no benchmark sintético que, na mistura do projeto (`projetos.mistura`, padrão `dw3`), não perde valor nem
  acerto em nenhum tipo e ganha em algum; e a operacional (vigia, ficha, auto-cura, reserva pela estimativa, regulador),
  que não mexe no código e sobe pelo número de mensagens do dono que evitaria. A delegação fica com o dono, e o que põe
  uma pessoa no caminho fica em sombra. O catálogo do sintético ganhou cinco receitas com prior (o caso do DW3 de cada uma
  em `sintetico.py`): `auditor_da_prova`, `criterio_no_plano`, `escalar_modelo`, `descobrir` e `fatos_projeto`. Na
  mistura do DW3, sobem `criterio_no_plano`, `descobrir` e `fatos_projeto`, e o auditor e o escalar perdem (custam mais
  do que pegam com o Revisor forte); o braço real troca o prior. Depois vieram mais cinco: `fix_exige_diff`,
  `gate_uma_passada`, `explorador`, `memoria_itens` e `nota_viva`. No DW3, sobem `explorador`, `memoria_itens` e
  `nota_viva`; o `fix_exige_diff` perde em Z3, Z5 e Z11, e o `gate_uma_passada` perde no marco (Z9), porque o cache
  esconde defeito. `visual_fechada` e `teto_revisor` põem uma pessoa no caminho do item e nunca sobem sozinhas. Toda
  mudança do estudo agora tem medida. Em guarda, a mudança vale na metade intercalada dos itens (hash do id) e a guarda
  compara os itens com e sem ela no mesmo período; a de projeto compara com os itens de antes. Voltou pela guarda, só sobe
  de novo por um pedido. O que o dono ligou à mão vale por cima e o núcleo não mexe.
- **A sombra que passa a agir** (`nucleo_decisoes.py`): o ponto de decisão em sombra sobe para guarda (`decisao:<ponto>`)
  quando o replay dos casos reais e o sintético concordam: no replay, a sombra soma mais valor que a regra sem errar mais
  casos; no sintético, acerta mais o ponto. Hoje é a triagem da falha dos gates (no replay do DW3, 4 certas contra 2 da
  regra). Agindo, a falha lida como infra refaz os gates uma vez sem rodada do Fixer, a lida como limite de tempo ou de
  progresso vai ao Fixer com o pedido de medir antes de mudar código, e a mesma falha três rodadas seguidas, sem nota
  nova, passa pelo Planner antes do Fixer (a aresta gates → replan). A guarda compara os jobs depois contra os de antes e
  volta sozinha se o acerto cair.
- **O merge pelo núcleo** (`nucleo_merge.py`): o trem de merge (`trem.py`) liga sozinho no projeto (`merge:trem@<projeto>`)
  quando o conectoma real mostra o merge pesando: itens em paralelo, ao menos 6 entregues em 30 dias e mais de 0,5
  passagens pelos nós do merge (conflito, ensaio na espera da vez, atualização com a principal, gates sobre a principal
  juntada) por item entregue. Em guarda, volta sozinho se o acerto cair ou se o merge não ficar mais leve. A vez por
  arquivo, o ensaio e o adiantar conflitos já valem por padrão; o trem que o dono ligar vale por cima.
- **Os MCPs pelo núcleo** (`nucleo_mcp.py`, [decisão 1](decisoes/0001-onde-roda-cada-mcp.md)): cada servidor que o
  agente abre pela ponte devolve a medida (partida, memória, chamadas, bytes). Com 20 execuções em 14 dias, `mcp:<nome>`
  põe no serviço do projeto (um para N jobs) o MCP que não lê nada do job e sobe em 2 s ou mais ou passa de 256 MB, e o
  tira de lá quando a medida deixa de pedir; `mcp:<nome>@<repo>` deixa sob demanda o MCP sem chamada em 90% das
  execuções do repositório (os tokens do catálogo em cada turno) e o devolve inteiro depois de 7 dias para medir de novo.
  Sob demanda (mecanismo `sob_demanda`, ligado por padrão), o catálogo fica fora do contexto: o agente vê três
  ferramentas da ponte, `ferramentas(filtro)`, `descrever_ferramenta(nome)` e `chamar(nome, argumentos)`, uns 300 tokens,
  e o item raro que precisa do MCP ainda o tem (no DW3, o REA de 76 mil tokens tinha sumido de todos os passos). A medida
  sob demanda conta o catálogo inteiro que o servidor mandou e só as chamadas reais; com o mecanismo desligado, o MCP sai
  como antes. O `vvpost` e o `visao` são fixos e nunca saem: o `visao` só é chamado no item de critério visual, então
  parece ocioso, e sem ele o Revisor aprovou os jobs 470 e 471 do DW3 sem abrir um quadro. Para qualquer
  repositório, sem regra de projeto. `GET /api/esteira/nucleo/mcps` mostra as medidas e as decisões. Quanto mais caro
  o catálogo, menos execuções o ocioso espera (`minimo`): até 8 mil tokens, as 20; o REA, com ~75 mil por turno, sai com
  5 execuções sem chamada. Abaixo de `TOKENS_MIN_OCIOSO` (2 mil tokens por turno) o MCP nunca sai, e o que já tinha
  saído volta: no DW3 (08/11), o kit, o oráculo e a visão, de 190 a 1.100 tokens, saíram junto com o REA, e o oráculo
  tinha sido chamado em 2 de 22 execuções. Tirar um catálogo barato poupa quase nada e deixa sem a ferramenta o item raro
  que precisa dela. O piso aproxima a conta certa, o custo do catálogo vezes as execuções sem chamada contra as entregas
  perdidas quando o MCP falta; com o sinal da errada e as rodadas por job essa conta fica possível, e aí o
  `TOKENS_MIN_OCIOSO` deixa de ser constante. Por ora ele é um alvo (`alvos.py`).
- **O alarme de regressão de tokens** (`regressao.py`): a cada volta do núcleo, por repositório e passo, a mediana de
  tokens de entrada das 8 execuções mais novas (das últimas 48 h: o repositório com um job por dia também entra) contra
  a das anteriores nos 7 dias antes, com 5 execuções de cada lado. Com 2× ou mais, o log do
  painel (fonte `regressao`) acusa, uma vez a cada 12 h, com o suspeito tirado do `mcps_medidos`: o MCP que passou a
  aparecer mais, ou com o catálogo maior, pesado pelos tokens que põe em cada turno. Sem MCP que explique, o aviso
  manda olhar o prompt, o modelo e os turnos (o catálogo só é medido nas execuções sem chamada: o MCP chamado sempre,
  com o catálogo maior, ainda não vira suspeito). No 07/11, o REA levou o plan do DW3 de 0,2 M para 2,4 M e só foi visto à
  mão; com isso, teria sido acusado nas 5 primeiras execuções. `GET /api/esteira/regressao` mostra as comparações.
- **O histórico, as gerações e o conectoma** (`nucleo_fluxo.py`, `nucleo_conectoma.py`, lente núcleo da página Esteira): cada
  mudança de degrau, automática ou da pessoa, vira uma linha com a estimativa (o braço contra a base, a receita contra a
  de hoje, ou o que a guarda mediu) e a geração (uma volta do núcleo que mudou algo). `GET /api/esteira/nucleo/historico`
  lista; `/historico/{id}/fluxo` desenha a decisão (evidência → critério → decisão → estimativa → próximo, com o ramo que
  aconteceu depois: consolidou ou voltou), também em Mermaid; `/geracoes?projeto=` mostra cada padrão geração a geração,
  o que vai se consolidando e o que é removido. O conectoma (`/conectoma?projeto=&dias=`) é o grafo real dos passos,
  medido nos jobs, com os nós do merge à parte (ensaio na espera da vez, atualização com a principal, gates sobre a
  principal juntada, job de conflito). A distância é funcional (o caminho mais usado é o mais curto) e a disposição
  aproxima os nós pelo uso; as medidas da organização são a eficiência global (só pelas arestas que avançam), o custo de
  fiação (uso × distância), as voltas por job e o caminho da entrega. `/historico/{id}/impacto` compara o conectoma com e
  sem a mudança (intercalado, ou antes e depois) aresta a aresta. `/projetos` põe os projetos lado a lado: como cada um se
  organizou e a eficiência de cada um.
- **N clientes na mesma infra** (`sintetico_clientes.py`): a trilha de cada tarefa (o que ela pediu à máquina, passo a
  passo) é escalonada minuto a minuto pela camada global (`alocacao.alocar` e `alocacao.nucleos`) contra a fila de hoje
  (ordem de chegada, `-j 2`, uma vaga de gates). O relógio da tarefa passa a ser o de parede, fila incluída. Seis cenários
  (rajada contra constante, 4 e 8 clientes, valor alto, desbloqueador, DW3 sozinho); a justiça (piso cumprido ≥ 0,95 e
  nenhum item vencido) é restrição, o Jain é só medida. A proposta ganha e é justa em todos: o constante espera 0 min no
  p95 em vez de 182, com 8 clientes o valor vai de −2,09 para −0,30 por tarefa, e o DW3 sozinho cai de 316 para 244 min
  de makespan só por dar as vagas pela CPU livre. `python3 -m app.sintetico_clientes`.
- **A busca da topologia** (`sintetico_busca.py`): θ = (receita, κ) com κ os parâmetros da camada global
  (`piso_max`, `β`, `γ`, `a`, `λ_desb`, meia-vida) amostrados por hipercubo latino com semente; halving nas sementes
  (1, 3, 9), só candidatos justos sobrevivem; fronteira de Pareto (acerto, US$, horas) para o Victor escolher o ponto;
  sensibilidade de cada parâmetro (±20 % da faixa e os extremos, com a sorte comum). Primeiro resultado com 16
  candidatos: a receita decide (`medir_e_evidencia` leva o valor de −0,79 para −0,04 por tarefa) e κ é plano, exceto
  `γ → 0` (ignorar o esforço perde 0,04): os parâmetros da camada global podem ficar como constantes até a demanda
  real mostrar o contrário. `python3 -m app.sintetico_busca --candidatos 16 --receitas hoje,compactar,medir_e_evidencia`
  (segundos a minutos); `GET /api/esteira/sintetico?tarefas=&sementes=` devolve as tabelas das três primeiras peças.
- **Sombra × real** (`sintetico_real.py`): o sintético comparado ao que a esteira gravou, no ponto em que os dois se
  encontram, a triagem. Dos dois lados sai a mesma tabela por classe da falha (`codigo`, `parado`, `tempo`, `infra`,
  `nao_alcancado`, com `+repetida`): quantas triagens, em que fração a sombra discorda da regra e em que fração o fix da
  regra fechou a falha (os gates seguintes passaram, como `decisoes.resultado_triagem` fecha). Por classe, um teste de
  duas proporções dá o veredito: converge (|z| < 2), diverge (e lista os tipos sintéticos que alimentam a classe, onde
  `q_fix` e `g_medir` de `sintetico_tipos.py` precisam mudar), sem dados (menos de 10 triagens reais fechadas) ou só no
  real (classe que o gerador não produz: falta um tipo). A segunda tabela é a entrega por job (acerto, rodadas, US$ de
  `agent_runs`, horas), real × sintético com a política regra. `GET /api/esteira/sintetico/real?dias=&mistura=&projeto=&repo=`;
  `python3 -m app.sintetico_real --mistura dw3` mostra só o lado sintético. Hoje o sintético prevê, no `dw3`, que o fix
  da regra fecha 10 % das falhas de código e que a sombra discorda em 71 % das repetidas; é isso que o real vai confirmar
  ou corrigir conforme as triagens fecharem.
- **Tokens e cache no sintético** (`sintetico_tokens.py`): com a receita `tokens` ligada, o US$ de cada passo sai de um
  modelo de tokens, não de um US$ sorteado. O passo de T turnos, prefixo P (o nosso prompt e o que a CLI põe) e leitura L
  por turno relê a cada turno o que já veio: nova = P + T·L, cache lido = T·P + L·T(T−1)/2 − nova, gravado = nova nas
  CLIs que cobram a gravação, saída = T·S; o preço é o do Sonnet 5.5 (forte) e do DeepSeek v4-pro (barato). Os priores
  reproduzem as medianas de `CUSTO_USD`; a sorte do US$ vira o fator dos turnos, então a tarefa tem o mesmo destino com e
  sem tokens. O Fixer que continua a sessão relê o contexto das rodadas: o prefixo cresce 15 % por rodada e o `compactar`
  o zera. `GET /api/esteira/sintetico/tokens?dias=&repo=` calibra P, L e S nas execuções reais por (passo, modelo), com
  solução fechada nas medianas de entrada nova e cache lido, e diz o erro do US$ mediano sintético contra o real: a fase 0
  do orquestrador token-eficiente fecha com todo grupo até 25 %. `python3 -m app.sintetico_tokens [--real runs.json]`.

`GET /api/decisoes?dias=&ponto=&projeto=&repo=` resume por ponto: quantas, quantas a sombra discordou, as fechadas e a
recompensa de cada lado.

### Ver: o grafo das decisões ao vivo

`GET /api/decisoes/grafo` desenha os passos da esteira com os pontos de decisão pendurados em cada um. Cada ponto mostra
as contagens, a decisão mais nova e a recompensa; o ponto que ainda não registra mostra a fase do plano em que entra.
`/api/decisoes/grafo/stream` é o mesmo retrato em Server-Sent Events. O painel lê esse retrato pelo canal único da esteira,
`GET /api/esteira/stream` (`esteira_stream.py`): um Server-Sent Events só, com o evento `agora` (o retrato do
`/api/ao-vivo`), `log`, `decisoes` (este retrato) e `nucleo` (as mudanças mais novas do núcleo, com o desfecho e a
geração), cada um só quando muda e o primeiro como retrato inicial; `partes=decisoes,nucleo` escolhe quais vêm. Os
avisos são os mesmos (`vvb_task` e `vvb_job` para o agora, `vvb_decisao` para as decisões), e o histórico do núcleo é
conferido a cada 10 s. No painel, as decisões são uma lente da página **Esteira**: cada nó do grafo do job ganha a marca
dos pontos que decidem ali (◆n pontos, ≠n quando a sombra discordou, ✦ a decisão que acabou de chegar), o nó escolhido
abre no painel do lado com os cartões dos pontos dele (contagens, recompensa, a decisão mais nova), os pontos da fila
aparecem no painel sem nó escolhido, e a linha do tempo embaixo põe as decisões mais novas no eixo da janela (clicar
numa marca abre o ponto). A lente **núcleo** usa o evento `nucleo` e o conectoma da janela: a espessura de cada
aresta do grafo do job é o uso dela (passagens por job), na posição do StateGraph e não na do conectoma, para o mapa
ser um só; o nó ganha a marca da última mudança do núcleo num alvo daquele passo (`esteira:<mudança>@P` no subpasso ou
passo onde a mudança age, `decisao:<ponto>` no nó do ponto); e as mudanças entram na linha do tempo numa segunda
faixa, com o desfecho (↑ ★ ↩ ✕). Clicar numa mudança abre o fluxo da decisão e o impacto no painel do lado e pinta o
antes × depois nas arestas (engrossou, afinou, apareceu, sumiu); os padrões geração a geração e os projetos lado a lado
abrem embaixo da linha do tempo, e a tabela dos alvos aparece com a lente. As três lentes ligam juntas ou separadas.
Projeto e janela ficam no cabeçalho do painel, os mesmos para Esteira e Uso e custo, e vão no endereço com as lentes
(`#esteira?lentes=agora,decisoes,nucleo&projeto=3&janela=7`): o link copiado abre a mesma visão, e os endereços antigos
`#decisoes` e `#nucleo` abrem a Esteira com a lente deles. O gatilho `decisoes_notify` avisa pelo
`vvb_decisao` a cada decisão gravada ou fechada, e o terminal redesenha na hora:

    python3 scripts/decisoes.py                  todos os projetos, últimos 7 dias
    python3 scripts/decisoes.py --projeto 12     só um projeto

No terminal, `◆` é ponto com decisões, `◈` é ponto que já registra, esperando a primeira, `◇` é ponto planejado, `≠` quer dizer
que a sombra discordou da regra e `✦` marca a decisão que acabou de chegar.

### Dividir a infra: a camada global (em simulação)

Com N clientes na mesma infra, `alocacao.py` decide quem recebe o quê a cada tick. A fórmula tem quatro partes:

- **Piso:** todo cliente com fila recebe pelo menos `min(0,15; 0,6/N)` do share dominante, ou a capacidade em até
  10 min.
- **Enchimento justo:** DRF ponderado, com uma dívida de uso de meia-vida de 24 h. O valor compra no máximo um fator
  1,5.
- **Prioridade:** dentro do cliente, `(custo do atraso + 0,5·o que destrava)·(1 + espera/espera máxima) / esforço^0,5`.
  O item que passa da espera máxima roda primeiro.
- **Núcleos:** pela curva de Amdahl, enquanto o ganho de terminar antes paga o que o núcleo renderia em outra task.

Por enquanto as contas só rodam no simulador:

    cd orchestrator && python3 -m app.alocacao_replay

`alocacao_replay.py` compara a fila de hoje (ordem de chegada, núcleos fixos) com a proposta, o SJF puro e a proposta
sem piso. Os cenários são:

- um cliente em rajada contra um constante;
- um item grande no meio de pequenos;
- um item que destrava 6 outros;
- o build da GPU do DW3 em `-j 2`;
- um cliente de valor alto contra um de valor normal.

Nos números de hoje:

- o constante espera no p95 10 min em vez de 125;
- o grande espera no máximo 52 min (o SJF puro o deixa 632 min parado);
- o desbloqueador entrega em 58 min em vez de 73;
- o build do DW3 cai de 17,7 para 13,8 min.

Os parâmetros (`alocacao.Params`) são decisão do Victor.

**A curva de cada grupo, medida no tempo real.** O worker devolve em cada passo o que usou: os núcleos dados, o p90 e
o máximo de CPU, o pico de memória, a CPU da máquina e a fila (`medida` no resultado). Os gates também devolvem quantos
grupos rodaram juntos (`largura`). O `curvas.py` ajusta, por repositório e grupo, a curva `T(c) = S + P/c`, com a
fração serial encolhida para o prior da frota (0,3) e o `c_eff` em 1,25 vezes o maior p90.
A primeira rodada de gates de um job builda do zero, e as seguintes acham a pasta da anterior. No DW3 (job 424), o
grupo GPU levou 881,8 s frio e 52,0 s quente. Por isso cada grupo tem duas curvas, a fria (`gates-0`) e a quente
(`@quente`).

No fim de cada rodada de gates, a sombra grava a decisão `recursos`: os núcleos de hoje contra os da camada global. A
decisão fecha na hora com o tempo real, o previsto pela curva (que não inclui a própria rodada) e o erro. A saída da
sombra, por projeto, está abaixo.

`GET /api/alocacao/curvas?repo=&dias=` mostra as curvas e a calibragem.

**A fila em sombra.** Em cada claim, o `fila_sombra.py` grava a decisão `fila`: a task que a ordem de hoje deu contra a
que a camada global daria entre as que esperam na faixa do worker. A fórmula usa o piso e o enchimento justo entre os
clientes, com o uso de cada um contado pelo que ele tem rodando. Também usa o rho de cada task:

- o custo do atraso pelo passo (o mais perto da entrega vale mais);
- o que o item destrava no DAG do projeto;
- a espera;
- o esforço (a mediana do tempo do passo).

A decisão fecha na hora, com se as duas concordaram e quanto cada escolhida esperava. A fila não muda. A máquina, a
arquitetura e a memória que o claim também filtra ficam fora dessa conta.

**Falhar cedo, em sombra.** A nota do gerente pode chegar com uma rodada de gates rodando, logo depois de uma rodada que
falhou. Nesse caso, a decisão `falhar_cedo` grava a regra de hoje (esperar a rodada) e a sombra (cortar e abrir o fix
com a nota). Ela fecha quando a rodada termina:

- falhou nos mesmos gates: cortar acertava, com recompensa 1 e os segundos que o corte pouparia;
- falhou em outros gates: recompensa 0,5;
- passou: cortar errava, com recompensa 0.

O corte de verdade entra quando a sombra mostrar que acerta.

**As vagas como recurso, em sombra.** A cada tick do líder, o `vagas_sombra.py` olha cada worker vivo com gates rodando
e, para cada grupo com `maximo_no_worker`, grava a decisão `vagas`: o teto do `vvbuilder.json` (a regra de hoje) contra
o que a camada global daria, `max(1, min(teto, CPUs da máquina ÷ ⌈c_eff⌉))`, com o `c_eff` da curva do grupo. Sem curva,
a sombra concorda com o teto. Só grava quando o par muda para o mesmo worker, repositório e grupo, e fecha duas horas
depois com a espera pela vaga e o tempo do grupo medidos na janela. As vagas não mudam.

**A saída da sombra por projeto.** O `saida_sombra.py` mede o critério da camada global em cada projeto, e o núcleo
(`nucleo_decisoes.tick_projetos`) leva o resultado ao alvo `decisao:<ponto>@<projeto>`:

| Ponto | Sai da sombra quando |
| --- | --- |
| `recursos` | 30 rodadas com a curva, erro mediano até 30 %, viés entre −0,10 e 0,10, cobertura do p90 (walk-forward, pelo quantil 90 da razão real ÷ previsto das rodadas anteriores) entre 85 % e 95 %, e a soma do tempo previsto com os núcleos da sombra não maior que a da regra |
| `falhar_cedo` | 30 notas fechadas, o limite inferior de Wilson do acerto de cortar acima de 50 % e o saldo de segundos poupados positivo |
| `fila`, `vagas` | ainda não: gravam a escolha, mas o resultado (o tempo até a entrega, a espera pela vaga contra o tempo do grupo) não é medido |

Cumprido o critério, o cartão do alvo propõe a subida. A primeira subida de cada ponto espera o Victor: o pedido
`aprovar` no cartão (`POST /api/esteira/nucleo/pedidos` com `{"alvo": "decisao:recursos", "acao": "aprovar"}` vale para
todos os projetos; com `@<projeto>`, só para aquele). Aprovado e com o núcleo em `auto`, o alvo sobe para guarda; 14 dias
em guarda com o critério ainda cumprido sobem para aplicado, e o erro mediano acima de 45 % volta para a sombra sozinho.
`nucleo_decisoes.age_no_projeto(ponto, projeto)` é o que a ação de cada ponto lê; enquanto o ponto não tem onde agir (os
núcleos são do worker), a subida fica só registrada.

`GET /api/esteira/sombra/saida?projeto=` mostra o critério de cada ponto com os números.

### Variáveis

| Variável | Padrão | O que faz |
| --- | --- | --- |
| `VVBUILDER_AUTOAJUSTE` | `observar` | `observar` valida as propostas; `aplicar` grava as aceitas nas regras |
| `VVBUILDER_CONDUTOR` | `observar` | `observar` decide e avalia; `aplicar` também chama o Proponente |
| `VVBUILDER_CONDUTOR_AGENTE` | vazio | `cli:modelo` (ou `auto`) com que o condutor chama o Proponente |
| `VVBUILDER_CONDUTOR_TETO_USD` | vazio | o teto de cada ciclo que o condutor cria |

O Compose já sobe os dois em `observar` (o padrão do código, sem o Compose, é `0`): o condutor grava perfil, decisões e
efeitos sem agir, e o autoajuste só roda os ciclos pedidos à mão. `0` desliga. Depois de uns dias de efeitos medidos,
`VVBUILDER_CONDUTOR=aplicar` com `VVBUILDER_CONDUTOR_AGENTE` e `VVBUILDER_CONDUTOR_TETO_USD`, e por fim
`VVBUILDER_AUTOAJUSTE=aplicar`.

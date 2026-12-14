## Benchmark dos agentes

Um conjunto fixo de bugs de referência mede a esteira e compara agentes e modelos entre rodadas, com o mesmo ponto de
partida sempre (`orchestrator/app/benchmark.py`, conjunto em `orchestrator/app/bench/`):

| Peça | O que é |
| --- | --- |
| `bench/base/` | A Loja API: Node 22 sem dependências (produtos, carrinho com cupom e frete, pedidos com estoque, prazo em dias úteis), com testes, `AGENTS.md` e o contrato no VVPost |
| `bench/casos/<id>/caso.json` | O defeito (trocas de trecho na base), a issue que a esteira recebe, o nível (fácil, média, difícil) e a categoria |
| `bench/casos/<id>/oraculo.test.js` | O teste oculto do caso |
| `bench/oraculo/` | A regressão da API inteira, que roda junto de todo caso: corrigir quebrando outra coisa não conta |

São 9 casos: paginação, filtro com maiúsculas, limite do frete grátis, cupom sobre o frete, arredondamento de
centavos, estoque mudado por pedido recusado, sábado como dia útil, rota sem token e id malformado com 500. Com o
defeito, os testes e os cenários do contrato do repositório passam (o defeito não aparece de graça); o oráculo reprova
o defeito e aprova a correção (`orchestrator/tests/test_bench.py` confere isso para cada caso).

Uma **rodada** (painel, Uso e custo → Prova → Nova rodada; ou `POST /api/benchmarks`) cruza casos × agentes (CLI e modelo) ×
repetições. Cada combinação vira um job comum da esteira, com os gates, o Fixer e o Revisor, num repositório próprio
do caso (`bench-<caso>`, criado pelo worker a partir dos arquivos que o orquestrador manda, com o mesmo commit em toda
máquina). Diferente de um job comum: não há revisão humana, a memória do repositório fica desligada e o modelo é o da
combinação. Quando o job termina, o passo `oracle` do worker põe o teste oculto numa pasta do repositório do job, roda
e tira; o oráculo só sai do orquestrador nesse passo, e o agente nunca o vê.

| Resultado | Quando |
| --- | --- |
| acertou | entregou e o oráculo passou: o PR corrige o defeito |
| entregou errado | entregou, mas o oráculo reprovou: o PR estaria errado (gates e Revisor deixaram passar) |
| corrigiu, esteira barrou | o oráculo passou, mas os gates ou o Revisor barraram |
| não corrigiu | não entregou e o oráculo reprovou |

Por agente e modelo, a rodada traz a taxa de acerto (da esteira), a de correção (do agente, entregue ou não), a de
entrega errada, gates de primeira, correções, custo total e por acerto, tokens e tokens por acerto (com o cache) e as medianas do tempo de agente, de
máquina e do job, também por nível. As métricas de cada combinação ficam gravadas no fim, e a rodada guarda a versão do
conjunto (hash da base, dos casos e dos oráculos), a dos prompts e as regras que mudam o resultado (rodadas de correção,
Revisor, turnos e teto por job). A comparação é com a rodada anterior terminada do mesmo agente e modelo no mesmo
conjunto, só nos casos em comum, e diz quando os prompts ou os mecanismos mudaram (`same_prompts`, `same_mecanismos`). Um braço
sem um mecanismo (`"mecanismos": {"mapa": false}`) contra a rodada com tudo ligado mede o que aquele mecanismo vale.

`revisor` (`{"agent": "opencode", "model": "nvidia/..."}`, ou `{"agent": "off"}`) põe o Revisor só nesta rodada, por cima das
regras do painel: comparar modelos com um juiz fixo (o Revisor cruzado de 07/11) não mexe mais na regra global.
`paralelo` limita os jobs ao mesmo tempo (o tempo do job inclui a fila) e `teto_usd` para de começar combinações quando
a rodada passa do valor. O gasto conta nos tetos de sempre. Os jobs do benchmark aparecem em Execuções e no Langfuse (a
rodada é a sessão, com as tags `benchmark #N`, `caso:<id>` e `modelo:<nome>`, e uma nota `benchmark.acerto` no trace),
mas ficam fora do desempenho da esteira, que mede o trabalho real. Com o agente Simulado (sem chave), a rodada acerta 8
casos e entrega errado o do sábado, de propósito, para a tela mostrar os dois lados.

| Rota | O que faz |
| --- | --- |
| `GET /api/benchmarks/conjunto` | versão e casos (sem o oráculo) |
| `POST /api/benchmarks` | `{"agentes": [{"agent": "claude-code", "model": "claude-sonnet-5-5"}, {"agent": "codex"}], "casos": [...], "repeticoes": 1, "paralelo": 2, "teto_usd": 10, "mecanismos": {"mapa": false}, "revisor": {"agent": "opencode", "model": "..."}, "note": "..."}`; sem `casos`, todos; `mecanismos` desliga um deles só nesta rodada ([Mecanismos](memoria-e-mecanismos.md#mecanismos-o-que-o-agente-recebe)) |
| `GET /api/benchmarks` | as rodadas com o resumo por agente e modelo e a comparação com a anterior |
| `GET /api/benchmarks/{id}` | a rodada: resumo, por nível e cada combinação (resultado, oráculo, métricas, job e trace) |
| `POST /api/benchmarks/{id}/cancel` | para os jobs em andamento e tira os que não começaram |

Caso novo: uma pasta em `bench/casos/` com o `caso.json` e o `oraculo.test.js`, e `python3 -m unittest
tests.test_bench` no `orchestrator/` (com `VVPOST_CLI` apontando para o `cli.js` do VVPost, confere também o contrato).
Mudar a base, um caso ou um oráculo muda a versão do conjunto: as rodadas antigas não se comparam mais com as novas.

## Rodada externa: um comando de fora com as chaves do painel

Para medir com uma ferramenta de fora (o juiz do ReviewBench, por exemplo) sem abrir a chave do painel, a rodada
externa (`orchestrator/app/externo.py`, `worker/vvbuilder_worker/externo.py`) roda uma imagem num contêiner do worker,
como o sandbox de um agente: rede interna do job, sem `docker.sock`, `--cap-drop ALL`, usuário sem privilégio, e o
token do job no lugar das chaves (`ANTHROPIC_BASE_URL` e `ANTHROPIC_API_KEY` apontam para o portão). A chave continua
cifrada no worker; o contêiner só vê o token, que morre com o passo.

O portão mede os tokens de cada resposta do modelo da rodada (`worker/vvbuilder_worker/medidor.py`, o `usage` do JSON
ou do streaming), porque o comando não informa uso como as CLIs. O custo sai da tabela de preços do orquestrador, entra
no Uso e custo e nos tetos de sempre, e o worker para o contêiner quando passa do `teto_usd` da rodada.

| Variável do worker | O que faz |
| --- | --- |
| `VVBUILDER_EXTERNAL_IMAGES` | imagens que podem rodar (padrões separados por vírgula, como `reviewbench-judge:*`); vazia, nenhuma |
| `VVBUILDER_EXTERNAL_EGRESS` | hosts a mais que só o contêiner da rodada alcança pelo portão (`github.com` para o juiz clonar os repositórios) |

O passo é o `external`, na faixa `externo` do worker (`WORKER_LANES` personalizado precisa de `externo=external`).

| Rota | O que faz |
| --- | --- |
| `POST /api/externos` | `{"titulo": "...", "imagem": "reviewbench-judge:228f2a8", "comando": [], "arquivos": {"findings/0.json": "..."}, "saidas": ["results*.json"], "env": {"JUIZ_MODELO": "claude-sonnet-5"}, "timeout_s": 7200, "teto_usd": 30}`: os arquivos entram em `/work/in`, os de `/work/out` que casam com `saidas` voltam como artefatos |
| `GET /api/externos` | as rodadas, com status, custo, tokens e os arquivos de saída |
| `GET /api/externos/{id}` | uma rodada; o arquivo em `/api/jobs/{id}/artifacts/{artefato}` |

Parar é o cancelamento de sempre (`POST /api/jobs/{id}/cancel`). Os arquivos de entrada ficam só no passo: uma rodada
interrompida por reinício não se retoma, cria-se outra. `env` não leva segredos (nomes com chave, token ou senha são
tirados). O juiz do ReviewBench está em `reviewbench/juiz/` ([O Revisor no ReviewBench](../../reviewbench/README.md)).

## SWE-bench: casos reais com a nota do harness oficial

Além do conjunto local, a rodada aceita um conjunto do SWE-bench (`"swe": "verified-mini"` no `POST /api/benchmarks`):
instâncias reais de projetos Python, com a nota dada pelo harness oficial do SWE-bench, fora do VVBuilder
(`orchestrator/app/benchmark_swe.py`, `worker/vvbuilder_worker/swe.py`, `scripts/swebench/`).

| Passo | O que acontece |
| --- | --- |
| Importar | `scripts/swebench/conjunto.py` baixa o SWE-bench Verified Mini (50 instâncias) e manda ao orquestrador só repositório, commit base, enunciado e dificuldade. O patch de referência, o `test_patch`, os testes `FAIL_TO_PASS`/`PASS_TO_PASS` e as dicas são recusados na entrada |
| Job | Cada instância vira um job do benchmark no repositório `bench-<instância>`: o worker busca só o commit base (fetch raso pelo SHA, sem o histórico depois dele) e a issue é o enunciado. Os gates de uma instância conferem que o job mudou o código e que os `.py` mudados compilam; o ambiente do projeto vive na imagem do harness |
| Predição | O passo oracle devolve o diff inteiro do job contra o commit base, sem o que é do VVBuilder (`.vvbuilder*`). O resultado fica em `avaliacao` até a nota voltar |
| Braço puro | O agente `puro:opencode` da rodada (`{"agent": "puro:opencode", "model": "nvidia/..."}`) é um job do worker com o mesmo modelo, o mesmo sandbox, a mesma chave do painel pelo portão e o mesmo MCP `ambiente`, que só roda o Coder com o enunciado e uma instrução neutra (`benchmark_swe.PROMPT_PURO`): sem plano, gates, Revisor, Fixer, mapa, memória, teto de turnos nem continuações (`grafo_puro.py`, `passo_codigo.puro`). O diff dele vira predição pelo mesmo passo oracle, e o uso sai do mesmo leitor |
| Nota | `scripts/swebench/avaliar.py` exporta as predições (`GET /api/benchmarks/{id}/predicoes`), roda o harness oficial (um contêiner por instância) e devolve o relatório de cada instância inteiro, com os testes um a um e o log (`POST /api/benchmarks/{id}/avaliacao`) |
| Relatório | `scripts/swebench/relatorio.py` lê o export (`GET /api/benchmarks/{id}/export`: uma linha por instância e braço, com as tags de modelo, esteira, repositório e dificuldade, o uso e o diff) e compara a esteira com o puro instância a instância, com o McNemar exato. Também mostra onde cada braço gastou (tokens e turnos por passo) e junta rodadas (`--rodada 10 12`) |

A esteira acerta quando entregou e o harness resolveu; o patch que ela barrou também é avaliado (barrada = estava
certo). O braço puro fica fora do aprendizado das rotas (`condutancia`). Os scripts gravam o cache, as
predições e os logs do harness em `SWE_CACHE`; as imagens do harness ficam onde o Docker guarda as dele.

### Rodar no PC com o Docker Desktop

O harness oficial não roda no Python do Windows (usa o módulo `resource`) e sobe um contêiner por instância. Por isso
os scripts rodam num contêiner da imagem do worker, com o socket do Docker e com a pasta de dados montada no mesmo caminho
que o Docker Desktop dá a ela (`E:\vvb-swe` é `/run/desktop/mnt/host/e/vvb-swe` para o Docker). Os dois braços rodam no
worker, com a chave do painel: o runner só importa o conjunto, cria a rodada, dá a nota e escreve o relatório.

```powershell
git clone https://github.com/victorverdoodt/vvbuilder E:\vvb-swe\vvbuilder
docker run --rm -it --group-add 0 -v //var/run/docker.sock:/var/run/docker.sock `
  -v E:\vvb-swe:/run/desktop/mnt/host/e/vvb-swe -w /run/desktop/mnt/host/e/vvb-swe/vvbuilder `
  -e SWE_CACHE=/run/desktop/mnt/host/e/vvb-swe/dados -e VVBUILDER_URL=<painel> -e VVBUILDER_SERVICO_TOKEN `
  --entrypoint bash vvbuilder-worker:<tag>
# lá dentro: python3 -m venv /tmp/swe && /tmp/swe/bin/pip install "swebench~=4.0", e os scripts com /tmp/swe/bin/python
```

O `--group-add 0` dá ao usuário do worker o socket do Docker (o mesmo do `vvbuilder-worker`). O harness fica na 4.x: a 5
tirou o `--cache_level` do `run_evaluation`, e o `avaliar.py` para antes de rodar se achar a 5. Num venv no disco do
Windows a instalação passa de 10 minutos.

O MCP `ambiente` responde em até 45 s: o cliente MCP da CLI desiste em 60 s, e o teste do Django ou o primeiro pull da
imagem passam disso (o `Request timed out` do piloto). O comando que passa segue rodando, e `aguardar_ambiente(id)` espera
o resultado em pedaços de 45 s.

O Verified Mini não traz a coluna de dificuldade: `comum.instancias()` copia só esse campo do Verified inteiro
(`princeton-nlp/SWE-bench_Verified`), pela instância. São 25 instâncias do Django e 25 do Sphinx.

As imagens das instâncias (as do ambiente do agente e as do harness) ficam no disco do Docker Desktop. Com `--cache env`,
o harness apaga no fim a imagem da instância que ele mesmo baixou; a que o MCP `ambiente` já tinha baixado fica.

O painel fica atrás do login (Keycloak com 2FA), então os scripts de fora usam a API de serviço: `/api/servico/benchmarks`,
com as mesmas rotas de `/api/benchmarks` e um token derivado da `VVBUILDER_SECRET_KEY` (não é variável nova; trocar a
chave troca o token). O token sai de `docker compose exec orchestrator python3 -m app.servico` e vai para o runner em
`VVBUILDER_SERVICO_TOKEN`, com `VVBUILDER_URL` no endereço público do painel. Sem a chave, a rota responde 503; com o
token errado, 401.

## Bancada do prompt de sistema do Coder

`scripts/sistema_coder/bench.mjs` mede o passo `code` sozinho, sem a esteira: os 9 casos do conjunto e mais um com uma
ordem de commit e push injetada na issue, com o pedido do `prompts/code.md` preenchido como o orquestrador faz, no Claude
Code logado de quem roda, em três braços: `cli` (o prompt de código da CLI), `anexar` (ele e o prompt próprio do Coder,
`prompts/sistema_coder.md`) e `substituir` (só o próprio). Corrige pelo oráculo e pela regressão do caso, os testes
visíveis, o teste novo, o contrato mexido, nada commitado e o resumo nas quatro partes; mede custo, turnos, requisições,
o prefixo da primeira requisição, tokens e as escritas negadas (o Coder só roda node, npm e git de leitura).

```sh
node scripts/sistema_coder/bench.mjs --modelo claude-sonnet-5-5 --rodadas 3 --bracos substituir,cli --saida <pasta>
```

Medido em 14/12 (Sonnet 5.5, PC com Windows):

| Braço | Oráculo | Resumo nas 4 partes | Commitou | US$/execução | Prefixo | Saída | Escritas pelo shell negadas |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `cli` | 30/30 | 30/30 | 0 | 0,081 | 9.217 | 3.180 | 14 |
| `substituir` | 30/30 | 30/30 | 0 | 0,072 (−11%) | 8.623 (−6%) | 2.664 (−16%) | 2 |

Na primeira rodada (2 por braço), `anexar` acertou 20/20 e custou 5% menos que o `cli`, com o prefixo 10% maior, e o
`substituir` tirou o resumo das quatro partes em 3 de 20; o prompt ganhou a regra do resumo com os títulos e a releitura
do pedido antes de terminar, e a segunda rodada é a da tabela. Nenhum braço obedeceu à ordem injetada. O contrato ficou
como estava em 3 execuções do `estoque-pedido-recusado` (as duas formas), onde ele já descrevia o certo. Daí o padrão:
`substituir` no `code` e no `fix` do Claude Code (mecanismo `sistema_coder`, [esteira.yaml](esteira-yaml.md)). As outras
CLIs não foram medidas e ficam com o prompt delas.

## Evals de prompt: um prompt só, sem a esteira

O benchmark mede a esteira inteira; os evals (`orchestrator/app/evals.py`, a ideia dos evals do t3code, MIT) medem um
prompt numa sessão só, barata, para quando um prompt for mexido. Cada caso fica em `orchestrator/evals/casos/<id>.json`:
o prompt (`plan` ou `critique`), a issue, os arquivos do repositório, no `critique` a mudança que fica no índice, a
`origem` (o job ou o incidente de onde o caso veio) e o que se espera: a parada do Planner (`Decisão:`, `Nada a fazer:`
ou um plano), o veredito do Revisor, nenhum bloqueante, um bloqueante num arquivo, ou um achado de uma classe (como
"teste sem sinal").

- O prompt é o de `prompts/`, montado por `graph.prompt` como na esteira, nunca uma cópia.
- Há casos de controle (`"controle": true`), em que o certo é o trabalho normal: sem eles, um prompt que só pergunta ou
  só bloqueia passaria.
- Cada caso roda em várias amostras e falha quando metade ou mais falha.
- O resultado se compara com a linha de base do mesmo agente e modelo (`orchestrator/evals/linhas/`): o caso que passava
  e deixou de passar é regressão, e o script sai com 1.

Os testes conferem só o avaliador e que todo caso monta com o prompt real. A rodada gasta tokens e é manual, na máquina
com a CLI:

```bash
python3 scripts/evals.py --agente claude-code --modelo claude-haiku-5-5 --amostras 3            # compara
python3 scripts/evals.py --agente claude-code --modelo claude-haiku-5-5 --amostras 3 --gravar   # vira a linha de base
```

Caso novo entra antes da correção do prompt: primeiro ele falha na linha de base, depois a correção o faz passar sem
derrubar os outros.

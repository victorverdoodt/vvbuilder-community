# O Revisor no ReviewBench

Imagem que roda o Revisor do VVBuilder no [ReviewBench](https://github.com/review-bench/ReviewBench), o benchmark aberto
de revisão de código do GitHub (219 PRs reais, juiz por LLM, placar por recall e precisão). Segue o
`AGENT_CONTRACT.md` de lá: um contêiner novo por PR, o repositório em `/work/repo`, o diff em `/work/pr/diff.patch`, e
um `findings.json` em `RB_OUT`.

É o mesmo papel do passo `critique` da esteira (só leitura, outra sessão, o diff no prompt e o resto lido no repositório),
com um prompt para PR genérico (`prompt.md`, em inglês, porque o juiz compara com achados em inglês): o benchmark não
tem issue nem plano.

| Arquivo | O que faz |
|---|---|
| `agent.mjs` | Lê o contrato, monta o prompt, roda `opencode run --format json` e grava os findings |
| `parse.mjs` | Tira o último JSON da resposta e normaliza os achados (caminho relativo, linhas dentro do arquivo, sem repetidos) |
| `prompt.md` | O prompt do Revisor para PR genérico |
| `Dockerfile` | `node:22-slim`, git e o OpenCode na versão do worker |

Testes: `node --test reviewbench/parse.test.mjs`.

## Configuração (rótulos do portal, chegam como `RB_CONFIG_*`)

| Rótulo | Padrão | |
|---|---|---|
| `model` | `opencode/deepseek-v4.1-flash-free` | Grátis no OpenCode Zen, sem retenção nem treino com os dados |
| `fallback` | `opencode/glm-5.3-flash-free` | Só quando o primeiro não devolve o JSON; `none` desliga |
| `max_findings` | `30` | Teto de achados por PR |
| `diff_max` | `60000` | Caracteres do diff no prompt (o resto ele lê com `git diff`) |
| `timeout_seconds` | `840` | Primeira passada. Com os padrões, as três sessões e os fechamentos somam 29 min, o limite do ReviewBench é 30: com `fallback`, divida os tempos |
| `finalize_seconds` | `120` | Fechamento da sessão quando o tempo acaba sem o JSON |
| `passes` | `2` | `2` divide a revisão em duas sessões: a primeira só nos defeitos que bloqueiam o merge (correção, security, confiabilidade), a segunda só nas categorias de qualidade e nos `low`, com a lista do que já foi apontado; achado nas mesmas linhas do mesmo arquivo sai como repetido |
| `second_seconds` | `360` | Tempo da segunda passada (mais o fechamento); a soma das passadas tem de caber nos 30 min |
| `verify_security` | `1` | `1` liga uma sessão curta que confere os achados de categoria `security` (o modelo marca a categoria no JSON) e tira os que ela não confirma com a entrada e o caminho |
| `verify_seconds` | `180` | Tempo da verificação de security (mais o fechamento) |
| `attempts` | `2` | Na tentativa `RB_ATTEMPT` igual a isto, sem resposta grava findings vazio em vez de falhar: a rodada é tudo ou nada |

Os modelos grátis do Zen são "por tempo limitado" e só funcionam pelo OpenCode. `OPENCODE_API_KEY` (a chave do
console do OpenCode) é opcional para eles e necessária para um modelo pago.

## Rodar (no PC, com Docker)

```sh
docker build --platform linux/amd64 -t ghcr.io/victorverdoodt/vvbuilder-revisor:v1 reviewbench
# num clone do review-bench/ReviewBench: um PR, depois os 25 do conjunto de teste
scripts/try-agent.sh ghcr.io/victorverdoodt/vvbuilder-revisor:v1 --pr 0
scripts/try-agent.sh ghcr.io/victorverdoodt/vvbuilder-revisor:v1
```

O `try-agent.sh` não dá nota, só confere o arquivo. A nota do conjunto de teste sai da execução de teste no portal, que
não entra no placar.

## Findings pelo VVBuilder, com modelo pago

`gerador/` faz o que o `try-agent.sh` faz, numa rodada externa no worker: busca cada PR no espelho do review-bench,
monta o diff e roda o agente com o modelo pela chave do painel (padrão `deepseek/deepseek-flash`; qualquer provedor do
portão serve, como `anthropic/claude-sonnet-5`). A
busca usa o proxy do job (`VVBUILDER_EXTERNAL_EGRESS="github.com"`); o agente roda sem o proxy, então só alcança o
modelo, e não as revisões originais no GitHub.

```sh
docker build -t reviewbench-gerador:228f2a8 -f reviewbench/gerador/Dockerfile reviewbench   # na máquina do worker
# worker: VVBUILDER_EXTERNAL_IMAGES="reviewbench-judge:*,reviewbench-gerador:*"
```

A rodada: `imagem` `reviewbench-gerador:228f2a8`, `comando` vazio, `saidas: ["findings/*.json", "logs/*.txt"]`, e em
`env` `GERADOR_CONJUNTO` (`test`, os 25, ou `full`), `GERADOR_PRS` (índices), `GERADOR_PARALELO` (padrão 3) e
`RB_CONFIG_MODEL`. O agente tem `RB_CONFIG_TIMEOUT_SECONDS` para revisar (o prompt diz o tempo ao modelo); esgotado
sem resposta, a mesma sessão recebe um pedido de fechamento com até `RB_CONFIG_FINALIZE_SECONDS` (padrão 120) para
responder com o que já conferiu. Um PR ainda sem resposta válida sai com findings vazio (conta como zero no juiz). Os findings voltam como
artefatos e vão para a rodada do juiz como estão.

## Juiz pelo VVBuilder (sem abrir a chave)

`juiz/` é a imagem do juiz offline (`npm run judge` do ReviewBench, no commit 228f2a8) para a
[rodada externa](../README.md#rodada-externa-um-comando-de-fora-com-as-chaves-do-painel): o pi fala com a Anthropic pelo
portão do worker, com a chave do painel, e o custo entra no Uso e custo do VVBuilder.

```sh
docker build -t reviewbench-judge:228f2a8 reviewbench/juiz   # na máquina do worker
# worker: VVBUILDER_EXTERNAL_IMAGES="reviewbench-judge:*" e VVBUILDER_EXTERNAL_EGRESS="github.com"
```

A rodada recebe os `findings.json` de cada PR como `findings/<nome>.json` em `arquivos`, `comando` vazio e
`saidas: ["results*.json"]`; `env` aceita `JUIZ_MODELO` (padrão `claude-sonnet-5`, o do placar) e
`JUIZ_CONCORRENCIA` (padrão 4). O `results.json` volta como artefato. A chave do painel tem de ser uma chave de API:
o portão a manda em `x-api-key`, e um token OAuth do Claude Code ali dá 401.

O juiz grava `results.checkpoint.json` a cada PR julgado, e ele volta nos artefatos mesmo quando a rodada para no teto.
Para julgar só o que faltou, crie outra rodada com os mesmos `findings/` e o mesmo `JUIZ_MODELO`, mais esse arquivo em
`arquivos` como `results.checkpoint.json`: o juiz pula os PRs que já estão nele. Com outros findings ou outro modelo, ele
descarta o checkpoint e julga tudo de novo.

## Inscrever no portal

1. `docker push` para o ghcr.io (pacote privado pede um token clássico com `read:packages` como `GHCR_PULL_TOKEN`) e
   o digest com `docker inspect --format '{{index .RepoDigests 0}}' ...`.
2. No review-bench.ai, entrar com o GitHub e preencher: nome `vvbuilder-revisor`, o digest, a URL do modelo
   `https://opencode.ai/inference/openai/v1`, egress extra `models.dev`, os rótulos acima e o segredo
   `OPENCODE_API_KEY` (se houver).
3. O portal abre um PR com o manifesto no repositório deles; a aprovação é de um mantenedor.
4. Execução de teste (25 PRs, com o detalhe por PR). A final (3 rodadas dos 219) só com o ok do Victor.

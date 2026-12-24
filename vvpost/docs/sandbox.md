## Sandbox dos agentes

O agente roda sem pedir permissão (`--dangerously-skip-permissions`, `--yolo`) e lê texto de fora: a issue, a linha
de log de produção, o alerta da telemetria. Por isso ele e o código do repositório (testes, a aplicação, os cenários,
as capturas) rodam num **sandbox por job** (`worker/vvbuilder_worker/sandbox.py`), não no worker. Vão para o sandbox
os passos Planner, Coder, Fixer, Revisor, análise de sinal, gates, evidências e o oráculo do benchmark; entrega,
release, deploy, documentação e versão de app continuam no worker, que não roda mais código de fora.

| O que | Como |
| --- | --- |
| Contêiner | Irmão do worker, com a mesma imagem, criado pelo Docker da máquina (`vvb-sbx-<worker>-<job>`); usuário 10002, sem capabilities, `no-new-privileges`, raiz só leitura (`/tmp` em memória, 512 MB), limite de memória, CPU e processos; `VVBUILDER_SANDBOX_RUNTIME=runsc` liga o gVisor. Os navegadores do Playwright ficam em `<pasta do job>/.pw-browsers` (`PLAYWRIGHT_BROWSERS_PATH`), com um link para cada um da imagem: o `npx playwright install` dos gates acha a mesma versão sem baixar nada e outra versão baixa para a pasta do job. O proxy de saída (`HTTPS_PROXY`) leva o token do job como senha, para o portão saber de que job é cada saída recusada; `NO_PROXY` tem os nomes reservados para teste (`.test`, `.example`, `.invalid`, `.localhost`), que os mocks dos testes (MSW) atendem sem sair |
| Arquivos | Só a pasta do job (`/data/work/job-<id>`, com `HOME` e `TMPDIR` dentro dela); nada de outro job ou cliente, sem o socket do Docker |
| Segredos | Nenhum. As chaves dos modelos ficam no worker e o agente fala com eles pelo [portão](#o-portão-chaves-e-saída), com um token do job. O tenant entra com um access token curto num arquivo, renovado pelo worker a cada minuto (`VVPOST_SERVICE_TOKEN_FILE`); token do GitHub e credenciais do VVCloud não entram. Toda variável do worker com `SECRET`, `TOKEN`, `PASSWORD`, `API_KEY` ou `PRIVATE` no nome, e as `VVCLOUD_*`, ficam de fora |
| Rede | Uma rede interna (`--internal`) só do job, ligada ao contêiner de rede do worker (`VVBUILDER_SANDBOX_ATTACH`): sem rota para a internet, e um job não alcança o sandbox de outro. A saída é o portão, como proxy HTTP (`HTTPS_PROXY` do sandbox). Control Plane e IdP do tenant chegam pelo loopback do sandbox (`VVBUILDER_SANDBOX_FORWARD`), e o Execution Runner alcança a aplicação dos gates pelo nome do sandbox na rede do job. Sem `ATTACH` (ou sem endereço livre para mais uma rede), todos os jobs dividem a rede interna `vvbuilder-sandbox` |
| Processos | O contêiner reinicia antes de cada passo: o que o agente deixou rodando não chega aos gates. Cancelar ou estourar o tempo para o contêiner. Sandbox parado há `sandbox.IDLE_S` (padrão 1800 s) sai (nunca com um passo rodando, por mais longo que seja), com a rede e o token do job; a pasta fica e o próximo passo cria outro. Worker que reinicia apaga os sandboxes da vida anterior |
| Git | O passo devolve o `.git` mexido; antes de usar o git com o token, o worker refaz o `.git/config` com a origem que conhece e apaga hooks, atributos e alternates (`sanitize_git`), e roda o git com `core.hooksPath=/dev/null` |

A CLI do agente roda num contêiner à parte, o **contêiner do agente** (`agente_remoto.py`), sem o código do worker, do
VVPost nem de nenhum MCP: os MCPs ficam no sandbox (o contêiner de ferramentas) e o agente os alcança pela ponte
(`ponte_mcp.py`). O porquê, os três lugares e a regra de todo MCP estão na
[decisão 1](decisoes/0001-onde-roda-cada-mcp.md). Sem a imagem do agente na máquina, a CLI roda no sandbox como antes.

A ponte também encurta o catálogo grande (`enxuto_mcp.py`, mecanismo `enxuto_ponte`, ligado por padrão): o `tools/list` de um MCP que passa de 16 KB chega ao agente com a primeira frase de cada ferramenta e só os nomes, tipos e enums dos argumentos, mais a ferramenta `descrever_ferramenta`, que a própria ponte responde com a descrição e o esquema completos. As CLIs põem o catálogo em todo turno, chamado ou não: o do REA tinha 305 KB. O servidor valida a chamada inteira como antes. O MCP do VVPost fica de fora, porque o `--enxuto` dele é o braço `mcp_enxuto` do benchmark; o servidor que já tem uma ferramenta `descrever_ferramenta` fica com a dele. A medida do MCP (`mcps_medidos`) conta os bytes que chegaram ao agente e traz `enxuto` com o tamanho de antes, o de depois e as descrições pedidas.

O passo inteiro roda lá dentro (`inside.py`) com o código de sempre e volta por linhas JSON com um nonce (log,
artefatos, execução do agente, resultado); linha sem o nonce é só log. Cada mensagem sai numa linha própria (com um
`\n` antes e outro depois) e o worker a acha mesmo depois de um texto sem fim de linha do stderr, que chega pelo mesmo
cano: o texto antes vira log (no job #301, o aviso da auditoria colou no resultado e o passo foi dado como perdido). O
Claude Code e o OpenCode rodam sem atualização automática nem tráfego não essencial.

O passo de evidência não tem agente: se ele falha depois dos gates aprovados, é o worker ou o sandbox, e ele roda de
novo (`graph.EVIDENCIA_REPETICOES`, padrão 2, com `graph.EVIDENCIA_PAUSA_S`, padrão 20 s, entre uma e outra).
Esgotadas as repetições, o job falha marcado como infraestrutura (`falha_infra`): num projeto, o item segue com o mesmo
job e não gasta tentativa, o projeto para, e o Retomar (do projeto ou do job) refaz o job de onde parou.

O job de item que falha por tempo ou pela máquina (o agente morto com `-9`, o passo sem resposta do worker, o sandbox que
não subiu, disco cheio, o 502/503/504 do IdP ou do Control Plane do tenant subindo, ou uma exceção da esteira fora de um
passo, como no reinício do orquestrador) não gasta tentativa nem para o projeto: o item volta para a fila, e a próxima tentativa parte do
checkpoint da anterior (a mesma base e o patch dela), com o aviso no prompt de continuar de onde ela parou. Depois de
`projetos.TEMPO_MAX` (padrão 3) seguidas, só o item para (**parado**, por tempo): os outros seguem, e quando só
falta ele (ou o que depende dele) o projeto para com o motivo. O Retomar do projeto devolve o item com a contagem zerada,
ainda a partir do checkpoint da última tentativa. Logo depois de o orquestrador subir (ou de uma réplica virar
líder), o lease fica em carência por `leases.LEASE_S`: os workers voltam a mandar o sinal dos passos em segundos, e o
passo que seguia rodando na máquina não é dado como perdido (DW3, 03/11: o reboot do operador derrubou cinco jobs).

O Retomar de um job de uma tentativa anterior de um item de projeto faz o item adotar esse job: o projeto não despacha
outro, e o item fica feito quando ele entrar. O job atual do item, se ainda havia um, fica nas tentativas como
`substituido`, sem contar.

**Retomar nos gates**: o job que parou nos gates (`gates_failed`) tem o botão "Retomar nos gates" (o mesmo
`POST /api/jobs/{id}/retry`). Ele volta nos gates com o código dele, e o worker traz a principal de agora antes de
rodá-los; plano e código não rodam de novo. É o caso do teste com limite apertado que a main corrigiu depois. Num item de
projeto, o item adota o job sem gastar tentativa, e a execução nova que o projeto já tinha aberto para o item é
cancelada. Sem o Retomar, a tentativa nova do item que vem depois de um `gates_failed` parte do checkpoint dele (a mesma
base e o patch, sobre a principal de agora), e o prompt avisa que o código está pronto e que os gates rodam primeiro.
O `retry` aceita `nota` (vira nota do gerente) e `mais_fixes`: num `gates_failed`, nota sem `mais_fixes` vale uma
correção, porque só os gates de novo não leriam a nota.

**O ambiente dos cenários (Gate 3)**: os cenários rodam no ambiente do projeto (`vvbuilder`) e, quando o workspace não o
tem, no `local` (ou no primeiro), sem gravar nada no repositório. O `--var` do `vvpost run` vai para cada variável que um
conector ou fluxo usa na `baseUrl` (`{{RESERVAS_URL}}`), além do `BASE_URL`: o CLI só troca a variável que o ambiente
declara, e não resolve `{{VAR}}` dentro do valor de um ambiente (`ambiente_gate.py`). A falha que é do ambiente dos
cenários (o ambiente que não existe, `INVALID_URL`, a conexão recusada numa porta local que não é a da aplicação do job)
para o job como infraestrutura (`falha_infra.py`), sem o Fixer.

**Saída 143 e cancelamento**: a CLI que sai com 143 sem o worker ter parado nada (o agente matou o próprio processo com um
`pkill`) repete o passo uma vez, da mesma sessão (`agents.RETOMADA_143`). No cancelamento, o worker grava o aviso
`CANCELAR` na pasta do job e dá `sandbox.CANCEL_GRACA_S` (20 s) para o passo parar a CLI e registrar a execução antes de
parar o contêiner; sem o `result` do Claude Code, o registro leva o uso somado das mensagens e o orquestrador estima o
custo pela tabela de preços.

**A principal que andou no meio do job**: antes do Coder, do Fixer e dos gates, o worker busca a principal. Se ela
andou, o trabalho do job (sem commit) vai para a ponta dela. Quando não aplica limpo porque a principal mudou os mesmos
trechos, o trabalho entra em três vias sobre a ponta: o que o git junta sozinho fica junto, e o que conflita fica com os
marcadores. Os arquivos com conflito ficam anotados na pasta do job (`.conflitos-da-principal.json`). O Coder e o Fixer
recebem o aviso antes da tarefa, e os gates param no Gate 0 (`merge_conflicts`) enquanto houver marcador, sem rodar a
suíte. Assim o conflito se resolve na base certa, em vez de o job seguir na principal velha até a entrega. Só o
trabalho que nem em três vias entra (um arquivo que a principal apagou, ou um binário que os dois lados mudaram) segue da
base, e o conflito sai na entrega. A rodada em que o Fixer resolve o conflito conta no teto de rodadas do job.

A auditoria na trilha central só roda para repositório com projeto no VVPost (o do painel ou o do `tenant.json`): sem
ele, a chave seria o nome do repositório, de que a identidade do worker não é membro, e o Control Plane responde 403.

### O portão: chaves e saída

O portão (`worker/vvbuilder_worker/gateway.py`) é um servidor HTTP no worker, na porta `VVBUILDER_GATEWAY_PORT` (padrão
8399), visto pelo sandbox no nome `VVBUILDER_SANDBOX_GATEWAY_HOST`. Ele faz duas coisas:

- **Troca o token do job pela chave.** Cada variável de chave que o worker tem (`ANTHROPIC_API_KEY`,
  `CLAUDE_CODE_OAUTH_TOKEN`, `OPENAI_API_KEY`, `CODEX_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_API_KEY`,
  `GOOGLE_GENERATIVE_AI_API_KEY`, `OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, `OPENCODE_API_KEY`; esta também sai do
  `opencode auth login` do worker) chega ao sandbox com o token do job
  (`vvb-…`) no lugar do valor, e o endereço de cada API aponta para o portão: `ANTHROPIC_BASE_URL` = `<portão>/anthropic`,
  `OPENAI_BASE_URL` = `<portão>/openai/v1`, `GOOGLE_GEMINI_BASE_URL` = `<portão>/gemini`, `OPENROUTER_BASE_URL` e
  `DEEPSEEK_BASE_URL`. O portão acha o token onde a CLI pôs a chave (`x-api-key`, `Authorization: Bearer`,
  `x-goog-api-key` ou `?key=`), põe a chave real e repassa a resposta como chega, com streaming. Token que não é de um
  job vivo leva 401; provedor sem chave no worker, 502. O token morre com o sandbox do job. Como a chave colada no
  painel vai para o ambiente do processo do worker, o portão usa a do painel antes da do `.env`, sem reiniciar nada.
  As rotas `/visao`, `/web` e `/audio/<token>` são o mesmo desenho para o que não é um provedor de modelo: o MCP do
  sandbox manda o pedido, o portão aplica as regras (`visao.py`, `web.py`, `audio.py`: teto por passo, só os formatos e
  tamanhos certos) e chama a API com a chave do worker (`ELEVENLABS_API_KEY`, `SUNO_API_KEY`).
- **É a única saída para a internet.** Como proxy (`CONNECT` e HTTP simples), só deixa passar os hosts da lista:
  os registros de pacotes das stacks que os gates rodam (`registry.npmjs.org`, `registry.yarnpkg.com`,
  `repo.yarnpkg.com`, `api.nuget.org`, `*.nuget.org`, `pypi.org`, `files.pythonhosted.org`), os downloads do GitHub
  que o npm usa (`codeload.github.com`, `objects.githubusercontent.com`), o Control Plane e o IdP do tenant quando
  ficam fora da máquina (o host de `TENANT_CP_URL`, `TENANT_TOKEN_URL` e `VVPOST_SERVICE_CONTROL_PLANE`), o catálogo de
  modelos que o OpenCode baixa ao começar (`models.dev`, `models.opencode.ai`) e o que vier em `VVBUILDER_EGRESS_ALLOW`. O resto leva 403 e uma linha `[gateway] saída recusada para <host>` no log do worker: um
  prompt injetado não manda o código para um host qualquer.

`VVBUILDER_EGRESS_ALLOW` é uma lista separada por vírgula, com curinga de shell (`*.empresa.com,api.parceiro.com.br`).
Repositório que baixa de outro lugar nos gates (um registro privado, um CDN de binários) precisa dele.
`VVBUILDER_GATEWAY_ORIGINS` (`anthropic=https://llm.empresa.com,openai=…`) manda um provedor para um proxy corporativo ou
um endpoint próprio. O portão sai pelo `HTTPS_PROXY` da máquina, se houver (respeitando o `NO_PROXY`).

O OpenCode não lê `ANTHROPIC_BASE_URL` e afins em todos os provedores (o do DeepSeek ignora `DEEPSEEK_BASE_URL` e iria
direto para `api.deepseek.com`, que o sandbox recusa). Por isso a configuração de cada execução dele (`OPENCODE_CONFIG`,
fora do repositório) traz o `baseURL` de cada provedor apontando para o portão: `anthropic`, `openai`, `google`,
`openrouter` e `deepseek`.

### Modos e variáveis

`VVBUILDER_SANDBOX=auto` (padrão) liga o sandbox quando o Docker responde e a pasta do job é montável; `docker` exige
(sem Docker o passo falha, e é o padrão na máquina do operador, em `vvinfra`); `processo` volta ao modo antigo, sem
isolamento de arquivos nem de rede, mas com as chaves fora do ambiente do agente: ele também fala com os modelos pelo
portão, em `127.0.0.1`. No `auto` sem Docker, o worker avisa no log que roda sem sandbox. O login montado das CLIs
(`~/.claude`, `~/.codex`, `~/.gemini`, `~/.local/share/opencode`) não entra no sandbox: use as chaves (ou o
`CLAUDE_CODE_OAUTH_TOKEN`) no `.env` ou no painel.

| Variável | Padrão | O que é |
| --- | --- | --- |
| `VVBUILDER_SANDBOX` | `auto` | `auto`, `docker` ou `processo` |
| `VVBUILDER_SANDBOX_IMAGE` | a do worker | Imagem do sandbox |
| `VVBUILDER_SANDBOX_VOLUME` ou `VVBUILDER_SANDBOX_DATA_HOST` | — | O volume do `/data` do worker, ou a pasta dele na máquina; o sandbox monta só `work/job-<id>` |
| `VVBUILDER_SANDBOX_ATTACH` | — | O contêiner que entra em cada rede de job (o portão e o tenant) |
| `VVBUILDER_SANDBOX_GATEWAY_HOST` | `127.0.0.1` | Nome do portão visto do sandbox |
| `VVBUILDER_SANDBOX_FORWARD` | — | Portas do tenant no loopback do sandbox (`8080=tenant-net:8080,8180=tenant-net:8180`) |
| `VVBUILDER_SANDBOX_RUNTIME` | runc | `runsc` para o gVisor |
| `VVBUILDER_SANDBOX_MEMORY`, `_CPUS`, `_PIDS` | `6g`, `2`, `2048` | Limites do contêiner |
| `VVBUILDER_SANDBOX_LIMITES` | — | Limites por passo (`plan,code=1.5g/0.5;gates=4g/2`); o passo que não aparece usa os de cima |
| `VVBUILDER_AJUSTE` | `observar` | Ajuste adaptativo dos CPUs por passo: `observar` (mede e recomenda), `aplicar` (`docker update --cpus`) ou `0` |
| `VVBUILDER_DISCO_FOLGA_GB` | 30 ou 15% do disco | Abaixo disso livre, o worker não pega passo novo e o painel avisa |
| `VVBUILDER_BUILD_CACHE_GB` | `20` | Build cache do Docker que a faxina mantém |
| `VVBUILDER_RETENCAO_DIAS`, `_PR_DIAS` (orquestrador) | `2`, `14` | Dias que a pasta de um job terminado fica no worker (com PR aberto, o segundo) |
| `VVBUILDER_GATEWAY_PORT` | `8399` | Porta do portão |
| `VVBUILDER_EGRESS_ALLOW` | — | Hosts a mais na saída |
| `VVBUILDER_GATEWAY_ORIGINS` | — | Outra origem por provedor |

### Ambiente por workspace (modo local)

No modo local (uma pessoa, uma máquina, `TENANT_ENABLED=false`), o repositório pode pedir `"sandbox": "workspace"` no
`vvbuilder.json` (`worker/vvbuilder_worker/workspace.py`). O que é caro de montar e não muda de um job para o outro fica
numa pasta do repositório, `<WORKER_DATA>/workspace/<repo>`, montada no sandbox de cada job no mesmo caminho:

| O que fica | Como |
| --- | --- |
| Caches de download | npm, Yarn, pnpm, pip, uv, NuGet, Go, Gradle, Maven, Cargo e o `XDG_CACHE_HOME` apontam para `cache/`, no lugar do `HOME` do job, que começa vazio. `node_modules` e `.venv` continuam na pasta do job: o que fica mais rápido é o download |
| Navegadores | `PLAYWRIGHT_BROWSERS_PATH` aponta para `pw-browsers/`, com os links da imagem e o que um `playwright install` baixou |
| Postgres | O cluster do `services.postgres` é criado uma vez (`pg/`) e ligado nos gates; o banco da rodada é apagado e criado de novo, e o cluster é desligado no fim. Uma trava (`flock`) dá o cluster a um job por vez: o outro usa um descartável, como antes |
| Git | Um espelho da principal (`espelho.git`), que o clone de cada job usa como referência (`--reference-if-able --dissociate`): da origem vem só o que falta, e a pasta do job não depende do espelho |

Cada job continua com a pasta dele (o worktree) e o contêiner dele, que reinicia antes de cada passo: nenhum processo
passa de um job para outro nem do agente para os gates. O que fica são arquivos. Com o tenant ligado (vários clientes
na mesma máquina) a opção é recusada com aviso no log e o job roda por job, porque a pasta é dividida entre os jobs do
repositório.

`sandbox.IDLE_S` não mexe na pasta: ele tira o contêiner parado, e a pasta fica para o próximo. A faxina de hora em hora
apaga a pasta do repositório que nenhum job usou há `workspace.DIAS` dias (14), nunca com o Postgres dela em uso.

Quanto se ganha depende de onde o tempo vai. `scripts/tempo_ambiente.py --url <orquestrador>` lê os logs dos últimos
jobs e separa sandbox, preparo, serviços, preparação e subida da aplicação. Numa amostra local (contêiner Linux, sem o
portão): `npm ci` do backoffice da Une Vie em 13,7 s com o cache vazio e 12,3 s com ele cheio; `pip install` do
orquestrador em 11,4 s e 6,2 s; o Postgres em 0,59 s (initdb e subida) e 0,16 s reaproveitado. O ganho cresce quando o
download passa pelo portão, quando há navegadores a baixar e em disco lento (Docker no WSL).

### Prévia por Compose e teste do Dockerfile

A prévia do projeto (`preview.py`) e o teste do Dockerfile (`verification.healthcheck`) constroem e sobem o código do
cliente fora do sandbox do job, porque precisam de imagem e de rede própria. Nada disso roda no kernel da máquina
(`previa_isolada.py`):

| Parte | Como fica |
|---|---|
| Build | Um BuildKit descartável por build (`vvb-build-*`, imagem fixada pelo digest), com `--runtime=runsc` (ou o `VVBUILDER_SANDBOX_RUNTIME`, quando não é o runc), sem rede, sem montagem do host, 2 GB, 2 CPUs e 1024 processos; as capabilities e o seccomp desligado (o runc lá dentro precisa do keyctl) valem só no kernel do gVisor, cujo filtro contra o kernel da máquina continua. Os `RUN` rodam lá dentro, sem rede (com `/etc/vvbuilder/allow-build-network`, o BuildKit fica na rede padrão). Removido ao fim; a faxina de cada minuto colhe o que sobrou de um worker que caiu |
| Imagens base | O Docker da máquina baixa as do `FROM` e do `COPY --from=` (só `FROM imagem [AS nome]`, sem opções nem variáveis) e entrega ao BuildKit pelo `docker save`, como contexto nomeado: o build não fala com o registro |
| Imagem pronta | Volta ao Docker da máquina só como dado (`docker load`) |
| Contêineres | A aplicação, os auxiliares e o proxy da porta local sobem com o mesmo runtime. Sem o DNS embutido do Docker (o gVisor não o alcança), cada serviço tem `--ip` fixo numa sub-rede explícita e os nomes dos outros por `--add-host`, que valem depois de parar e iniciar; o proxy entra nas duas redes antes de iniciar |
| Sem o runtime | A prévia e o teste falham com o aviso de instalar o runsc (`runsc install`); nunca caem no runc calados. `/etc/vvbuilder/preview-on-host` na imagem do worker volta ao build no Docker da máquina, só para quem roda o próprio código num Docker sem gVisor (Docker Desktop) |

### Disco do worker

O worker cuida do próprio disco (`worker/vvbuilder_worker/disco.py`), para ele não lotar com o tempo (o do PC do DW3
chegou a 572 GB):

- **Pastas de job:** a de um job terminado há mais de `VVBUILDER_RETENCAO_DIAS` (2; com PR aberto que o VVBuilder não
  viu entrar, `main.RETENCAO_PR_DIAS`, 14) sai do volume. A mídia da evidência (`evidencias/midia` e as capturas)
  fica em `evidencias/job-<id>/`. Um passo novo do job refaz a pasta do checkpoint ou do clone.
- **Docker**, no boot (a atualização) e a cada 6 h: os sandboxes parados com o rótulo do VVBuilder, as versões antigas das
  imagens do VVBuilder que nenhum contêiner usa (`disco.NOSSAS`: worker, orquestrador e as montadas com os kits, também
  com os nomes que o worker já teve), as imagens sem tag e o build cache acima de `VVBUILDER_BUILD_CACHE_GB`. Em cada
  repositório, a tag com menos de `disco.IMAGEM_MIN_H` horas (24) e a mais recente fora de uso ficam: a recém-construída
  para a troca ainda não tem contêiner. O log da faxina lista o que saiu e o que ficou por ser recente.
  Nenhum volume sai (ROM, BIOS, Ghidra e os dados ficam).
- **Folga:** com menos de `VVBUILDER_DISCO_FOLGA_GB` livres, as faixas não pegam passo novo, os que rodam terminam e a
  faxina roda logo; o painel mostra o aviso em Máquinas. O disco livre e o uso por categoria vão em `carga.disco` de cada
  worker no `/api/state`.

O Compose deste repositório já liga tudo (rede de cada job presa ao `tenant-net`). A máquina adicionada pelo painel
(`/builder/install`) sobe o worker com o socket do Docker e as variáveis do sandbox, presas ao próprio contêiner do
worker.

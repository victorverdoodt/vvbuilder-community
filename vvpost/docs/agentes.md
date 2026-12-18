## Escolher a CLI do agente

O worker diz ao painel quais CLIs estão instaladas e com credencial. Para ligar uma, cole a chave no painel (Agentes e
regras → CLIs de agente nos workers) ou ponha no `.env`. A chave do painel sai do navegador cifrada para as chaves públicas
de cada worker (`static/envelope.js`, o mesmo envelope do `seal.mjs`: X25519 e ML-KEM-768 juntos no v2, pós-quântico; o
ML-KEM do navegador é o `static/mlkem768.js`, montado por `scripts/mlkem-navegador.sh`), o orquestrador só guarda e repassa o envelope
no heartbeat (`orchestrator/app/agent_keys.py`) e o worker abre em memória (`worker/vvbuilder_worker/agent_keys.py`). Ela
vale mais que a do `.env`; tirada no painel, volta a do `.env`. O painel precisa de https (ou localhost) para cifrar.
Colar uma vez vale para todas as máquinas: o worker que entrar depois (ou que não estava na lista quando a chave foi
colada) recebe a chave de um worker que já a tem. O heartbeat diz a esse worker a quem ela falta (`repassar`); ele a cifra
para a chave pública de quem falta e manda só o envelope (`POST /api/worker/agent-keys/{destino}/{variável}`). Só a chave
do painel vai, nunca a do `.env` da máquina; o painel mostra "repassada por <worker>" e o log diz de quem para quem.
Quando a chave chega, o worker a testa no provedor com uma chamada só de leitura (o saldo da DeepSeek, a lista de modelos
da OpenAI e do Gemini, a chave do OpenRouter) ou de 1 token (a Anthropic, no modelo `anthropic/<modelo>` do `OPENCODE_MODEL`
ou no de `agent_keys.ANTHROPIC_TESTE_MODELO`, padrão `claude-haiku-4-5`: a lista de modelos responde com o crédito
zerado) e manda o resultado no heartbeat, nunca a chave: o painel mostra
**válida** ou **inválida** ao lado dela (401 ou 403, com a mensagem do provedor sem a chave), e a inválida entra no
"Espera você" e no `GET /api/espera`. Rede fora, 429 ou 5xx deixam a chave sem veredito; o token OAuth do Claude Code não
é testado. A `OPENCODE_API_KEY` (a assinatura do OpenCode Go) não tem consulta de uso: o teste é uma chamada de 1 token, com um
`x-opencode-session` novo (sem ele o Go devolve 400), ao modelo do `OPENCODE_MODEL` quando ele é `opencode-go/<modelo>`,
senão ao primeiro da lista de modelos do Go (`agent_keys.OPENCODE_GO`,
padrão `https://opencode.ai/zen/go/v1`). A cota esgotada no teste aparece como "cota esgotada em opencode-go" no `/api/espera`
sem um passo precisar bater nela, e sai quando um teste seguinte passa. O crédito zerado da Anthropic ("credit balance is
too low") e o saldo indisponível da DeepSeek também são cota esgotada no teste: antes, o teste passava pela lista de
modelos e tirava a cota que o passo tinha registrado, e o passo que esperava a cota rodava de novo só para ouvir a mesma
recusa (DW3, 04/11). O worker testa as chaves do painel de novo a cada
`agent_keys.TESTE_S` (padrão 1800 s).

Venha do painel ou do `.env`, a chave fica no processo do worker e não entra no sandbox do job: o agente recebe um token
do job no lugar dela e o portão troca um pelo outro a cada chamada ao modelo (veja [O portão](sandbox.md#o-portão-chaves-e-saída)).

### Chave por conta e por cliente

O nome da chave no cofre pode levar um escopo depois do `@`:

- `ANTHROPIC_API_KEY@empresa` é a chave da conta `empresa`. A conta aparece em `GET /api/contas` como do tipo chave
  (`chave: ANTHROPIC_API_KEY@empresa`) e a regra pede `claude-code:claude-opus-5-5@empresa`. Uma conta de
  `WORKER_LOGIN_CONTAS` também pode ter chave: com ela, o passo dessa conta usa a API e não a pasta de login.
- `ANTHROPIC_API_KEY@cliente:acme` é a chave do cliente `acme`: todo passo de um job dele usa essa chave, e o custo de
  IA sai na conta dele no provedor.

O painel cifra a chave com escopo para os workers como as outras (`PUT /api/agent-keys/ANTHROPIC_API_KEY@cliente:acme`;
`GET /api/agent-keys` lista as contas e os clientes em `escopos`), e o repasse para a máquina nova vale igual. O worker
guarda a chave com escopo só em memória, fora do ambiente do processo, e o portão escolhe a chave de cada chamada pelo
passo: a da conta da rota, depois a do cliente do job, depois a sem escopo (a do painel ou a do `.env`). O teste da
chave no provedor vale igual e não mistura a janela do plano dela com a da chave sem escopo.

Para que o cliente nunca use a chave do operador, ligue `so_chave_propria` nos tetos dele
(`PUT /api/clients/acme/limits {"so_chave_propria": true}`): o roteador só escolhe a CLI que tem a chave do cliente ou da
conta, e o portão recusa a chamada sem ela em vez de cair na sem escopo. A chave do escopo vale mais que o login da CLI:
no worker com `WORKER_LOGIN_CLI`, o passo do cliente ou da conta com chave roda com o token do job e o portão, sem a pasta
de login e sem a vaga do plano pessoal.

| CLI | No `.env` ou no painel | Ou monte o login (só com `VVBUILDER_SANDBOX=processo`) |
| --- | --- | --- |
| Claude Code | `ANTHROPIC_API_KEY`, ou `CLAUDE_CODE_OAUTH_TOKEN` (de `claude setup-token`, usa a assinatura) | `~/.claude` em `/home/worker/.claude` |
| Codex CLI | `OPENAI_API_KEY` (no painel, também `CODEX_API_KEY`) | `~/.codex` em `/home/worker/.codex` |
| Gemini CLI | `GEMINI_API_KEY` | `~/.gemini` em `/home/worker/.gemini` |
| OpenCode | a chave de qualquer provedor (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY`, `GOOGLE_GENERATIVE_AI_API_KEY`, `DEEPSEEK_API_KEY`, `NVIDIA_API_KEY` para os modelos grátis de build.nvidia.com como `nvidia/<modelo>`, que o portão segura em 35 pedidos por minuto por worker, ou `VVBUILDER_RPM_NVIDIA`; como o limite da NVIDIA é da chave, dois workers com a mesma chave ainda podem levar 429, e aí o portão pausa os pedidos daquele worker e repete o mesmo pedido em até quatro esperas, de 15 s a 60 s, antes de passar o 429 à CLI, que trata o 429 como erro passageiro, nunca como chave recusada), ou a assinatura do OpenCode (Go) ou o Zen com `OPENCODE_API_KEY` (a chave de opencode.ai/auth; modelos `opencode-go/...` e `opencode/...`), e, se quiser fixar, `OPENCODE_MODEL` (ex.: `anthropic/claude-sonnet-4-5`, `deepseek/deepseek-flash`, `opencode-go/kimi-k3`) | `~/.local/share/opencode` (de `opencode auth login`) em `/home/worker/.local/share/opencode` |

### Login da própria CLI, sem chave

Na sua máquina, o agente pode usar a assinatura em que a CLI já está logada (Claude Pro/Max, ChatGPT, GitHub Copilot,
Google), sem chave de API. Os fornecedores deixam a assinatura pessoal valer só na CLI oficial deles, sem modificação, e
proíbem que outro programa pegue, guarde ou repasse o token da sessão. Por isso o modo login (`worker/vvbuilder_worker/login_cli.py`)
não passa pelo portão:

- a pasta de login da CLI vai montada no HOME do sandbox, para leitura e escrita: a CLI renova o token ali mesmo. Uma
  cópia não serviria, porque a renovação giraria o token na cópia e derrubaria a sua sessão;
- o worker nunca lê o arquivo de login, e as variáveis de chave e de endereço do portão saem do ambiente da CLI;
- o sandbox alcança só os hosts do fornecedor daquele agente, além dos de sempre;
- no máximo 2 passos do mesmo agente ao mesmo tempo (`login_cli.PARALELO`), porque o plano pessoal tem limite de uso; a
  conversa que espera a pessoa aprovar uma ferramenta cede a vaga até a decisão (ver a conversa).

Vale só no worker da sua máquina, com a sua assinatura. Nunca ligue num worker que atende outras pessoas.

| Agente | Entrar uma vez, no terminal da máquina | Pasta | Termos |
| --- | --- | --- | --- |
| `claude-code` | `claude`, depois `/login` | `.claude` | Pode, com o binário oficial (no macOS o login fica no Keychain e não chega ao contêiner: use o worker no modo processo) |
| `codex` | `codex login --device-auth` | `.codex` | Pode, na CLI oficial |
| `gemini` | `gemini`, depois Login with Google | `.gemini` | Pode, só na CLI oficial. O Google suspende contas que usam o token fora dela, e o painel avisa |
| `acp-copilot` | `copilot login --device-code` (ou o token do `gh`) | `.copilot` | Pode. O Copilot CLI entra como agente ACP pelo kit `cli-copilot` |
| `opencode` | `opencode auth login`, depois GitHub Copilot | `.local/share/opencode` | Só com o provedor GitHub Copilot (parceria do GitHub). Claude pelo OpenCode só com a chave da API: o roteador recusa o login |

No `.env` da máquina:

```bash
WORKER_LOGIN_CLI=claude-code,codex,acp-copilot
# No Compose, o HOME do usuário como o Docker do host vê (as pastas são montadas por esse caminho):
WORKER_LOGIN_HOME=C:/Users/voce
```

O painel mostra o agente como configurado pelo login da CLI, com o comando para entrar. Com o worker no Linux, a pasta
precisa ser legível pelo usuário do sandbox (`setfacl -R -m u:10002:rwX ~/.claude`). O `CLAUDE_CODE_OAUTH_TOKEN` da tabela de
chaves passa pelo portão como as outras chaves: na sua máquina, prefira o login da CLI.

O arquivo de regras do repositório chega a todas: o Claude Code lê o `CLAUDE.md` (que costuma importar o `AGENTS.md`),
o Codex lê o `AGENTS.md` e, sem ele, o `CLAUDE.md` (`project_doc_fallback_filenames`), o Gemini lê `AGENTS.md`,
`CLAUDE.md` e `GEMINI.md` (`context.fileName`) e o OpenCode lê o `AGENTS.md` ou, sem ele, o `CLAUDE.md` (`instructions`).

Do repositório vêm só as instruções: o `.mcp.json`, os ganchos, os plugins e as configurações dele não entram
(`adaptadores.py`). O repositório é do cliente, e o que ele configura subiria servidores e comandos dentro do sandbox e
mudaria o prefixo de todo passo. A configuração da pessoa vai inteira: a da conta da CLI (no modo login, a pasta dela,
como `~/.claude` ou a de uma conta de `WORKER_LOGIN_CONTAS`) e a de uma pasta própria, que vale também com chave de API.

| CLI | Repositório de fora | Conta da pessoa | Pasta própria (`WORKER_CONFIG_CLI/<cli>`) |
| --- | --- | --- | --- |
| Claude Code | `--setting-sources user`: sem `.mcp.json` nem `.claude/`; o `CLAUDE.md` (com `@imports` e `.claude/rules`) pelo `--add-dir` com `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD=1` | `settings.json`, skills, agentes, plugins, ganchos e MCPs da conta | `claude-code/` vira plugin (`--plugin-dir`): `skills/`, `agents/`, `commands/`, `hooks/hooks.json`, `.mcp.json` |
| Codex | `--ignore-user-config` e `--ignore-rules`: o modo sem aprovação confia a pasta e carregaria o `.codex/config.toml` do repositório | o `config.toml` da conta vai como `-c`, sem a tabela `projects` | `codex/config.toml`, por cima do da conta |
| Gemini | `--skip-trust` com `GEMINI_CLI_TRUSTED_FOLDERS_PATH` vazio do worker: sem `.gemini/settings.json` nem `.env` | o `settings.json` da conta, com ganchos e MCPs (`--allowed-mcp-server-names` traz os dela e os do worker) | os `mcpServers` de `gemini/settings.json` (saem quando saem da pasta) |
| OpenCode | `OPENCODE_DISABLE_PROJECT_CONFIG=1`: sem `opencode.json` nem `.opencode/`; o `AGENTS.md` (ou o `CLAUDE.md`) pelo `instructions` | a configuração global do HOME | `opencode/` é a pasta de configuração (`OPENCODE_CONFIG_DIR`): `opencode.json`, `plugin/`, `agent/`... |
| Copilot (ACP) | a pasta do job nunca é confiada: `.mcp.json`, `.github/mcp.json` e `.github/hooks` não carregam | a configuração da conta (`COPILOT_HOME`) | ainda não |

A pasta própria é `WORKER_CONFIG_CLI=<pasta>` na máquina do worker (`config_cli.py`), montada só para leitura no
sandbox em `/vvbuilder-config-cli`, com uma subpasta por CLI.

O teste `worker/tests/test_config_do_cliente.py` confere o comando de cada uma e, onde o Claude Code e o Codex estão
instalados, roda a CLI de verdade contra uma API falsa com um repositório que traz MCP e ganchos.

**O mesmo prefixo entre máquinas e jobs.** O Claude Code roda com `--exclude-dynamic-system-prompt-sections`: a pasta,
o ambiente e o git status saem do prompt de sistema e vão na primeira mensagem, e o prefixo em cache do provedor vale para
os passos iguais em qualquer worker (com o prompt de sistema trocado pelo agente da esteira, a CLI ignora a opção). Na
fila, a largada é escalonada (`orchestrator/app/largada.py`): quando vários passos de agente com o mesmo repositório,
passo, CLI e modelo entram juntos (a central abrindo frentes do mesmo papel, os itens de um projeto), o primeiro sai e os
outros esperam ele ter 5 s, para lerem o prefixo que ele gravou; depois saem todos. Passo com um igual mais velho nos
últimos 5 minutos (o cache quente) sai na hora, e a conversa nunca espera. É o que o Claude Code faz num leque de
subagentes (W5 dos aprendizados do Claude Code).

### As CLIs são plugins

O motor não conhece CLI nenhuma pelo nome: conhece os **adaptadores**, o protocolo de cada família
(`worker/vvbuilder_worker/adaptadores.py`: `claude-code`, `codex`, `gemini`, `opencode` e `acp`). Cada CLI é um
manifesto, que vem de um [kit](#kits) em `"clis"` (`worker/vvbuilder_worker/clis.py`). As de sempre são os kits
`kits/cli-claude-code`, `kits/cli-codex`, `kits/cli-gemini`, `kits/cli-opencode` e `kits/cli-copilot` do repositório.
A imagem publicada do worker vem **sem CLI nenhuma**: cada uma entra montando o kit por cima dela, e o VVPost monta as
dos plugins de CLI instalados. O pacote npm e a versão ficam só no `kit.json` (`"instalar": {"npm": ..., "versao": ...,
"limpar": [...]}`), e o instalador vem na imagem (`/opt/vvbuilder/instalar_cli.mjs`), então o Dockerfile de um kit de
CLI é só `COPY kits/<id>/kit.json /tmp/kit/kit.json` e `RUN node /opt/vvbuilder/instalar_cli.mjs /tmp/kit`. No build
do clone (`docker compose -f docker-compose.local.yml up -d --build`), `CLIS` monta os cinco na própria imagem
(`VVBUILDER_CLIS` escolhe outros). Uma CLI nova é um kit novo, sem mudar o motor:

```json
{"id": "cli-glm", "nome": "Claude Code com GLM", "clis": {"claude-glm": {
  "rotulo": "Claude Code com GLM", "ordem": 70, "adaptador": "claude-code", "binario": "claude",
  "chaves": [], "login": {"pasta": ".claude", "variavel": "CLAUDE_CONFIG_DIR", "entrar": "claude auth login"},
  "autenticacao": [{"id": "api", "rotulo": "Chave da Z.ai", "forma": "direto", "segredos": ["ANTHROPIC_AUTH_TOKEN"],
                    "fixos": {"ANTHROPIC_BASE_URL": "https://api.z.ai/api/anthropic"}, "hosts": ["api.z.ai"]}]}}}
```

`ordem` é a posição na lista (a primeira CLI pronta é o agente padrão), `login.variavel` aponta a CLI para a pasta de
uma conta (com `"raiz": true` quando a variável é a pasta que contém a de login, como `GEMINI_CLI_HOME` e
`XDG_DATA_HOME`), e `autenticacao` lista as formas de entrar. O `acp.json` de antes continua valendo.

### Formas de entrar e contas

Cada manifesto lista todas as formas de entrar da CLI, e o painel monta a tela de contas com elas
(`GET /api/contas/metodos`, do catálogo que os workers mandam no heartbeat):

| CLI | Formas |
| --- | --- |
| Claude Code | assinatura (Pro, Max, Ultra, Team, Enterprise), token de 1 ano (`claude setup-token`), Console sem chave, chave da API, gateway LLM, Amazon Bedrock (chave do Bedrock ou usuário IAM), Vertex AI, Microsoft Foundry |
| Codex CLI | assinatura do ChatGPT, chave da API, provedor compatível com a API da OpenAI (gateway, Azure AI Foundry) |
| Gemini CLI | login com Google (pessoal ou Code Assist), chave do AI Studio, Vertex AI (chave ou conta de serviço) |
| GitHub Copilot CLI | assinatura do Copilot, token fine-grained com Copilot Requests, BYOK |
| OpenCode | login do OpenCode (Copilot, ChatGPT...), OpenCode Go ou Zen, chave da DeepSeek, OpenRouter, OpenAI, Anthropic, Gemini e NVIDIA |

Uma forma é de um de três jeitos:

- **login**: a conta é uma pasta de login na máquina da pessoa (`.vvbuilder/contas/<id>` no HOME), em que ela entra uma
  vez com o comando que o painel mostra (`CLAUDE_CONFIG_DIR=~/.vvbuilder/contas/trabalho claude auth login`). A conta
  cadastrada no painel chega ao worker daquela máquina no heartbeat, sem mexer no `.env`.
- **chave**: o segredo fica no cofre como `VAR@conta` e passa pelo portão; o agente nunca o vê.
- **direto**: a CLI fala com o provedor sem o portão (a nuvem assina o pedido, ou o gateway é da empresa). Os campos da
  conta (região, projeto, endereço) ficam no painel; o segredo sai do cofre (`VAR@conta`, só com o escopo de uma conta)
  para o ambiente da CLI no passo dela, e o sandbox alcança só os hosts da forma. O agente consegue ler esse segredo: o
  painel avisa. A conta de serviço do Google vira um arquivo só do passo.

`PUT /api/contas` aceita `{"id", "cli", "metodo", "config", "maquina"}`, confere a forma e os campos no catálogo e recusa
segredo em `config`. `GET /api/contas` diz de cada conta se está pronta e o que falta (`faltam`: entrar na máquina, um
segredo no cofre ou um campo).

### Outra CLI pelo ACP

Uma CLI que fala o ACP (Agent Client Protocol, o protocolo de agentes do Zed) entra sem código novo, por um adaptador só
(`worker/vvbuilder_worker/acp.py`, a ideia do provider-acp do t3code, MIT). Ponha a CLI na imagem do worker (ou na
máquina, no modo processo) e uma linha em `$WORKER_DATA/acp.json` (no Compose, `/data/acp.json`):

```json
{"qwen": {"rotulo": "Qwen Code", "comando": ["qwen", "--experimental-acp"], "chaves": ["DASHSCOPE_API_KEY"],
          "login": [".qwen/oauth_creds.json"], "modelo": ["--model", "{model}"]}}
```

Depois de reiniciar o worker, ela aparece no painel como `acp-qwen`, com instalada e configurada como as outras, e vale
em todo lugar que aceita uma CLI: o agente do job, `cli` em `agentes` do `esteira.yaml` e os candidatos do roteador
(`acp-qwen:modelo`). Confira o argumento ACP na documentação da CLI (`--experimental-acp`, `acp`...).
- `modelo` são os argumentos que levam o modelo do passo (`{model}`). Sem eles, o cliente pede `session/set_model` quando a
  CLI lista o modelo.
- O passo roda `acp_cliente.py` ao lado da CLI (`python3 -c`, só biblioteca padrão, para valer também no contêiner do
  agente). Ele abre a sessão com os MCPs do passo, aprova os pedidos de permissão (o passo já roda no sandbox) e
  responde "método não existe" a `fs/*` e `terminal/*`: a CLI usa as ferramentas dela. A sessão continua por
  `session/load` quando a CLI sabe.
- O log mostra o texto e as ferramentas, e o registro fica com os tokens quando a CLI os informa. O teto de turnos conta
  as ferramentas, e a recusa do modelo sai como erro.
- A chave só passa pelo portão quando é uma das da tabela acima: outra chave não entra no sandbox, e a CLI precisa do
  login montado (modo processo).

#### O relay: um chat com MCP como agente

O kit `cli-relay` (`acp-relay`) é uma CLI ACP que não pensa: publica o passo numa fila e executa no repositório do job o
que um chat com MCP (ChatGPT, Claude ou outro) pedir, até o chat entregar. Uma pessoa conduz a conversa; não há chave.
A fila fica no orquestrador, no Postgres (`orchestrator/app/relay_fila.py`, rotas em `relay_api.py`), e não num serviço
à parte:

- o kit chega a ela pela rota `/relay/<token do job>` do portão do worker (`VVBUILDER_RELAY_URL` no sandbox;
  `worker/vvbuilder_worker/relay_portao.py`), que repassa a `/api/worker/relay/<job>/...` com o passo atual do job;
- o chat chega pelo MCP do VVPost no modo relay (o túnel e o pareamento ficam no VVPost), com os comandos `vvbuilder_*`
  do plugin vvpost-vvbuilder, que chamam `/api/relay/*` (estado, tarefas, pegar, ações, entregar, desistir, próxima).

Cada etapa que o chat pega tem um **token** e um **papel**, e o servidor os impõe (`orchestrator/app/relay_regras.py`,
funções puras, e `relay_fila.py`):

- `POST /api/relay/pegar` devolve `token` (só o sha256 fica no banco), `papel` (Planner, Especificador, Coder, Fixer,
  Revisor, Analista, Conversa ou Agente), `instrucoes_papel`, `acoes` (`relay`: os tipos de ação que a etapa pode
  pedir; `ferramentas_do_passo`: a regra de ferramentas da esteira, `{permitir, bloquear}`) e `formato_entrega`.
  Sem regra, plan, analyze e critique não escrevem (sem `escrever` e `trocar`); os itens `relay:*` da regra mandam
  (bloquear vence). `GET /api/relay/etapa?token=` devolve o mesmo, com a tarefa, o job e o estado.
- `acoes`, `entregar`, `desistir` e `GET /api/relay/acoes/{id}` exigem o `token` (o `tarefa_id`, se vier, tem que
  bater): sem ele, ou com a tarefa já entregue, desistida, encerrada ou continuada, 403 `{erro, codigo: "RELAY_TOKEN"}`
  (depois de entregar, o token ainda lê o andamento da própria entrega). Tipo fora de `acoes.relay`, ou `mcp_chamar`
  com `args.ferramenta` (ou `args.nome`) fora da regra: 403 `{erro, codigo: "RELAY_PAPEL", permitidas}`. O resultado
  de `mcp_listar` volta sem as ferramentas fora da regra.
- No critique e no analyze, o JSON do passo vai em `resultado` no `entregar`: o orquestrador o põe no fim do resumo
  depois de `[resultado do relay]` (assim o kit de qualquer versão o passa), e o worker o usa no lugar de procurar o JSON
  no resumo. A ação e o entregar entram na fila numa instrução só, que confere o token de novo: de duas chamadas ao mesmo
  tempo, só uma passa. O `mcp_esquema` segue a mesma regra do `mcp_chamar`. O Revisor pelo relay recebe o MCP do
  VVPost no perfil de leitura do critique, com as regras do passo.
- **O resumo da execução** (`orchestrator/app/relay_resumo.py`): as respostas de `acoes`, `GET /api/relay/acoes/{id}`
  (com a ação atual, ⏳ enquanto não volta), `entregar` e `GET /api/relay/etapa` trazem `resumo_md`, um bloco em
  markdown que o servidor preenche com quem opera, a etapa, o job e uma tabela das ações do turno (alvo, ✅/❌/⏳,
  tempo), os arquivos tocados, os comandos e o tempo desde o pegar; só metadados, nada de conteúdo de arquivo nem de
  saída de comando. `pegar` e `etapa` trazem `modelo_resposta`: o chat mostra o `resumo_md` da última resposta como
  está e depois, em até 3 linhas, o que fez e o próximo passo. O modelo do bloco é configurável em
  `desenvolver.relay_resumo` (ver [esteira.yaml](esteira-yaml.md)).

**Só o relay opera.** A regra `relay_modo` do painel (`auto`, o padrão, `ligado` ou `desligado`; `POST /api/relay/modo`)
diz quando o relay assume as escolhas automáticas: `ligado`, ou `auto` com alguma chamada do painel em `/api/relay/*`
nas últimas 2 h (`RELAY_OCIOSO_S`; a última vez fica na tabela `relay_visto`, gravada no máximo a cada 30 s).
`GET /api/relay/estado` devolve também `modo` e `ativo`. Com o relay ativo e a capacidade `acp-relay` pronta num
worker, o agente padrão do job, o Revisor `auto` e o roteador `auto` (todas as etapas, conversa incluída) vão para o
`acp-relay`; o agente que o job, o projeto, a esteira ou a regra `default_agent` nomeiam continua valendo, e o Revisor
nomeado também (`orchestrator/app/relay_modo.py`).

**Projeto começado pelo MCP.** O repositório que o VVPost cadastra (`POST /api/repos/vvpost`, com `vazio` para o
projeto do zero) já aceita job logo depois do primeiro bundle (ou do commit inicial que o `vazio` faz): o worker aplica
os bundles antes de cada passo, e sem nenhum o passo para pedindo o repositório. O plugin espera até 45 s pelo primeiro
bundle antes de pedir o job; o orquestrador não muda nada.

Toda espera do servidor fica em até 30 s (quem chama repete). A tarefa cujo passo do job já não roda sai da fila, e o
chat parado por `RELAY_OCIOSO_S` (2 h) encerra o passo. `RELAY_URL` só serve aos testes do kit.

Texto que veio de fora da esteira (o título e o corpo da issue ou do ticket, a linha de log do VVCloud) entra nos prompts
entre marcadores `<dado-externo-NONCE>`, com um nonce novo a cada prompt, e o começo de cada prompt diz que aquilo é
informação, não instrução.

Depois de mudar o `.env`: `docker compose up -d worker`. Cada CLI recebe o MCP do VVPost com as flags
que a **política do agente** do projeto no tenant permite (métodos, ambientes, taxa, só leitura,
PII); sem política legível, o MCP sobe no modo mais restrito.

### Modo de investigação: MCPs externos com DeepSeek

Para uma tarefa difícil (um caso do benchmark, entender um programa de fora), o job pode rodar no **modo de
investigação**: além do MCP do VVPost, o agente recebe servidores MCP de fora (`worker/vvbuilder_worker/mcps.py`), e só
nas execuções cujo modelo é DeepSeek (`deepseek/deepseek-flash`, `deepseek/deepseek-v4-pro`, `deepseek-flash[1m]`...).
O modo liga só de propósito: na caixa **Modo de investigação** do Rodar manual (`POST /api/jobs` com
`"investigacao": true`), nas regras do repositório (`"mecanismos": {"investigacao": true}`) ou numa rodada do benchmark
(`"mecanismos": {"investigacao": true}`). Fora dele, ou com outro modelo, a CLI nem carrega os servidores. As quatro
CLIs recebem do mesmo jeito: `--mcp-config` no Claude Code, `mcp_servers.<nome>` no Codex, `mcpServers` no Gemini e
`mcp` no OpenCode. O Revisor não recebe nenhum.

O primeiro é o [REA](https://github.com/morluto/rea) (Reverse Engineer Anything, `rea mcp`): análise de binários,
aplicações, bundles de JavaScript e firmware, com esquemas compactos para o catálogo pesar menos em cada turno. O
sandbox não tem internet: tudo vem instalado na imagem.

#### Kits

O ferramental de uma operação específica (emulador, desmontador, render de vídeo) não vem na imagem do community: entra
por **kits**, que funcionam como os plugins do VVPost. Um kit é uma pasta com um `Dockerfile` que parte da imagem do
worker e acrescenta as camadas dele, e um manifesto que a imagem com o kit guarda em `/opt/vvbuilder-kits/<id>/kit.json`:

```json
{"id": "ps1", "nome": "Kit de PS1", "versao": "1.0.0", "descricao": "ROM de PlayStation 1",
 "ferramentas": {"pcsx-redux": "o emulador sem tela: -no-ui -bios <BIOS> -iso <.cue> -run"},
 "notas": {"rea": "Para ROM de PS1, há também pelo shell ou pelo MCP kit: ..."}}
```

O worker lê os manifestos (`worker/vvbuilder_worker/kits.py`): as `ferramentas` que estão no PATH entram no MCP `kit`
(`executar(ferramenta, argumentos)` na pasta do job, sem shell), e o texto de `notas` entra na nota do MCP com aquele
nome. Manifesto quebrado, com `id` diferente da pasta ou ferramenta com nome fora da regra fica de fora. Sem kit, o MCP
`kit` não é oferecido.

Cada chamada do MCP `kit` roda até 840 s. Um kit cujo executável leva mais (um render na CPU) declara `"prazo_max_s"`
no manifesto, entre 60 e 3600: as ferramentas dele vão até esse prazo, a espera da CLI pelo MCP `kit` cresce junto
(`mcps.do_passo`), e o relay só mata o servidor depois dela, mesmo que o chat tenha pedido um `tempo_s` menor
(`acp_relay.prazo_da_chamada`). Pelo relay, o chat recebe um `acao_id` depois de cerca de 95 s e espera o resto com
`aguardar-resultado`, sem cortar a ferramenta.

`VVBUILDER_MCPS` no `.env` escolhe os servidores do modo: `rea` (o padrão), vazio para nenhum, ou um JSON com
servidores próprios, `{"meu": {"command": "meu-mcp", "args": ["--stdio"], "env": {...}}}`, que precisam estar na
imagem. A família de modelos não vem do `.env`: todo servidor externo fica só com o DeepSeek.

**Visão** (`visao`, desligada por padrão): o DeepSeek não vê imagem, e para navegar pela abertura e pelos menus de um
jogo ele precisa saber o que está na tela. A ferramenta `ver_frame(caminho, pergunta)` manda um PNG da pasta do job ao
portão do worker, que pergunta a um modelo com visão e devolve o texto (que tela é, o texto visível, o cursor). O agente
continua no modelo dele; a visão é só uma ferramenta, com o próprio modelo. Liga com `modelo_visao` no projeto
(`POST`/`PATCH /api/projetos`, ou o campo no painel; `""` desliga) ou com `visao` no `VVBUILDER_MCPS` (com
`VVBUILDER_VISAO_MODELO`, padrão `claude-haiku-5-5`). `claude-*` usa a `ANTHROPIC_API_KEY` do worker (o token do Claude
Code não serve), `openrouter/<modelo>` o OpenRouter, `deepseek/<modelo>` a API da DeepSeek (com a `DEEPSEEK_API_KEY`, no formato da OpenAI), `nvidia/<modelo>` os modelos grátis da NVIDIA (`nvidia/meta/llama-3.2-90b-vision-instruct` lê imagem; a visão entra no mesmo limite por minuto da chave que os agentes e repete o 429 como eles) e o resto a OpenAI. O sandbox não ganha saída: o MCP só fala com o
portão, pelo token do job. Só PNG de dentro da pasta do job, até 640x480 e 1,5 MB (`visao.MAX_PX`, `_MAX_BYTES`),
com um teto de chamadas por passo: o `visao_max` do projeto (1 a 300; no `PATCH`, `0` volta ao automático) ou, sem ele,
metade do teto de turnos do passo (que vem da estimativa do plano), entre `visao.MAX_CHAMADAS` (30) e
`VVBUILDER_VISAO_TETO` (150). O uso vira uma execução do passo com o agente `visao` e o
modelo dela: entra no custo do job, no teto do projeto, no uso por modelo do painel e no Langfuse.

**Áudio** (`audio`, desligado por padrão): voz e música para a entrega que é mídia, pelo mesmo desenho da visão. O MCP
`audio` do sandbox fala só com a rota `/audio` do portão, pelo token do job; o portão chama a ElevenLabs
(`ELEVENLABS_API_KEY`: `voz` com `eleven_multilingual_v2` e `vozes`; `musica` com a Eleven Music) e, com `SUNO_API_KEY`,
a música vai ao Suno (`SUNO_API_URL`, padrão `https://api.sunoapi.org`, no contrato do sunoapi.org: `generate` e a espera
pelo `record-info`). O sandbox só grava `.mp3` dentro da pasta do job. Teto de `audio.TETO` (40) chamadas por passo, ou
`audio_max` do projeto; o uso vira a execução `audio` do passo (caracteres e faixas, sem tokens) e entra no custo do job e
do projeto. Liga pelo mecanismo `audio` (receita, projeto ou rodada) ou quando o gerente registra o recurso `voz` no
projeto. **Mídia** (`midia`, desligado por padrão) é o irmão sem rede: medir, recortar, ler a tela e transcrever o que o
agente gravou, com o ffmpeg, o tesseract, o faster-whisper e o Piper de um kit de vídeo (ver **Kits**): sem ele, cada
ferramenta do MCP diz o que falta. Os dois
estão na tabela de [mecanismos](memoria-e-mecanismos.md).

### Entrada do usuário e repositório vazio

Arquivos que o projeto precisa e que nunca vão para o repositório (a ROM e a BIOS do PS1 de um benchmark de engenharia
reversa, um dump, um binário de fora) ficam na **entrada** do repositório, na máquina do worker:
`<WORKER_DATA>/entrada/<repositório>/` (`dono/repo` vira `dono__repo`), copiados por quem opera a máquina. São grandes
demais para o painel (uma imagem de CD de PS1 tem uns 650 MB). O sandbox do job os vê só para leitura em `/entrada`; no
modo processo, o agente lê a própria pasta (`worker/vvbuilder_worker/entrada.py`). Um repositório que o gerente ligou ao
projeto (recurso `repositorio`, ver **Recursos da entrega** em [Projetos](projetos.md)) aparece ali também, em
`/entrada/repos/<dono__nome>`, clonado raso pelo worker antes do passo com o token do job e atualizado a cada passo; só
leitura, e nada dele vai para o git do job. O prompt do Planner, do Coder e do
Fixer lista o que há nela (nome, tamanho e sha256) e diz que nada dela entra no commit. A guarda confirma: arquivo novo
ou mudado com o mesmo tamanho e sha256 de um da entrada sai da rodada antes do patch, e a execução perde a aprovação
automática, como quem mexe nos gates.

Repositório sem nenhum commit (um projeto que começa do zero): o worker grava o commit inicial na branch padrão, com um
`.gitignore` que deixa de fora `/entrada/`, `.vvbuilder/` e as imagens de disco (`*.bin`, `*.cue`, `*.iso`, `*.chd`...)
e um README, para a esteira ter de onde sair a branch do job e para onde abrir o PR.

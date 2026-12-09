## Escolher a CLI do agente

O worker diz ao painel quais CLIs estão instaladas e com credencial. Para ligar uma, cole a chave no painel (Agentes e
regras → CLIs de agente nos workers) ou ponha no `.env`. A chave do painel sai do navegador cifrada para a chave pública
X25519 de cada worker (`static/envelope.js`, o mesmo envelope do `seal.mjs`), o orquestrador só guarda e repassa o envelope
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
- no máximo 2 passos do mesmo agente ao mesmo tempo (`login_cli.PARALELO`), porque o plano pessoal tem limite de uso.

Vale só no worker da sua máquina, com a sua assinatura. Nunca ligue num worker que atende outras pessoas.

| Agente | Entrar uma vez, no terminal da máquina | Pasta | Termos |
| --- | --- | --- | --- |
| `claude-code` | `claude`, depois `/login` | `.claude` | Pode, com o binário oficial (no macOS o login fica no Keychain e não chega ao contêiner: use o worker no modo processo) |
| `codex` | `codex login --device-auth` | `.codex` | Pode, na CLI oficial |
| `gemini` | `gemini`, depois Login with Google | `.gemini` | Pode, só na CLI oficial. O Google suspende contas que usam o token fora dela, e o painel avisa |
| `acp-copilot` | `copilot login --device-code` (ou o token do `gh`) | `.copilot` | Pode. O Copilot CLI entra como agente ACP sem o `acp.json` quando está instalado ou no login |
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
`CLAUDE.md` e `GEMINI.md` (`context.fileName`) e o OpenCode lê os dois.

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
aplicações, bundles de JavaScript e firmware, com esquemas compactos para o catálogo pesar menos em cada turno. A imagem
do worker traz junto um kit para ROM de PlayStation 1, que o agente usa pelo shell e o REA usa pelo Ghidra:

| Ferramenta | Para quê |
| --- | --- |
| Ghidra 12.1.4 headless (`analyzeHeadless`) + [ghidra_psx_ldr](https://github.com/lab313ru/ghidra_psx_ldr) | Carrega PS-X EXE e BIOS, com as assinaturas do PsyQ; o REA o acha pelo `GHIDRA_INSTALL_DIR` (JDK 21 em `JAVA_HOME`) |
| `dumpsxiso` / `mkpsxiso` ([mkpsxiso](https://github.com/Lameguy64/mkpsxiso)) | Extrai a imagem de disco (BIN/CUE com setores XA e CDDA) e a remonta igual |
| `bchunk`, `7z`, `xorriso` | BIN/CUE para ISO e leitura de ISO 9660 |
| `mips-linux-gnu-objdump` | Desmonta MIPS R3000 cru: `-b binary -m mips:3000 -EL` |
| `spimdisasm`, `splat`, `m2c` | Desmontagem por símbolo, divisão do executável em segmentos e MIPS para C, como nos projetos de decomp |
| `pcsx-redux` (PCSX-Redux, GPL-2.0) | O emulador sem tela (`-no-ui`), com a BIOS e o `.cue` da entrada; pelo Lua, lê e escreve a RAM (`PCSX.getMemPtr()`), captura o frame (`PCSX.GPU.takeScreenShot()`) e roda algo a cada quadro (evento `GPU::Vsync`). Compila na imagem de build do projeto e vem com as bibliotecas e o glibc dele em `/opt/pcsx-redux`; no ARM, o wrapper liga o interpretador (o dynarec dá SIGILL no Neoverse-N1). Roda sem limitador de quadros (`PCSX.settings.spu.Speed = 0`, num `-exec` antes dos do agente): o boot de milhares de quadros leva segundos, e o jogo vê o mesmo tempo emulado. `VVBUILDER_PCSX_VELOCIDADE=1` volta ao tempo real |

No modo de investigação, o prompt ganha um parágrafo com essa lista (uma vez por sessão). O sandbox não tem internet:
tudo vem instalado na imagem.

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
agente gravou, com o ffmpeg, o tesseract, o faster-whisper e o Piper da camada `kit-video` da imagem do worker
(`worker/Dockerfile`, com o Remotion para renderizar vídeo a partir de React; `vv-transcrever` e `vv-falar` no PATH). A
camada é opcional: entra só com `KIT_VIDEO=sim` no build (`VVBUILDER_KIT_VIDEO=1` no `.env`), e a imagem publicada sai
sem ela. As fontes
do kit (Inter, Noto, DejaVu) ficam em `VV_FONTES` (`/opt/video/fontes`), fora do fontconfig do sistema: o `remotion` as
vê sozinho, e quem desenhar texto por fora (o `drawtext` do ffmpeg, o Pillow) usa `fontfile` dessa pasta ou
`FONTCONFIG_FILE=/opt/video/fontes.conf`. No sistema elas mudavam o `sans` padrão e o hash de toda evidência com texto
desenhado sem fonte explícita (DW3, 08/11). Os dois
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

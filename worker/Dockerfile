# Worker do execution plane: CLIs de agente + VVPost CLI/MCP + git.
#   build context: a raiz deste repositório; contextos extras "vvpost" (o core, vvpost-community) e "vvpost-enterprise"
#   (o módulo Enterprise, para o MCP entrar no tenant com a identidade de serviço).
# Kit nenhum (PS1, vídeo) entra nesta imagem: são camadas de uma operação específica, montadas por cima dela fora do
# community.

# sim: o worker leva o módulo Enterprise do VVPost (o MCP entra no tenant); nao: o modo local, só com o vvpost-community.
ARG ENTERPRISE=sim
# A versão do Playwright vale para as duas imagens que a usam (o navegador numa, o pacote na outra). Fica aqui, antes do
# primeiro FROM, para valer em todos os estágios: declarada depois de um FROM ela só existia naquele estágio, o
# "ARG PLAYWRIGHT_VERSION" dos outros chegava vazio e o npm instalava a última (a imagem 0.15.1 saiu com a 1.65.2).
ARG PLAYWRIGHT_VERSION=1.65.2

FROM node:24-trixie-slim AS cli
WORKDIR /vvpost
COPY --from=vvpost . .
# O CLI e o MCP rodam em Node puro: o binário do Electron não é necessário.
ENV ELECTRON_SKIP_BINARY_DOWNLOAD=1
RUN npm ci && npm run build && npm prune --omit=dev

# O módulo Enterprise (ENTERPRISE=sim, o padrão) precisa do repositório vvpost-enterprise. No modo local
# (docker-compose.local.yml, ENTERPRISE=nao) o worker roda sem tenant e sem ele: o estágio deixa um dist vazio, o
# contexto "vvpost-enterprise" pode ser qualquer pasta e o compose zera o VVPOST_ENTERPRISE_MODULE.
FROM node:24-trixie-slim AS enterprise-sim
WORKDIR /enterprise
COPY --from=vvpost-enterprise package.json package-lock.json tsconfig.json tsconfig.build.json ./
COPY --from=vvpost-enterprise src src
RUN npm ci && npm run build

FROM node:24-trixie-slim AS enterprise-nao
RUN mkdir -p /enterprise/dist && echo '{"name": "sem-enterprise", "private": true}' > /enterprise/package.json

FROM enterprise-${ENTERPRISE:-sim} AS enterprise


# Duas imagens deste arquivo (vvpost/docs/decisoes/0001-onde-roda-cada-mcp.md), uma por cima da outra:
#   agente   o que a CLI do agente precisa e nada do worker nem dos MCPs: as CLIs, os runtimes dos projetos (Node,
#            Python, .NET, Postgres) e o Chromium. Tag: a do worker com "-agente".
#   worker   a última e a padrão: por cima da agente, o worker, o VVPost, os MCPs e o Docker CLI.
# Parte da slim, com só o que os gates e os agentes usam da completa (git, python3, compilador para módulo nativo do npm e
# do pip, curl, ssh, unzip...): a node:22-bookworm trazia ~900 MB de bibliotecas -dev (ImageMagick, MySQL, Kerberos,
# GLib), mercurial e subversion que nada aqui usa.
# Debian trixie e Node 24 (criptografia pós-quântica, fase 1): o python3 do trixie usa o OpenSSL 3.5, que oferece a troca
# de chaves híbrida X25519MLKEM768 no canal mTLS com o orquestrador (no bookworm era o 3.0, só clássico), e o Node 24 tem
# o ML-KEM no node:crypto para o envelope das credenciais (seal.mjs). scripts/pq-check.mjs --python confere.
FROM node:24-trixie-slim AS agente
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl wget gnupg netbase git openssh-client procps less file patch \
      unzip xz-utils bzip2 zstd make gcc g++ libc6-dev pkg-config python3 python3-venv \
 && rm -rf /var/lib/apt/lists/*

# O opencode-ai baixa o binário de cada variante da arquitetura (com e sem AVX2, ~180 MB cada) e o postinstall liga o
# escolhido em bin/opencode.exe (link físico): as cópias em node_modules/opencode-* saem depois dele.
# CLIs de agente que o painel oferece (os binários dos kits kits/cli-*, que a imagem já traz montados; as versões aqui
# andam com as dos Dockerfiles dos kits). As credenciais vêm do .env (ou de um login montado em
# /home/worker/.claude, .codex, .gemini, .local/share/opencode) e nunca saem deste contêiner.
ARG CLAUDE_CODE_VERSION=2.1.311
ARG CODEX_VERSION=0.164.0
ARG GEMINI_CLI_VERSION=0.65.0
ARG OPENCODE_VERSION=1.19.0
RUN npm install -g --no-audit --no-fund \
      @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION} \
      @openai/codex@${CODEX_VERSION} \
      @google/gemini-cli@${GEMINI_CLI_VERSION} \
      opencode-ai@${OPENCODE_VERSION} \
 && opencode --version \
 && rm -rf /usr/local/lib/node_modules/opencode-ai/node_modules/opencode-* \
 && opencode --version \
 && npm cache clean --force && rm -rf /root/.cache /root/.npm /tmp/*

# Stacks além do Node para os gates de repositórios com vvbuilder.json: o SDK do .NET e o Postgres
# (initdb/pg_ctl) para o banco descartável de cada rodada. O Postgres não roda como serviço na imagem. O ripgrep no PATH
# é o que a busca do OpenCode usa; sem ele, ela tenta baixar o rg no sandbox sem internet e falha (job #329 do DW3).
RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql libicu76 ripgrep ccache python3-venv \
 && rm -rf /var/lib/apt/lists/*
COPY --from=mcr.microsoft.com/dotnet/sdk:10.0 /usr/share/dotnet /usr/share/dotnet
RUN ln -s /usr/share/dotnet/dotnet /usr/local/bin/dotnet
ENV DOTNET_ROOT=/usr/share/dotnet DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1

# O Chromium do Playwright, com as bibliotecas do sistema, em /opt/pw-browsers: os testes do projeto e as capturas o
# acham pela mesma versão sem baixar. O pacote do worker (capture.mjs) fica só na imagem do worker, mais abaixo.
ARG PLAYWRIGHT_VERSION
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/pw-browsers
RUN mkdir -p /tmp/pw && cd /tmp/pw \
 && npm install --no-audit --no-fund --no-save playwright@${PLAYWRIGHT_VERSION} \
 && npx playwright install --with-deps chromium \
 && cd / && rm -rf /tmp/pw && npm cache clean --force && rm -rf /var/lib/apt/lists/* /root/.cache /root/.npm

RUN useradd --create-home --uid 10002 worker
USER worker
WORKDIR /home/worker
CMD ["sleep", "infinity"]

FROM agente AS worker
USER root
# MCPs externos (worker/vvbuilder_worker/mcps.py), que o agente recebe só com modelo DeepSeek: o REA (Reverse Engineer
# Anything, `rea mcp`). O sandbox não tem internet: o servidor vem instalado, nunca por npx na hora.
ARG REA_VERSION=6.8.0
RUN npm install -g --no-audit --no-fund rea-agents@${REA_VERSION} && npm cache clean --force && rm -rf /root/.cache /root/.npm

WORKDIR /opt/vvpost
COPY --from=cli /vvpost/package.json ./package.json
COPY --from=cli /vvpost/out ./out
COPY --from=cli /vvpost/plugins ./plugins
COPY --from=cli /vvpost/packages ./packages
COPY --from=cli /vvpost/node_modules ./node_modules

# Módulo Enterprise sem dependências de runtime: só o dist.
COPY --from=enterprise /enterprise/dist /opt/vvpost-enterprise/dist
COPY --from=enterprise /enterprise/package.json /opt/vvpost-enterprise/package.json

# Docker CLI para o release no VVCloud (build e envio da imagem pelo Docker da máquina, com o socket montado).
COPY --from=mirror.gcr.io/library/docker:27-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=mirror.gcr.io/library/docker:27-cli /usr/local/libexec/docker/cli-plugins/docker-buildx /usr/local/libexec/docker/cli-plugins/docker-buildx

# O pacote do Playwright para as capturas de tela que o agente pede (capture.mjs), em /opt/vvbuilder/node_modules, ao
# lado do script; o navegador já veio da imagem do agente, na mesma versão.
ARG PLAYWRIGHT_VERSION
RUN mkdir -p /opt/vvbuilder && cd /opt/vvbuilder \
 && npm install --no-audit --no-fund --no-save playwright@${PLAYWRIGHT_VERSION} \
 && npm cache clean --force && rm -rf /root/.cache /root/.npm

# O índice do código (mecanismo "codigo", vvbuilder_worker/codigo.py e codigo_mcp.py): o tree-sitter num venv próprio, com as
# gramáticas baixadas aqui, porque o sandbox não tem rede. O worker continua só com a biblioteca padrão: o venv é chamado
# por subprocesso e pelo MCP.
ARG TREE_SITTER_VERSION=0.26.0
ARG TREE_SITTER_LANGUAGE_PACK_VERSION=1.22.1
RUN python3 -m venv /opt/codigo \
 && /opt/codigo/bin/pip install --no-cache-dir tree-sitter==${TREE_SITTER_VERSION} tree-sitter-language-pack==${TREE_SITTER_LANGUAGE_PACK_VERSION} \
 && /opt/codigo/bin/python -c "import tree_sitter_language_pack as t; t.configure(t.PackConfig(cache_dir='/opt/codigo/gramaticas')); \
assert t.download(['python','typescript','tsx','javascript','csharp','go','java','kotlin','rust','ruby','php','c','cpp','swift','scala','lua']) >= 16" \
 && chmod -R a+rX /opt/codigo

COPY worker/vvbuilder_worker /opt/vvbuilder/vvbuilder_worker
# As CLIs de agente são plugins (worker/vvbuilder_worker/clis.py): o manifesto de cada uma vem do kit dela, kits/cli-*.
# As quatro instaladas acima já vêm montadas; o Copilot e as outras entram pelo kit (o binário vem com ele).
COPY kits/cli-claude-code/kit.json /opt/vvbuilder-kits/cli-claude-code/kit.json
COPY kits/cli-codex/kit.json /opt/vvbuilder-kits/cli-codex/kit.json
COPY kits/cli-gemini/kit.json /opt/vvbuilder-kits/cli-gemini/kit.json
COPY kits/cli-opencode/kit.json /opt/vvbuilder-kits/cli-opencode/kit.json
COPY kits/cli-copilot/kit.json /opt/vvbuilder-kits/cli-copilot/kit.json
COPY samples /opt/vvbuilder/samples

RUN mkdir -p /data && chown worker:worker /data
USER worker
# Vazio no modo local (ENTERPRISE=nao): o CLI e o MCP do sandbox não procuram o módulo que não está na imagem.
ARG ENTERPRISE_MODULE=/opt/vvpost-enterprise/dist/index.js
WORKDIR /opt/vvbuilder
ENV PYTHONPATH=/opt/vvbuilder \
    PYTHONUNBUFFERED=1 \
    VVPOST_CLI=/opt/vvpost/out/main/cli.js \
    VVPOST_MCP=/opt/vvpost/out/main/mcp.js \
    VVPOST_USER_DATA=/home/worker/.vvpost \
    VVPOST_ENTERPRISE_MODULE=${ENTERPRISE_MODULE} \
    VVBUILDER_SAMPLES=/opt/vvbuilder/samples \
    WORKER_DATA=/data
CMD ["python3", "-m", "vvbuilder_worker.main"]

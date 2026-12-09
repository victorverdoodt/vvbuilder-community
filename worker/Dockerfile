# Worker do execution plane: CLIs de agente + VVPost CLI/MCP + git.
#   build context: a raiz deste repositório; contextos extras "vvpost" (o core, vvpost-community),
#   "vvpost-enterprise" (o módulo Enterprise, para o MCP entrar no tenant com a identidade de serviço) e "ps1" (o kit de
#   PS1 já compilado, .cache/kit-ps1, que scripts/kit-ps1.sh constrói de worker/ps1/Dockerfile só quando ele muda).
# O kit de PS1 é opcional: entra só com KIT_PS1=sim (VVBUILDER_KIT_PS1=1 no .env, docker-compose.yml). Sem ele, o
#   contexto "ps1" pode ser qualquer pasta (o compose passa worker/ps1) e nada dele é lido.

# sim: o worker leva o kit de vídeo (Remotion, faster-whisper, Piper, tesseract, ffmpeg, OpenCV: ~2 GB); vazio ou nao: sem
# ele, como na imagem publicada do community. O MCP midia, que usa o kit, só liga pelo mecanismo e diz o que falta.
ARG KIT_VIDEO=nao
# sim: o worker leva o kit de PS1 (Ghidra, mkpsxiso, PCSX-Redux, m2c...); vazio ou nao: um projeto comum, sem ele.
ARG KIT_PS1=nao
# sim: o worker leva o módulo Enterprise do VVPost (o MCP entra no tenant); nao: o modo local, só com o vvpost-community.
ARG ENTERPRISE=sim
# A versão do Playwright vale para as duas imagens que a usam (o navegador numa, o pacote na outra). Fica aqui, antes do
# primeiro FROM, para valer em todos os estágios: declarada depois de um FROM ela só existia naquele estágio, o
# "ARG PLAYWRIGHT_VERSION" dos outros chegava vazio e o npm instalava a última (a imagem 0.15.1 saiu com a 1.65.2).
ARG PLAYWRIGHT_VERSION=1.65.2

FROM node:22-bookworm-slim AS cli
WORKDIR /vvpost
COPY --from=vvpost . .
# O CLI e o MCP rodam em Node puro: o binário do Electron não é necessário.
ENV ELECTRON_SKIP_BINARY_DOWNLOAD=1
RUN npm ci && npm run build && npm prune --omit=dev

# O módulo Enterprise (ENTERPRISE=sim, o padrão) precisa do repositório vvpost-enterprise. No modo local
# (docker-compose.local.yml, ENTERPRISE=nao) o worker roda sem tenant e sem ele: o estágio deixa um dist vazio, o
# contexto "vvpost-enterprise" pode ser qualquer pasta e o compose zera o VVPOST_ENTERPRISE_MODULE.
FROM node:22-bookworm-slim AS enterprise-sim
WORKDIR /enterprise
COPY --from=vvpost-enterprise package.json package-lock.json tsconfig.json tsconfig.build.json ./
COPY --from=vvpost-enterprise src src
RUN npm ci && npm run build

FROM node:22-bookworm-slim AS enterprise-nao
RUN mkdir -p /enterprise/dist && echo '{"name": "sem-enterprise", "private": true}' > /enterprise/package.json

FROM enterprise-${ENTERPRISE:-sim} AS enterprise


# Duas imagens deste arquivo (vvpost/docs/decisoes/0001-onde-roda-cada-mcp.md), uma por cima da outra:
#   agente   o que a CLI do agente precisa e nada do worker nem dos MCPs: as CLIs, os runtimes dos projetos (Node,
#            Python, .NET, Postgres) e o Chromium. Tag: a do worker com "-agente".
#   worker   a última e a padrão: por cima da agente, o kit de PS1 (opcional, KIT_PS1) e o kit de vídeo (opcional, KIT_VIDEO; o
#            agente o usa pelos MCPs kit e midia), o worker, o VVPost, os MCPs e o Docker CLI.
# Parte da slim, com só o que os gates e os agentes usam da completa (git, python3, compilador para módulo nativo do npm e
# do pip, curl, ssh, unzip...): a node:22-bookworm trazia ~900 MB de bibliotecas -dev (ImageMagick, MySQL, Kerberos,
# GLib), mercurial e subversion que nada aqui usa.
FROM node:22-bookworm-slim AS agente
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl wget gnupg netbase git openssh-client procps less file patch \
      unzip xz-utils bzip2 zstd make gcc g++ libc6-dev pkg-config python3 python3-venv \
 && rm -rf /var/lib/apt/lists/*

# O opencode-ai baixa o binário de cada variante da arquitetura (com e sem AVX2, ~180 MB cada) e o postinstall liga o
# escolhido em bin/opencode.exe (link físico): as cópias em node_modules/opencode-* saem depois dele.
# CLIs de agente que o painel oferece. As credenciais vêm do .env (ou de um login montado em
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
 && apt-get install -y --no-install-recommends postgresql libicu72 ripgrep ccache python3-venv \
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

FROM agente AS kit-ps1-sim
USER root
# Kit de PS1 (o REA o recebe pelo GHIDRA_INSTALL_DIR e pelo JAVA_HOME; o agente usa o resto pelo shell):
#   Ghidra headless + ghidra_psx_ldr   PS-X EXE e BIOS com os símbolos do PsyQ (analyzeHeadless)
#   dumpsxiso / mkpsxiso                extrai e remonta a imagem de disco (BIN/CUE, XA, CDDA)
#   bchunk, 7z, xorriso                 BIN/CUE para ISO e leitura de ISO 9660
#   mips-linux-gnu-objdump              desmonta MIPS R3000 cru (-b binary -m mips:3000 -EL)
#   spimdisasm, splat, m2c              desmontagem por símbolo, divisão do binário e MIPS para C (projetos de decomp)
#   pcsx-redux                          o emulador sem tela, com Lua (worker/ps1/Dockerfile)
#   ps1-gravar + ffmpeg                 grava o jogo (ou PNGs, ou duas telas lado a lado) em MP4, WebM ou GIF para as
#                                       evidências do job (evidencias/midia/, worker midia.py)
COPY --from=ps1 /jdk-21 /opt/jdk-21
COPY --from=ps1 /ghidra /opt/ghidra
COPY --from=ps1 /mkpsxiso/bin/ /usr/local/bin/
COPY --from=ps1 /pcsx-redux /opt/pcsx-redux
COPY worker/ps1/pcsx-redux /usr/local/bin/pcsx-redux
COPY worker/ps1/ps1-gravar /usr/local/bin/ps1-gravar
# As bibliotecas do emulador resolvem todas pelo loader que veio com ele.
RUN LD_LIBRARY_PATH=/opt/pcsx-redux/lib /opt/pcsx-redux/lib/ld.so --list /opt/pcsx-redux/bin/pcsx-redux > /tmp/libs \
 && ! grep -q "not found" /tmp/libs && rm /tmp/libs
ARG SPIMDISASM_VERSION=1.42.4
ARG SPLAT_VERSION=0.50.1
ARG M2C_REF=c632946b8cfbe8fce442b522dba92dfa72f1f317
# cmake e ninja fixados nas versões que a recompilação pede (o apt do Debian traz o cmake 3.25, velho para ela e achado
# primeiro pelo shutil.which de quem baixa o próprio toolchain). Pelo pip, num venv à parte, como o ps1. Os links em
# /usr/bin ficam para o CMakeCache.txt de antes (gravou /usr/bin/cmake e /usr/bin/ninja do apt): sem eles, a build com
# o cache antigo falha em "Running /usr/bin/ninja --version failed".
ARG CMAKE_VERSION=4.4.4
ARG NINJA_VERSION=1.13.2
RUN apt-get update \
 && apt-get install -y --no-install-recommends binutils-mips-linux-gnu bchunk p7zip-full xorriso python3-venv ffmpeg ccache \
 && rm -rf /var/lib/apt/lists/* \
 && python3 -m venv /opt/ps1 \
 && /opt/ps1/bin/pip install --no-cache-dir spimdisasm==${SPIMDISASM_VERSION} "splat64[mips]==${SPLAT_VERSION}" "graphviz~=0.20.1" \
 && git clone -q https://github.com/matt-kempster/m2c.git /opt/ps1/m2c && git -C /opt/ps1/m2c checkout -q ${M2C_REF} && rm -rf /opt/ps1/m2c/.git \
 && printf '#!/bin/sh\nexec /opt/ps1/bin/python /opt/ps1/m2c/m2c.py "$@"\n' > /usr/local/bin/m2c && chmod +x /usr/local/bin/m2c \
 && ln -s /opt/ps1/bin/spimdisasm /usr/local/bin/spimdisasm && ln -s /opt/ps1/bin/splat /usr/local/bin/splat \
 && ln -s /opt/ghidra/support/analyzeHeadless /usr/local/bin/analyzeHeadless \
 && python3 -m venv /opt/build-tools \
 && /opt/build-tools/bin/pip install --no-cache-dir cmake==${CMAKE_VERSION} ninja==${NINJA_VERSION} \
 && ln -s /opt/build-tools/bin/cmake /usr/local/bin/cmake && ln -s /opt/build-tools/bin/ctest /usr/local/bin/ctest \
 && ln -s /opt/build-tools/bin/ninja /usr/local/bin/ninja \
 && for t in cmake ctest cpack ninja; do if [ -x /opt/build-tools/bin/$t ]; then ln -sf /opt/build-tools/bin/$t /usr/bin/$t; fi; done \
 && cmake --version | grep -qx "cmake version ${CMAKE_VERSION}" && ninja --version | grep -q "^${NINJA_VERSION}\b" \
 && /usr/bin/cmake --version | grep -qx "cmake version ${CMAKE_VERSION}" && /usr/bin/ctest --version | grep -q "${CMAKE_VERSION}" \
 && /usr/bin/ninja --version | grep -q "^${NINJA_VERSION}\b"
ENV GHIDRA_INSTALL_DIR=/opt/ghidra JAVA_HOME=/opt/jdk-21
USER worker

# Sem o kit de PS1: o worker segue direto da imagem do agente.
FROM agente AS kit-ps1-nao

FROM kit-ps1-${KIT_PS1:-nao} AS kit-ps1

FROM kit-ps1 AS kit-video-sim
USER root
# Kit de vídeo (o agente usa pelo MCP midia e pelo MCP kit; nada aqui sabe o que é um vídeo bom, só mede e renderiza):
#   Remotion                            o renderizador de vídeo em React, pré-instalado em /opt/video/remotion para um
#                                       repositório sem rede o achar pelo NODE_PATH; usa o Chromium do Playwright da
#                                       imagem (--browser-executable)
#   tesseract (por, eng)                o texto na tela (OCR) para o gate e para o agente conferirem o que aparece
#   faster-whisper (small, CPU)         a transcrição da narração, offline (vv-transcrever)
#   Piper + voz pt-BR                   narração sintética da prévia e do animatic, offline (vv-falar)
#   Pillow, NumPy, SciPy, OpenCV        marca, trilha e análise de quadros em Python (/opt/video/bin/python)
#   fontes livres                       Inter, Noto e DejaVu para o render sem baixar nada, em /opt/video/fontes e fora do
#                                       fontconfig do sistema: só o remotion (e quem usar FONTCONFIG_FILE=/opt/video/fontes.conf)
#                                       as vê. No sistema elas mudavam o "sans" padrão de DejaVu para Noto e, com ele, os bytes
#                                       de toda evidência com texto (DW3, 08/11: o drawtext sem fontfile do spike mudou de hash
#                                       na pc-7201a91 e os gates do DW3 pararam de fechar)
ARG REMOTION_VERSION=4.0.530
ARG FASTER_WHISPER_VERSION=1.2.0
ARG PIPER_VERSION=1.3.0
ARG PIPER_VOZ=pt_BR-faber-medium
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-por tesseract-ocr-eng fontconfig ffmpeg \
 && padrao_antes="$(fc-match -f '%{file}' sans)" \
 && mkdir -p /tmp/fontes && cd /tmp/fontes && apt-get download fonts-inter fonts-noto-core fonts-dejavu-core \
 && for d in *.deb; do dpkg-deb -x "$d" /tmp/fontes/x; done \
 && mkdir -p /opt/video/fontes && find /tmp/fontes/x/usr/share/fonts -type f \( -name '*.ttf' -o -name '*.otf' -o -name '*.ttc' \) -exec cp {} /opt/video/fontes/ \; \
 && cd / && rm -rf /tmp/fontes /var/lib/apt/lists/* \
 && printf '<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "fonts.dtd">\n<fontconfig>\n  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>\n  <dir>/opt/video/fontes</dir>\n  <cachedir>/tmp/vv-fontes-cache</cachedir>\n</fontconfig>\n' > /opt/video/fontes.conf \
 && test "$(fc-match -f '%{file}' sans)" = "$padrao_antes" \
 && test "$(FONTCONFIG_FILE=/opt/video/fontes.conf fc-match -f '%{family[0]}' Inter)" = "Inter" \
 && python3 -m venv /opt/video \
 && /opt/video/bin/pip install --no-cache-dir "faster-whisper==${FASTER_WHISPER_VERSION}" requests "piper-tts==${PIPER_VERSION}" \
      pillow numpy scipy opencv-python-headless \
 && /opt/video/bin/python -c "from faster_whisper import WhisperModel; WhisperModel('small', device='cpu', compute_type='int8', download_root='/opt/video/whisper')" \
 && mkdir -p /opt/video/vozes && cd /opt/video/vozes \
 && base="https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR/$(echo ${PIPER_VOZ} | cut -d- -f2)/$(echo ${PIPER_VOZ} | cut -d- -f3)" \
 && curl -fsSL -o ${PIPER_VOZ}.onnx "${base}/${PIPER_VOZ}.onnx" && curl -fsSL -o ${PIPER_VOZ}.onnx.json "${base}/${PIPER_VOZ}.onnx.json" \
 && mkdir -p /opt/video/remotion && cd /opt/video/remotion \
 && npm install --no-audit --no-fund --no-save remotion@${REMOTION_VERSION} @remotion/cli@${REMOTION_VERSION} @remotion/renderer@${REMOTION_VERSION} \
      @remotion/bundler@${REMOTION_VERSION} react@19 react-dom@19 \
 && printf '#!/bin/sh\n# As fontes do kit de vídeo só para o render (fora do fontconfig do sistema; veja o comentário do kit-video).\nexport FONTCONFIG_FILE="${FONTCONFIG_FILE:-/opt/video/fontes.conf}"\nexec /opt/video/remotion/node_modules/.bin/remotion "$@"\n' > /usr/local/bin/remotion \
 && chmod +x /usr/local/bin/remotion \
 && npm cache clean --force && rm -rf /root/.cache /root/.npm && chmod -R a+rX /opt/video
COPY worker/video/vv-transcrever worker/video/vv-falar /usr/local/bin/
RUN chmod +x /usr/local/bin/vv-transcrever /usr/local/bin/vv-falar \
 && echo "teste" | vv-falar --saida /tmp/t.wav && test -s /tmp/t.wav && rm /tmp/t.wav \
 && (cd /opt/video/remotion && remotion versions)
ENV VV_REMOTION=/opt/video/remotion/node_modules VV_PIPER_VOZ=${PIPER_VOZ} VV_FONTES=/opt/video/fontes
USER worker

# Sem o kit de vídeo: o worker segue direto do kit de PS1 (ou da imagem do agente).
FROM kit-ps1 AS kit-video-nao

FROM kit-video-${KIT_VIDEO:-nao} AS kit-video

FROM kit-video AS worker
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
# por subprocesso e pelo MCP. Camada à parte, depois do kit de PS1, para trocar a versão sem refazê-lo.
ARG TREE_SITTER_VERSION=0.26.0
ARG TREE_SITTER_LANGUAGE_PACK_VERSION=1.22.1
RUN python3 -m venv /opt/codigo \
 && /opt/codigo/bin/pip install --no-cache-dir tree-sitter==${TREE_SITTER_VERSION} tree-sitter-language-pack==${TREE_SITTER_LANGUAGE_PACK_VERSION} \
 && /opt/codigo/bin/python -c "import tree_sitter_language_pack as t; t.configure(t.PackConfig(cache_dir='/opt/codigo/gramaticas')); \
assert t.download(['python','typescript','tsx','javascript','csharp','go','java','kotlin','rust','ruby','php','c','cpp','swift','scala','lua']) >= 16" \
 && chmod -R a+rX /opt/codigo

COPY worker/vvbuilder_worker /opt/vvbuilder/vvbuilder_worker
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

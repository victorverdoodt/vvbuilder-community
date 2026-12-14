# Kit Claude Code: a CLI como plugin do worker (worker/vvbuilder_worker/clis.py). O manifesto em kit.json diz ao worker
# como rodar a CLI e as formas de entrar dela; esta camada instala o binário por cima da imagem de baixo.
#   build context: a raiz deste repositório; contexto extra "base" (a imagem de baixo: o worker, ou o kit anterior).
# KIT=sim monta o kit; vazio ou nao devolve a base como veio. Pelo VVPost: aba Instalação do plugin vvpost-vvbuilder.
ARG KIT=nao

FROM base AS kit-sim
USER root
ARG CLAUDE_CODE_VERSION=2.1.311
RUN npm install -g --no-audit --no-fund @anthropic-ai/claude-code@${CLAUDE_CODE_VERSION} \
 && claude --version \
 && npm cache clean --force && rm -rf /root/.cache /root/.npm /tmp/*
COPY kits/cli-claude-code/kit.json /opt/vvbuilder-kits/cli-claude-code/kit.json
USER worker

FROM base AS kit-nao

FROM kit-${KIT:-nao}

# Kit OpenCode: a CLI como plugin do worker (worker/vvbuilder_worker/clis.py). O manifesto em kit.json diz ao worker
# como rodar a CLI e as formas de entrar dela; esta camada instala o binário por cima da imagem de baixo.
#   build context: a raiz deste repositório; contexto extra "base" (a imagem de baixo: o worker, ou o kit anterior).
# KIT=sim monta o kit; vazio ou nao devolve a base como veio. Pelo VVPost: aba Instalação do plugin vvpost-vvbuilder.
ARG KIT=nao

FROM base AS kit-sim
USER root
ARG OPENCODE_VERSION=1.19.0
RUN npm install -g --no-audit --no-fund opencode-ai@${OPENCODE_VERSION} \
 && opencode --version \
 && rm -rf /usr/local/lib/node_modules/opencode-ai/node_modules/opencode-* \
 && npm cache clean --force && rm -rf /root/.cache /root/.npm /tmp/*
COPY kits/cli-opencode/kit.json /opt/vvbuilder-kits/cli-opencode/kit.json
USER worker

FROM base AS kit-nao

FROM kit-${KIT:-nao}

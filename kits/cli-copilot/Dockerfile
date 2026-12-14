# Kit GitHub Copilot CLI: a CLI como plugin do worker (worker/vvbuilder_worker/clis.py). O manifesto em kit.json diz ao worker
# como rodar a CLI e as formas de entrar dela; esta camada instala o binário por cima da imagem de baixo.
#   build context: a raiz deste repositório; contexto extra "base" (a imagem de baixo: o worker, ou o kit anterior).
# KIT=sim monta o kit; vazio ou nao devolve a base como veio. Pelo VVPost: aba Instalação do plugin vvpost-vvbuilder.
ARG KIT=nao

FROM base AS kit-sim
USER root
# O pacote e a versão vêm do kit.json (instalar.npm e instalar.versao); o instalador vem na imagem do worker.
COPY kits/cli-copilot/kit.json /tmp/kit/kit.json
RUN node /opt/vvbuilder/instalar_cli.mjs /tmp/kit && rm -rf /tmp/kit /root/.cache /root/.npm
USER worker

FROM base AS kit-nao

FROM kit-${KIT:-nao}

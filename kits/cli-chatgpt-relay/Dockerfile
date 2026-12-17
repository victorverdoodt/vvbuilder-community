# Kit ChatGPT pelo relay: um agente ACP que repassa o passo ao ChatGPT por um hub (chatgpt_relay.py, só biblioteca
# padrão). Kit de script: o instalador da imagem copia o script para o binário da CLI, sem npm.
#   build context: a raiz deste repositório; contexto extra "base" (a imagem de baixo: o worker, ou o kit anterior).
# KIT=sim monta o kit; vazio ou nao devolve a base como veio.
ARG KIT=nao

FROM base AS kit-sim
USER root
COPY kits/cli-chatgpt-relay /tmp/kit
RUN node /opt/vvbuilder/instalar_cli.mjs /tmp/kit && rm -rf /tmp/kit /root/.cache /root/.npm
USER worker

FROM base AS kit-nao

FROM kit-${KIT:-nao}

# Kit ChatGPT pelo relay: um agente ACP que repassa o passo ao ChatGPT por um hub (chatgpt_relay.py, só biblioteca
# padrão). Kit de script: o arquivo vira o binário da CLI, sem npm. Não depende do instalar_cli.mjs da imagem de baixo,
# para servir também à imagem do worker que o plugin vvpost-vvbuilder fixa (anterior ao "instalar.script"): o mesmo
# Dockerfile vai no plugin vvpost-vvbuilder-chatgpt-relay (vvpost-plugins), montado pelo botão Subir do VVPost.
#   build context: a raiz deste repositório (ou a do plugin); contexto extra "base" (a imagem de baixo).
# KIT=sim monta o kit; vazio ou nao devolve a base como veio.
ARG KIT=nao

FROM base AS kit-sim
USER root
COPY kits/cli-chatgpt-relay /tmp/kit
RUN sed 's/\r$//' /tmp/kit/chatgpt_relay.py > /usr/local/bin/chatgpt-relay && chmod 0755 /usr/local/bin/chatgpt-relay \
    && chatgpt-relay --version \
    && mkdir -p /opt/vvbuilder-kits/cli-chatgpt-relay && cp /tmp/kit/kit.json /opt/vvbuilder-kits/cli-chatgpt-relay/kit.json \
    && rm -rf /tmp/kit
USER worker

FROM base AS kit-nao

FROM kit-${KIT:-nao}

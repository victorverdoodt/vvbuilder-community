# Kit do relay: um agente ACP que repassa o passo a um chat com MCP (ChatGPT, Claude...) por um hub (acp_relay.py,
# só biblioteca padrão). Kit de script: o arquivo vira o binário da CLI, sem npm. Não depende do instalar_cli.mjs da
# imagem de baixo, para servir também à imagem do worker que o plugin vvpost-vvbuilder fixa (anterior ao
# "instalar.script"): o mesmo Dockerfile vai no plugin vvpost-vvbuilder-relay (vvpost-plugins), montado pelo botão
# Subir do VVPost.
#   build context: a raiz deste repositório (ou a do plugin); contexto extra "base" (a imagem de baixo).
# KIT=sim monta o kit; vazio ou nao devolve a base como veio.
ARG KIT=nao

FROM base AS kit-sim
USER root
COPY kits/cli-relay /tmp/kit
RUN sed 's/\r$//' /tmp/kit/acp_relay.py > /usr/local/bin/acp-relay && chmod 0755 /usr/local/bin/acp-relay \
    && acp-relay --version \
    && mkdir -p /opt/vvbuilder-kits/cli-relay && cp /tmp/kit/kit.json /opt/vvbuilder-kits/cli-relay/kit.json \
    && rm -rf /tmp/kit
USER worker

FROM base AS kit-nao

FROM kit-${KIT:-nao}

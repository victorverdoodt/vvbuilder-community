# O Revisor do VVBuilder como agente do ReviewBench (AGENT_CONTRACT.md do review-bench/ReviewBench).
# Sem chave na imagem: OPENCODE_API_KEY (opcional para os modelos grátis) chega pelo portal na hora da execução.
# Egress do manifesto: opencode.ai (a URL do modelo) e models.dev (o catálogo de modelos que o OpenCode lê ao subir).
FROM node:22-slim

ARG OPENCODE_VERSION=1.19.0
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g --no-audit --no-fund opencode-ai@${OPENCODE_VERSION} \
    && npm cache clean --force

WORKDIR /agent
COPY prompt.md parse.mjs agent.mjs ./

ENTRYPOINT ["node", "/agent/agent.mjs"]

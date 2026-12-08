# Gera os findings do Revisor nos PRs do ReviewBench numa rodada externa do VVBuilder (orchestrator/app/externo.py), com
# um modelo pago pela chave do painel: o worker sobe esta imagem com o token do job no lugar da chave e ANTHROPIC_BASE_URL
# no portão. Faz o que o scripts/try-agent.sh do ReviewBench faz, sem Docker dentro: busca o PR no espelho do GitHub,
# monta o diff e roda o agente (reviewbench/agent.mjs) sem o proxy de saída, para ele só alcançar o modelo.
#
#   docker build -t reviewbench-gerador:228f2a8 -f reviewbench/gerador/Dockerfile reviewbench
FROM node:22-slim

ARG OPENCODE_VERSION=1.19.0
ARG REVIEWBENCH_REF=228f2a8
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates jq \
    && rm -rf /var/lib/apt/lists/* \
    && npm install -g --no-audit --no-fund opencode-ai@${OPENCODE_VERSION} \
    && npm cache clean --force \
    && git clone --filter=blob:none --no-checkout https://github.com/review-bench/ReviewBench.git /tmp/rb \
    && mkdir -p /opt/reviewbench/corpus/test \
    && git -C /tmp/rb show "$REVIEWBENCH_REF:corpus/test/test.json" > /opt/reviewbench/corpus/test/test.json \
    && git -C /tmp/rb show "$REVIEWBENCH_REF:corpus/manifest.json" > /opt/reviewbench/corpus/manifest.json \
    && rm -rf /tmp/rb

WORKDIR /agent
COPY prompt.md parse.mjs agent.mjs ./
COPY gerador/gerador.sh /usr/local/bin/gerador
ENTRYPOINT ["/usr/local/bin/gerador"]

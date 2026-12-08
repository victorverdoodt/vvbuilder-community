# O juiz do ReviewBench (npm run judge) para a rodada externa do VVBuilder (orchestrator/app/externo.py): o worker sobe
# esta imagem com os findings em /work/in/findings, o token do job no lugar da chave e ANTHROPIC_BASE_URL no portão.
# A chave da Anthropic nunca entra aqui.
#
#   docker build -t reviewbench-judge:228f2a8 reviewbench/juiz
FROM node:22-slim

ARG REVIEWBENCH_REF=228f2a8
RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && git clone https://github.com/review-bench/ReviewBench.git /opt/reviewbench \
    && git -C /opt/reviewbench checkout --quiet "$REVIEWBENCH_REF" \
    && cd /opt/reviewbench && npm ci --no-audit --no-fund && npm cache clean --force \
    && ln -s /work/classifier-output /opt/reviewbench/classifier-output

# O classificador grava as sessões em classifier-output/ relativo ao cwd (/opt/reviewbench, do root): o link manda para
# a pasta da rodada, gravável pelo usuário do contêiner (10002) e com espaço.
COPY juiz.sh /usr/local/bin/juiz
ENTRYPOINT ["/usr/local/bin/juiz"]

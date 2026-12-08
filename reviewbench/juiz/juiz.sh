#!/bin/sh
# Roda o juiz do ReviewBench sobre /work/in/findings e grava o resultado em /work/out (a rodada externa do VVBuilder).
# O modelo do juiz é o do placar (Claude Sonnet 5), registrado no pi com o portão do worker como endereço da API.
# forceAdaptiveThinking: sem ele o pi 0.75.5 manda thinking.type "enabled" com budget_tokens, que o Sonnet 5 recusa
# (400); com ele, thinking adaptativo e output_config.effort.
set -eu
: "${ANTHROPIC_BASE_URL:?sem ANTHROPIC_BASE_URL: o worker não tem chave da Anthropic}"
modelo="${JUIZ_MODELO:-claude-sonnet-5}"
mkdir -p /tmp/judge "$VVBUILDER_OUT" "${VVBUILDER_OUT%/out}/classifier-output"
cat > /tmp/judge/models.json <<JSON
{"providers": {"anthropic": {"baseUrl": "$ANTHROPIC_BASE_URL", "apiKey": "ANTHROPIC_API_KEY",
  "models": [{"id": "$modelo", "reasoning": true, "contextWindow": 1000000, "maxTokens": 64000, "compat": {"forceAdaptiveThinking": true}}]}}}
JSON
echo "juiz: modelo=$modelo concorrencia=${JUIZ_CONCORRENCIA:-4} findings=$(ls "$VVBUILDER_IN/findings" | wc -l)"
# O portão só libera o github.com para esta rodada com o token do job no CONNECT: o git manda logo, sem esperar o 407.
mkdir -p "$HOME"
git config --global http.proxyAuthMethod basic
# Retomar: o juiz grava results.checkpoint.json a cada PR julgado (volta como artefato mesmo quando a rodada para no teto).
# Mandado de volta em arquivos, com os mesmos findings e o mesmo modelo, o juiz pula os PRs já julgados.
if [ -f "$VVBUILDER_IN/results.checkpoint.json" ]; then
  cp "$VVBUILDER_IN/results.checkpoint.json" "$VVBUILDER_OUT/results.checkpoint.json"
  echo "juiz: retomando do checkpoint"
fi
cd /opt/reviewbench
export PI_CODING_AGENT_DIR=/tmp/judge REVIEW_BENCH_JUDGE_TIMEOUT_MS="${REVIEW_BENCH_JUDGE_TIMEOUT_MS:-1800000}"
# Os espelhos dos repositórios ficam na pasta da rodada (o /tmp do contêiner é pequeno).
exec npm run --silent judge -- --candidate "$VVBUILDER_IN/findings" --provider anthropic --model "$modelo" \
  --repo-dir "${VVBUILDER_OUT%/out}/repos" --output "$VVBUILDER_OUT/results.json" --concurrency "${JUIZ_CONCORRENCIA:-4}" "$@"

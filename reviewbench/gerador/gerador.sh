#!/usr/bin/env bash
# Roda o Revisor (agent.mjs) nos PRs do ReviewBench e grava $VVBUILDER_OUT/findings/<chave>.json, como o try-agent.sh.
#   GERADOR_CONJUNTO  test (os 25, padrão) ou full (os 219)
#   GERADOR_PRS       índices separados por espaço (padrão: todos do conjunto)
#   GERADOR_PARALELO  PRs ao mesmo tempo (padrão 3)
#   RB_CONFIG_*       passam ao agente (RB_CONFIG_MODEL, padrão deepseek/deepseek-flash)
# O log de cada PR fica em $VVBUILDER_OUT/logs/<chave>.txt, para conferir o que o agente fez.
set -euo pipefail
: "${VVBUILDER_OUT:?sem VVBUILDER_OUT}"
case "${GERADOR_CONJUNTO:-test}" in
  test) manifest=/opt/reviewbench/corpus/test/test.json ;;
  full) manifest=/opt/reviewbench/corpus/manifest.json ;;
  *) echo "GERADOR_CONJUNTO: test ou full" >&2; exit 2 ;;
esac
base_dir="${VVBUILDER_OUT%/out}"
export MANIFEST="$manifest" REPOS="$base_dir/repos" PRS_DIR="$base_dir/pr" FINDINGS="$VVBUILDER_OUT/findings" LOGS="$VVBUILDER_OUT/logs"
export RB_CONFIG_MODEL="${RB_CONFIG_MODEL:-deepseek/deepseek-flash}" RB_CONFIG_FALLBACK="${RB_CONFIG_FALLBACK:-none}"
mkdir -p "$REPOS" "$PRS_DIR" "$FINDINGS" "$LOGS" "$HOME"

has() { local repo="$1"; shift; for s in "$@"; do GIT_NO_LAZY_FETCH=1 git -C "$repo" cat-file -e "$s^{commit}" 2>/dev/null || return 1; done; }

# Busca e checkout de um PR. Dois PRs do mesmo repositório podem rodar juntos: o lock do repositório os põe em fila
# (fetch e worktree mexem no mesmo .git), e cada PR revisa o próprio worktree.
preparar() {
  local repo="$1" base="$2" head="$3" pr_dir="$4"
  [ -d "$repo/.git" ] || git init -q "$repo"
  git -C "$repo" remote remove origin 2>/dev/null || true
  git -C "$repo" remote add origin "$5"
  # A busca usa o proxy do job: o portão libera o github.com só para esta rodada. O espelho do review-bench é o que o
  # juiz também usa.
  has "$repo" "$base" "$head" || GIT_LFS_SKIP_SMUDGE=1 git -C "$repo" fetch -q --filter=blob:none origin "$base" "$head" || true
  has "$repo" "$base" "$head" || { echo "   FAIL: sem base $base ou head $head no espelho"; return 1; }
  git -C "$repo" worktree prune
  GIT_LFS_SKIP_SMUDGE=1 git -C "$repo" worktree add -q --force --detach "$pr_dir/repo" "$head"
  git -C "$repo" diff "$base...$head" > "$pr_dir/diff.patch"
}

um() {
  local i="$1" entry nwo pr base head key repo pr_dir out log status=0
  entry=$(jq -c ".[$i]" "$MANIFEST")
  nwo=$(jq -r .nwo <<<"$entry"); pr=$(jq -r .pr_number <<<"$entry")
  base=$(jq -r .base <<<"$entry"); head=$(jq -r .head <<<"$entry")
  key="${nwo/\//_}_${pr}-${head:0:8}"; repo="$REPOS/${nwo/\//_}"; log="$LOGS/$key.txt"
  pr_dir="$PRS_DIR/$key"; out="$pr_dir/out"
  rm -rf "$pr_dir"; mkdir -p "$out" "$REPOS"
  {
    echo "== [$i] $nwo#$pr ($key)"
    if ! (flock 9; preparar "$repo" "$base" "$head" "$pr_dir" "https://github.com/review-bench/${nwo/\//_}.git") 9>"$repo.lock"; then
      return 0
    fi
    jq '{repo, pr_number: (.pr_number | tonumber), base, head, nwo, title, body}' <<<"$entry" > "$pr_dir/pr.json"
    # O agente roda sem o proxy: só alcança o modelo, pelo portão (ANTHROPIC_BASE_URL), e não o GitHub.
    env -u HTTP_PROXY -u HTTPS_PROXY -u http_proxy -u https_proxy -u NODE_USE_ENV_PROXY \
      OPENCODE_DISABLE_MODELS_FETCH=1 GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0='*' \
      RB_NWO="$nwo" RB_PR_NUMBER="$pr" RB_BASE="$base" RB_HEAD="$head" RB_AGENT=vvbuilder-revisor RB_REPO="$pr_dir/repo" \
      RB_DIFF="$pr_dir/diff.patch" RB_PR_JSON="$pr_dir/pr.json" RB_OUT="$out/findings.json" RB_ATTEMPT="${RB_ATTEMPT:-2}" \
      node /agent/agent.mjs || status=$?
    (flock 9; git -C "$repo" worktree remove --force "$pr_dir/repo" || true) 9>"$repo.lock"
    if [ "$status" -ne 0 ] || ! jq -e '.pr.head and (.findings | type == "array")' "$out/findings.json" >/dev/null 2>&1; then
      echo "   FAIL: saída $status sem findings válido"; return 0
    fi
    cp "$out/findings.json" "$FINDINGS/$key.json"
    echo "   ok: $(jq '.findings | length' "$out/findings.json") achado(s)"
  } >"$log" 2>&1
  echo "[$i] $key: $(tail -1 "$log")"
}
export -f has preparar um

count=$(jq length "$manifest")
indices="${GERADOR_PRS:-$(seq 0 $((count - 1)) | tr '\n' ' ')}"
echo "gerador: ${GERADOR_CONJUNTO:-test} ($count PRs), modelo $RB_CONFIG_MODEL, ${GERADOR_PARALELO:-3} por vez"
printf '%s\n' $indices | xargs -P "${GERADOR_PARALELO:-3}" -I{} bash -c 'um {}'
echo "gerador: $(find "$FINDINGS" -name '*.json' | wc -l) de $(wc -w <<<"$indices") PRs com findings"

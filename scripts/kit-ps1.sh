#!/usr/bin/env bash
# Constrói o kit de PS1 do worker (Ghidra, mkpsxiso, PCSX-Redux) em .cache/kit-ps1, só quando worker/ps1/Dockerfile mudou.
# O worker/Dockerfile copia dessa pasta (contexto "ps1" no docker-compose.yml): o update do worker não recompila o
# emulador, por mais que o cache do builder tenha sido limpo.
#
# Uso:  scripts/kit-ps1.sh [opções do docker buildx build, ex.: --builder vvbuilder-limitado]
#       scripts/kit-ps1.sh --versao     só diz a versão que o worker/ps1/Dockerfile pede
#       scripts/kit-ps1.sh --precisa    sai 0 se o kit precisa ser construído, 1 se o da pasta já serve
# Compilações em paralelo: VVBUILDER_BUILD_JOBS (do ambiente ou do .env), como segredo do build, fora da chave do cache.
#
# O kit é opcional: só com VVBUILDER_KIT_PS1=1 (do ambiente ou do .env), para projetos de engenharia reversa de PS1 (o
# DW3). Desligado, este script não faz nada e o worker sai sem o kit (docker-compose.yml). Uma máquina que já tinha o
# kit construído antes da opção existir (.cache/kit-ps1/.versao, sem a variável no .env) ganha VVBUILDER_KIT_PS1=1 no
# .env na primeira vez, para não perder o kit no próximo update.
set -euo pipefail
cd "$(dirname "$0")/.."

DOCKERFILE="worker/ps1/Dockerfile"
KIT=".cache/kit-ps1"
versao="$(sha256sum "$DOCKERFILE" | cut -c1-16)"
atual="$(cat "$KIT/.versao" 2>/dev/null || true)"

case "${1:-}" in
  --versao) echo "$versao"; exit 0 ;;
esac

if [ -z "${VVBUILDER_KIT_PS1+x}" ] && [ -f .env ] && grep -q '^VVBUILDER_KIT_PS1=' .env; then
  VVBUILDER_KIT_PS1="$(sed -n 's/^VVBUILDER_KIT_PS1=//p' .env | tail -n1 | tr -d "\"'")"
elif [ -z "${VVBUILDER_KIT_PS1+x}" ] && [ -n "$atual" ] && [ -f .env ]; then
  echo "VVBUILDER_KIT_PS1=1" >> .env
  VVBUILDER_KIT_PS1=1
  echo "[kit-ps1] esta máquina já usava o kit ($KIT): VVBUILDER_KIT_PS1=1 gravado no .env"
fi
if [ -z "${VVBUILDER_KIT_PS1:-}" ]; then
  [ "${1:-}" = "--precisa" ] && exit 1
  echo "[kit-ps1] desligado (VVBUILDER_KIT_PS1 vazio): o worker sai sem o kit de PS1"
  exit 0
fi

case "${1:-}" in
  --precisa) [ "$atual" != "$versao" ]; exit $? ;;
esac

if [ "$atual" = "$versao" ]; then
  echo "[kit-ps1] $versao já está em $KIT"
  exit 0
fi

jobs="${VVBUILDER_BUILD_JOBS:-}"
if [ -z "$jobs" ] && [ -f .env ]; then
  jobs="$(sed -n 's/^VVBUILDER_BUILD_JOBS=//p' .env | tail -n1 | tr -d "\"'")"
fi
segredo=()
[ -n "$jobs" ] && segredo=(--secret "id=build_jobs,env=VVBUILDER_BUILD_JOBS")

echo "[kit-ps1] construindo $versao (antes: ${atual:-nenhum}; jobs: ${jobs:-todos os núcleos})"
novo="$KIT.novo"
rm -rf "$novo"
mkdir -p "$(dirname "$KIT")"
VVBUILDER_BUILD_JOBS="$jobs" docker buildx build "$@" "${segredo[@]}" -f "$DOCKERFILE" --target kit \
  --output "type=local,dest=$novo" worker/ps1
# Sem o emulador e o Ghidra na saída, o kit não serve: nada troca.
test -x "$novo/pcsx-redux/bin/pcsx-redux" && test -x "$novo/ghidra/support/analyzeHeadless" \
  && test -x "$novo/jdk-21/bin/java" && test -d "$novo/mkpsxiso/bin"
echo "$versao" > "$novo/.versao"
rm -rf "$KIT"
mv "$novo" "$KIT"
echo "[kit-ps1] $versao pronto em $KIT"

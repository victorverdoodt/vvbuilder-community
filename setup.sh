#!/bin/sh
# Prepara o .env na primeira vez: copia o .env.example e gera as senhas e segredos que estiverem vazios.
# Rodar de novo só preenche o que faltar (não troca o que já existe). Depois: docker compose up -d --build
# (com o kit de PS1, VVBUILDER_KIT_PS1=1 no .env: scripts/kit-ps1.sh antes do build).
# Modo local (--local): só o VVBuilder e o vvpost-community, sem o tenant; gera só o que o docker-compose.local.yml usa.
# Depois: docker compose -f docker-compose.local.yml up -d (baixa as imagens do ghcr.io; --build monta do código)
set -eu
cd "$(dirname "$0")"
local_mode=
[ "${1:-}" = "--local" ] && local_mode=1
[ -f .env ] || cp .env.example .env
gen() { openssl rand -hex "${2:-16}"; }
if [ -n "$local_mode" ]; then
  keys="POSTGRES_PASSWORD WORKER_TOKEN DEMO_API_TOKEN VVBUILDER_SECRET_KEY"
else
  keys="POSTGRES_PASSWORD KEYCLOAK_ADMIN_PASSWORD TENANT_ADMIN_CLIENT_SECRET TENANT_WORKER_CLIENT_SECRET WORKER_TOKEN
        DEMO_API_TOKEN TENANT_ADMIN_PASSWORD TENANT_DEV_PASSWORD TENANT_AUDITOR_PASSWORD VVBUILDER_SECRET_KEY
        LANGFUSE_PUBLIC_KEY LANGFUSE_SECRET_KEY LANGFUSE_ADMIN_PASSWORD LANGFUSE_SALT LANGFUSE_ENCRYPTION_KEY LANGFUSE_NEXTAUTH_SECRET
        LANGFUSE_CLICKHOUSE_PASSWORD LANGFUSE_REDIS_PASSWORD LANGFUSE_MINIO_PASSWORD"
fi
for key in $keys; do
  value=$(sed -n "s/^$key=//p" .env | tail -1)
  [ -n "$value" ] && continue
  size=16; prefix=
  case "$key" in
    VVBUILDER_SECRET_KEY|LANGFUSE_ENCRYPTION_KEY|LANGFUSE_NEXTAUTH_SECRET) size=32 ;;
    LANGFUSE_PUBLIC_KEY) prefix=pk-lf- ;;
    LANGFUSE_SECRET_KEY) prefix=sk-lf- ;;
  esac
  if grep -q "^$key=" .env; then
    sed -i.bak "s|^$key=.*|$key=$prefix$(gen "$key" $size)|" .env && rm -f .env.bak
  else
    echo "$key=$prefix$(gen "$key" $size)" >> .env
  fi
  echo "gerado: $key"
done
# O grupo do socket do Docker: o worker cria os sandboxes dos agentes e faz o build do release por ele.
if [ -S /var/run/docker.sock ] && ! grep -q "^DOCKER_GID=" .env; then
  echo "DOCKER_GID=$(stat -c %g /var/run/docker.sock 2>/dev/null || stat -f %g /var/run/docker.sock)" >> .env
fi
# O kit de PS1 é opcional (VVBUILDER_KIT_PS1): a máquina que já o tinha construído antes da opção continua com ele.
if [ -f .cache/kit-ps1/.versao ] && ! grep -q "^VVBUILDER_KIT_PS1=" .env; then
  echo "VVBUILDER_KIT_PS1=1" >> .env
  echo "mantido: VVBUILDER_KIT_PS1=1 (o kit de PS1 já está em .cache/kit-ps1)"
fi
chmod 600 .env
if [ -n "$local_mode" ]; then
  [ -d "${VVPOST_CORE_DIR:-../vvpost-community}" ] || echo "aviso: falta o vvpost-community em ${VVPOST_CORE_DIR:-../vvpost-community} (git clone https://github.com/victorverdoodt/vvpost-community)"
  echo "Pronto (modo local). Suba com: docker compose -f docker-compose.local.yml up -d  (baixa as imagens prontas; --build monta do código) e abra http://localhost:8090"
  exit 0
fi
echo "Pronto. Logins do tenant (admin@, dev@ e auditor@vvbuilder.local), do Keycloak (admin) e do Langfuse (LANGFUSE_ADMIN_*): senhas no .env."

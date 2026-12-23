#!/bin/bash
# Roda do Mac (fora do GitHub Actions) os tenants ProSeleta *.selecao.net.br da expansão de 2026-12-23, para o caso de o
# Cloudflare devolver 403 aos runners do Actions (foi o que aconteceu com Objetiva, Univali, AvançaSP e ABCP).
# Zero Gemini, zero Serper. NÃO está agendado (plist só com ordem do usuário).
#
# Uso: scripts/rodar_expansao_local.sh [--dry-run]      (DATABASE_URL lido de $ENV_FILE, padrão ../.env.local do repo principal)
set -u
cd "$(dirname "$0")/.."
ENV_FILE="${ENV_FILE:-$HOME/notifica-vagas/.env.local}"
if [ -z "${DATABASE_URL:-}" ] && [ -f "$ENV_FILE" ]; then
  DATABASE_URL="$(grep '^DATABASE_URL' "$ENV_FILE" | head -1 | cut -d= -f2- | tr -d '"')"
  export DATABASE_URL
fi
falhou=0
for t in ipge igeduc itame seleconmt inbraedem talent aplicativa aigle indepac; do
  echo "=== $t ==="
  python3 scripts/rodar_proseleta_sul.py --tenant "$t" "$@" || { echo "FALHOU: $t"; falhou=1; }
done
exit $falhou

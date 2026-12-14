#!/usr/bin/env bash
# Deploy (or update) the public Cachegate demo on a VM that already runs the Cred demo's Caddy
# (github.com/humorouswarrior/Cred-Support-Agent, deploy/vm): Docker network vm_default, /srv/caddy-sites.
#
#   CLOUD_KEY_FILE=~/.config/cred-demo/groq_key deploy/vm/deploy.sh ubuntu@203.0.113.7 [ssh key]
#
# Builds the image here (a 1 GB VM builds slowly) and streams it over ssh, writes .env on the VM with the
# API key sent over ssh's stdin (never on a command line), keeps one admin key in
# ~/.config/cachegate/admin_key on this machine, writes the Caddy site, and waits for HTTPS.
# Models: a hosted OpenAI-compatible API (default: Groq's free tier), allowlisted; offline embeddings.
set -euo pipefail

target="${1:?usage: deploy.sh user@host [ssh-key]}"
key="${2:-$HOME/.ssh/oracle_cred}"
host="${target#*@}"
site="${SITE_HOST:-cachegate.${host//./-}.sslip.io}"
models="${ALLOWED_MODELS:-qwen/qwen3.8-27b,mock-large}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(git -C "$here" rev-parse --show-toplevel)"
ssh_=(ssh -i "$key" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 "$target")
: "${CLOUD_KEY_FILE:?set CLOUD_KEY_FILE to a file holding the API key}"

[[ -z "$(git -C "$repo" status --porcelain)" ]] || echo "note: uncommitted changes are NOT deployed (the image is built from HEAD)" >&2
[[ "$("${ssh_[@]}" uname -m)" == "$(uname -m)" ]] || { echo "the VM's CPU architecture differs from this machine's" >&2; exit 1; }
"${ssh_[@]}" 'sudo docker network inspect vm_default >/dev/null && test -d /srv/caddy-sites' \
  || { echo "deploy the Cred demo first (network vm_default, /srv/caddy-sites)" >&2; exit 1; }

echo "== building the image from HEAD ($(git -C "$repo" rev-parse --short HEAD))"
git -C "$repo" archive --format=tar HEAD | DOCKER_BUILDKIT=0 docker build -q -t cachegate:deploy - >/dev/null
echo "== streaming it to the VM"
docker save cachegate:deploy | gzip -1 | "${ssh_[@]}" 'gunzip | sudo docker load -q'

echo "== settings"
admin_file="$HOME/.config/cachegate/admin_key"
if [[ ! -s "$admin_file" ]]; then
  mkdir -p "$(dirname "$admin_file")" && (umask 077 && openssl rand -hex 24 > "$admin_file")
fi
tar -C "$here" -c compose.yaml | "${ssh_[@]}" 'mkdir -p ~/cachegate && tar -x -C ~/cachegate'
{
  printf 'ADMIN_API_KEY=%s\n' "$(tr -d '[:space:]' < "$admin_file")"
  printf 'DEFAULT_PROVIDER=openai\nOPENAI_BASE_URL=%s\n' "${OPENAI_BASE_URL:-https://api.groq.com/openai/v1}"
  printf 'OPENAI_API_KEY=%s\n' "$(tr -d '[:space:]' < "$CLOUD_KEY_FILE")"
  printf 'ALLOWED_MODELS=%s\nEMBEDDING_BACKEND=hash\n' "$models"
  printf 'GLOBAL_DAILY_TOKEN_LIMIT=%s\n' "${GLOBAL_DAILY_TOKEN_LIMIT:-150000}"
  printf 'DEMO_SIGNUP=true\nDEMO_RPM=10\nDEMO_DAILY_TOKEN_LIMIT=20000\nDEMO_KEY_TTL_HOURS=24\nDEMO_KEYS_PER_IP_PER_DAY=5\n'
  printf 'DEFAULT_RPM=30\nDEFAULT_DAILY_TOKEN_LIMIT=100000\nMOCK_LATENCY_MS=800\n'
} | "${ssh_[@]}" 'umask 077 && cat > ~/cachegate/.env'
sed "s/^SITE {/$site {/" "$here/cachegate.caddy" | "${ssh_[@]}" 'sudo tee /srv/caddy-sites/cachegate.caddy >/dev/null'

echo "== starting"
"${ssh_[@]}" 'cd ~/cachegate && sudo docker compose up -d --wait --remove-orphans && sudo docker image prune -f >/dev/null \
  && sudo docker exec vm-caddy-1 caddy reload --config /etc/caddy/Caddyfile'

echo "== waiting for https://$site"
for _ in $(seq 1 30); do
  if curl -fsS -m 10 -o /dev/null "https://$site/readyz"; then echo "live: https://$site/"; exit 0; fi
  sleep 10
done
echo "not answering yet: ssh in and run 'cd ~/cachegate && sudo docker compose logs'" >&2
exit 1

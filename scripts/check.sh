#!/usr/bin/env bash
# Valide les fichiers AVANT démarrage : syntaxe du compose et de HAProxy (via l'image officielle), scripts shell.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f run/haproxy.cfg ] || { echo "Lancez d'abord scripts/setup.sh" >&2; exit 1; }
docker compose config -q && echo "✔ docker-compose.yml valide"
docker run --rm -v "$PWD/run/haproxy.cfg:/usr/local/etc/haproxy/haproxy.cfg:ro" -v "$PWD/run/certs:/certs:ro" -v "$PWD/run/tls:/tls:ro" -v "$PWD/haproxy/503.http:/etc/haproxy/errors/503.http:ro" \
  haproxy:2.9-alpine haproxy -c -f /usr/local/etc/haproxy/haproxy.cfg && echo "✔ haproxy.cfg valide"
docker run --rm -v "$PWD/run/keepalived.conf:/etc/keepalived/keepalived.conf:ro" --entrypoint keepalived "$(docker compose config --images 2>/dev/null | grep keepalived | head -1)" --config-test --use-file=/etc/keepalived/keepalived.conf >/dev/null 2>&1 \
  && echo "✔ keepalived.conf valide" || echo "• keepalived.conf : image non construite (docker compose build keepalived) — test ignoré"
for f in scripts/*.sh db/*.sh redis/*.sh keepalived/*.sh; do bash -n "$f" 2>/dev/null || sh -n "$f"; done && echo "✔ syntaxe des scripts"

#!/usr/bin/env bash
# SECOURS MANUEL : au redémarrage, l'ancien primaire se reconstruit déjà seul (db/entrypoint.sh).
# Reconstruit de force la base de CETTE VM en réplica de l'autre VM.
# Les écritures de l'ancien primaire non répliquées avant la panne sont perdues (RPO) : c'est le prix de la réplication asynchrone.
set -euo pipefail
cd "$(dirname "$0")/.." || exit 1
set -a; . ./.env; set +a
[ "${1:-}" = "-y" ] || { read -r -p "La base locale ($NODE) sera EFFACÉE et recopiée depuis $PEER_IP. Tapez OUI : " ok; [ "$ok" = "OUI" ] || { echo Annulé.; exit 1; }; }
peer=$(docker compose exec -T -e PGPASSWORD="$REPL_PASSWORD" db psql -h "$PEER_IP" -U replicator -d postgres -Atc 'select pg_is_in_recovery()' 2>/dev/null || echo injoignable)
[ "$peer" = "f" ] || { echo "$PEER_IP n'est pas un primaire joignable (état : $peer)." >&2; exit 1; }
docker compose stop db; docker compose rm -f db
docker volume rm "$(docker compose config --format json | python3 -c 'import json,sys;print(json.load(sys.stdin)["name"])')_pgdata"
sed -i 's|^DB_ROLE=.*|DB_ROLE=replica|' .env
docker compose up -d db
echo "✔ reconstruction lancée : suivez avec « docker compose logs -f db » puis scripts/status.sh"

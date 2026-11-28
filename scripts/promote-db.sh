#!/usr/bin/env bash
# SECOURS MANUEL. En fonctionnement normal la promotion est automatique (db/failover.sh, FAILOVER_AFTER s après la perte du primaire).
# Promeut le réplica PostgreSQL de CETTE VM en primaire (utile si FAILOVER_AFTER est très grand ou si la bascule automatique est désactivée).
# Les applications (DB_HOSTS multi-hôtes + target_session_attrs=read-write) basculent seules vers le nouveau primaire.
set -euo pipefail
cd "$(dirname "$0")/.." || exit 1
set -a; . ./.env; set +a
start=$(date +%s)
[ "$(docker compose exec -T db psql -U postgres -Atc 'select pg_is_in_recovery()')" = "t" ] || { echo "Ce nœud est déjà primaire : rien à faire."; exit 0; }
# garde-fou anti « split-brain » : on refuse si l'autre nœud répond encore comme primaire
peer=$(docker compose exec -T -e PGPASSWORD="$REPL_PASSWORD" db psql -h "$PEER_IP" -U replicator -d postgres -Atc 'select pg_is_in_recovery()' 2>/dev/null || echo injoignable)
if [ "$peer" = "f" ] && [ "${FORCE:-0}" != "1" ]; then
  echo "REFUS : le primaire $PEER_IP répond encore. Deux primaires = perte de données. Arrêtez-le d'abord (ou FORCE=1)." >&2; exit 1
fi
docker compose exec -T db psql -U postgres -Atc "select pg_promote(true, 60)" >/dev/null
for s in vm1_slot vm2_slot; do
  docker compose exec -T db psql -U postgres -Atc "select pg_create_physical_replication_slot('$s') where not exists (select 1 from pg_replication_slots where slot_name='$s')" >/dev/null
done
sed -i 's|^DB_ROLE=.*|DB_ROLE=primary|' .env
echo "✔ $NODE est maintenant PRIMAIRE (promotion en $(( $(date +%s) - start )) s)."
echo "  Quand l'ancienne VM revient, elle se reconstruit seule en réplica au démarrage de son conteneur db."

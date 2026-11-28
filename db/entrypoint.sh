#!/bin/sh
# PostgreSQL avec bascule AUTOMATIQUE (2 nœuds).
#  - DB_ROLE=primary : initialisation normale (premier démarrage de la VM1).
#  - DB_ROLE=replica : clone du primaire (pg_basebackup) puis streaming (premier démarrage de la VM2).
#  - db/failover.sh (lancé en arrière-plan) : le réplica se promeut seul quand le primaire reste injoignable.
#  - Au redémarrage, un ancien primaire qui découvre que l'autre nœud a été promu (timeline plus récente)
#    se reconstruit tout seul en réplica : plus aucune commande manuelle après une panne.
set -eu
PGDATA=/var/lib/postgresql/data
PEER="$PRIMARY_IP"

peer_q() { PGCONNECT_TIMEOUT=2 PGPASSWORD="$REPL_PASSWORD" psql -h "$PEER" -U replicator -d postgres -Atc "$1" 2>/dev/null; }
# crée le slot de ce nœud sur le primaire s'il manque (évite une boucle d'échec de pg_basebackup)
ensure_slot() { peer_q "select pg_create_physical_replication_slot('${NODE}_slot') where not exists (select 1 from pg_replication_slots where slot_name='${NODE}_slot')" >/dev/null || true; }
clone_from_peer() {
  mkdir -p "$PGDATA"; chown postgres:postgres "$PGDATA"; chmod 700 "$PGDATA"
  until { ensure_slot; PGPASSWORD="$REPL_PASSWORD" su-exec postgres pg_basebackup -h "$PEER" -U replicator -D "$PGDATA" -R -X stream -S "${NODE}_slot" -c fast; }; do
    echo "[db] primaire $PEER injoignable, nouvel essai dans 5 s"; rm -rf "${PGDATA:?}"/* "${PGDATA:?}"/.[!.]* 2>/dev/null || true; sleep 5
  done
}

if [ ! -s "$PGDATA/PG_VERSION" ]; then
  if [ "${DB_ROLE:-primary}" = "replica" ]; then clone_from_peer; echo "[db] réplica initialisé depuis $PEER"; fi
elif [ ! -f "$PGDATA/standby.signal" ]; then
  # données d'un primaire : si l'autre nœud est devenu primaire avec une timeline plus récente, ce nœud est périmé
  if [ "$(peer_q 'select pg_is_in_recovery()' || true)" = "f" ]; then
    mine=$(su-exec postgres pg_controldata "$PGDATA" | awk -F: '/Latest checkpoint.s TimeLineID/{gsub(/ /,"",$2); print $2}')
    theirs=$(peer_q "select (('x'||substr(pg_walfile_name(pg_current_wal_lsn()),1,8))::bit(32))::int" || echo 0)
    if [ "${theirs:-0}" -gt "${mine:-0}" ]; then
      echo "[db] $PEER a été promu (timeline $theirs > $mine) : ce nœud était l'ancien primaire, reconstruction en réplica"
      rm -rf "${PGDATA:?}"/* "${PGDATA:?}"/.[!.]* 2>/dev/null || true
      clone_from_peer; echo "[db] ancien primaire reconstruit en réplica de $PEER"
    else
      echo "[db] ATTENTION : $PEER est aussi primaire (timeline $theirs, locale $mine) : démarrage sans reconstruction, vérifiez à la main" >&2
    fi
  fi
fi

[ -f /failover.sh ] && { sh /failover.sh & }
exec docker-entrypoint.sh postgres \
  -c listen_addresses="127.0.0.1,$NODE_IP" \
  -c hba_file=/etc/postgresql/pg_hba.conf \
  -c password_encryption=scram-sha-256 \
  -c wal_level=replica -c max_wal_senders=10 -c max_replication_slots=10 -c wal_keep_size=512MB -c max_slot_wal_keep_size=2GB -c hot_standby=on \
  -c max_connections=100 -c shared_buffers=64MB -c work_mem=4MB \
  -c log_min_duration_statement=500

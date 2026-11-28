#!/bin/sh
# Surveillance de la bascule PostgreSQL (tourne dans le conteneur db, sur chaque VM).
#  - Réplica : si le primaire reste injoignable FAILOVER_AFTER secondes, il se promeut.
#    Garde-fou : on n'arme la promotion qu'après avoir VU le primaire au moins une fois, ou après FAILOVER_GRACE secondes
#    (évite de promouvoir pendant un redémarrage simultané des deux VM).
#  - Primaire : si l'autre nœud est lui aussi primaire avec une timeline plus récente (il a été promu pendant
#    une coupure), ce nœud est périmé : il s'arrête, redémarre et se reconstruit en réplica (db/entrypoint.sh).
# Limite connue (2 nœuds, pas de témoin) : une coupure RÉSEAU entre les VM, sans panne réelle, peut provoquer une promotion inutile ;
# les écritures faites sur l'ancien primaire pendant la coupure sont alors perdues à la reprise.
PEER="$PRIMARY_IP"; AFTER="${FAILOVER_AFTER:-10}"; GRACE="${FAILOVER_GRACE:-60}"; EVERY=2
PGDATA=/var/lib/postgresql/data
loc()  { su-exec postgres psql -U postgres -Atc "$1" 2>/dev/null; }
peer() { PGCONNECT_TIMEOUT=2 PGPASSWORD="$REPL_PASSWORD" psql -h "$PEER" -U replicator -d postgres -Atc "$1" 2>/dev/null; }
TLI="select (('x'||substr(pg_walfile_name(pg_current_wal_lsn()),1,8))::bit(32))::int"
log() { echo "[failover] $*"; }

down=0; seen=0; start=$(date +%s)
while :; do
  sleep "$EVERY"
  me=$(loc "select pg_is_in_recovery()") || continue
  [ -n "$me" ] || continue
  ps=$(peer "select pg_is_in_recovery()") || ps=x
  [ -n "$ps" ] || ps=x
  if [ "$me" = "t" ]; then
    if [ "$ps" = "f" ]; then seen=1; down=0; continue; fi
    down=$((down + EVERY))
    if [ "$down" -ge "$AFTER" ] && { [ "$seen" = 1 ] || [ $(( $(date +%s) - start )) -ge "$GRACE" ]; }; then
      log "primaire $PEER injoignable depuis ${down}s : promotion automatique de $NODE"
      if loc "select pg_promote(true, 60)" >/dev/null; then
        for s in vm1_slot vm2_slot; do
          loc "select pg_create_physical_replication_slot('$s') where not exists (select 1 from pg_replication_slots where slot_name='$s')" >/dev/null
        done
        log "✔ $NODE est maintenant PRIMAIRE"
      else
        log "échec de la promotion, nouvel essai"
      fi
      down=0
    fi
  else
    down=0
    if [ "$ps" = "f" ]; then
      mt=$(loc "$TLI") || mt=0; pt=$(peer "$TLI") || pt=0
      if [ "${pt:-0}" -gt "${mt:-0}" ]; then
        log "$PEER est primaire avec une timeline plus récente ($pt > $mt) : ce nœud est périmé, arrêt pour reconstruction"
        su-exec postgres pg_ctl stop -D "$PGDATA" -m fast
        exit 0
      fi
    fi
  fi
done

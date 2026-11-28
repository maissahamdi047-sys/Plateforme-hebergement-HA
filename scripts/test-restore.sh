#!/usr/bin/env bash
# Test de restauration : restaure la dernière sauvegarde de chaque base dans un PostgreSQL jetable et compare les contenus.
# Une sauvegarde qui n'a jamais été restaurée n'est pas une sauvegarde : à exécuter chaque mois (preuve pour le SMCA).
set -euo pipefail
cd "$(dirname "$0")/.." || exit 1
set -a; . ./.env; set +a
DEST="${BACKUP_DIR:-/var/backups/hosting}"; C=hp-restore-test; rc=0
trap 'docker rm -f $C >/dev/null 2>&1 || true' EXIT
docker run -d --rm --name $C -e POSTGRES_PASSWORD=test postgres:16-alpine >/dev/null
for _ in $(seq 1 30); do docker exec $C pg_isready -U postgres >/dev/null 2>&1 && break; sleep 1; done
sleep 2
check() { # base  table_principale  table_secondaire
  local db=$1 f; f=$(ls -1t "$DEST/$db"-*.dump 2>/dev/null | head -1) || true
  [ -n "${f:-}" ] || { echo "✘ $db : aucune sauvegarde dans $DEST"; rc=1; return; }
  [ ! -f "$f.sha256" ] || (cd "$DEST" && sha256sum -c "$(basename "$f").sha256" >/dev/null) || { echo "✘ $db : somme de contrôle invalide"; rc=1; return; }
  docker exec $C createdb -U postgres "$db"
  docker exec -i $C pg_restore -U postgres -d "$db" --no-owner --no-privileges --exit-on-error < "$f"
  local age=$(( ($(date +%s) - $(stat -c %Y "$f")) / 60 ))
  local a b; a=$(docker exec $C psql -U postgres -d "$db" -Atc "select count(*) from $2"); b=$(docker exec $C psql -U postgres -d "$db" -Atc "select count(*) from $3")
  echo "✔ $db : $(basename "$f") restaurée (âge $age min) — $2=$a, $3=$b"
  [ "$a" -gt 0 ] || { echo "✘ $db : table $2 vide"; rc=1; }
}
check helpdesk tickets users
check shop shop_products shop_orders
[ $rc -eq 0 ] && echo "TEST DE RESTAURATION : RÉUSSI ($(date '+%F %T'))" || echo "TEST DE RESTAURATION : ÉCHEC"
exit $rc

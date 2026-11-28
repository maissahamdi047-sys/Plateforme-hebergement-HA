#!/usr/bin/env bash
# Sauvegarde logique des deux bases (+ rôles). À planifier sur la VM2 : la copie est ainsi prise sur le RÉPLICA
# (aucune charge sur le primaire) et stockée sur une autre machine que les données de production.
#   crontab :  15 2 * * *  cd ~/hosting-platform && scripts/backup.sh >> /var/log/hosting-backup.log 2>&1
set -euo pipefail
cd "$(dirname "$0")/.." || exit 1
set -a; . ./.env; set +a
DEST="${BACKUP_DIR:-/var/backups/hosting}"; KEEP="${BACKUP_KEEP_DAYS:-14}"; TS=$(date +%Y%m%d-%H%M%S)
mkdir -p "$DEST"
for db in helpdesk shop; do
  f="$DEST/$db-$TS.dump"
  docker compose exec -T db pg_dump -U postgres -Fc "$db" > "$f"
  [ -s "$f" ] || { echo "ÉCHEC : sauvegarde $db vide" >&2; rm -f "$f"; exit 1; }
  (cd "$DEST" && sha256sum "$(basename "$f")" > "$(basename "$f").sha256")
  echo "$(date '+%F %T') OK $db -> $f ($(du -h "$f" | cut -f1))"
done
docker compose exec -T db pg_dumpall -U postgres --globals-only > "$DEST/globals-$TS.sql"
find "$DEST" -type f \( -name '*.dump' -o -name '*.sha256' -o -name 'globals-*.sql' \) -mtime +"$KEEP" -delete
echo "$(date '+%F %T') rétention : fichiers de plus de $KEEP jours supprimés"

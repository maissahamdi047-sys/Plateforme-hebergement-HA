#!/usr/bin/env bash
# Restaure UNE base depuis une sauvegarde. À lancer sur le nœud PRIMAIRE. Les réplicas suivent automatiquement.
#   scripts/restore.sh <helpdesk|shop> /var/backups/hosting/helpdesk-AAAAMMJJ-HHMMSS.dump
set -euo pipefail
cd "$(dirname "$0")/.." || exit 1
db="${1:-}"; file="${2:-}"
case "$db" in helpdesk|shop) ;; *) echo "Usage : $0 <helpdesk|shop> <fichier.dump>" >&2; exit 1;; esac
[ -s "$file" ] || { echo "Fichier introuvable : $file" >&2; exit 1; }
if [ -f "$file.sha256" ]; then (cd "$(dirname "$file")" && sha256sum -c "$(basename "$file").sha256") || { echo "Somme de contrôle invalide : sauvegarde corrompue" >&2; exit 1; }; fi
[ "$(docker compose exec -T db psql -U postgres -Atc 'select pg_is_in_recovery()')" = "f" ] || { echo "Ce nœud est un réplica : lancez la restauration sur le primaire." >&2; exit 1; }
read -r -p "ATTENTION : la base '$db' va être REMPLACÉE par $file. Tapez OUI pour continuer : " ok
[ "$ok" = "OUI" ] || { echo "Annulé."; exit 1; }
start=$(date +%s)
docker compose exec -T db psql -U postgres -v ON_ERROR_STOP=1 -c "DROP DATABASE IF EXISTS $db WITH (FORCE)" -c "CREATE DATABASE $db OWNER $db" -c "REVOKE ALL ON DATABASE $db FROM PUBLIC"
docker compose exec -T db pg_restore -U postgres -d "$db" --no-owner --role="$db" --exit-on-error < "$file"
echo "✔ base $db restaurée en $(( $(date +%s) - start )) s depuis $file"

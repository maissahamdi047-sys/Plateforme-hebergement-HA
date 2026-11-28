#!/usr/bin/env bash
# Exercice de continuité (ISO 22301 §8.5) : sonde le service via la VIP pendant qu'on provoque une panne,
# mesure l'indisponibilité réelle et écrit une fiche de preuve dans drills/.
#   scripts/drill.sh app   # arrête un conteneur applicatif de CETTE VM
#   scripts/drill.sh lb    # arrête HAProxy de CETTE VM (si elle détient la VIP : bascule keepalived)
#   scripts/drill.sh node  # arrête TOUTE la pile de CETTE VM (perte de la machine : VM1 ou VM2, la bascule est automatique)
#   scripts/drill.sh db    # arrête PostgreSQL de CETTE VM (si primaire : le réplica de l'autre VM se promeut seul)
set -euo pipefail
cd "$(dirname "$0")/.." || exit 1
set -a; . ./.env; set +a
sc="${1:-}"; DUR="${DURATION:-60}"
case "$sc" in app|lb|node|db) ;; *) echo "Usage : $0 <app|lb|node|db>" >&2; exit 1;; esac
URL="https://helpdesk.lab.local/ready"; mkdir -p drills
F="drills/$(date +%Y%m%d-%H%M%S)-$sc.md"; LOG=$(mktemp)
probe() { curl -sk --resolve "helpdesk.lab.local:443:$VIP" -o /dev/null -w '%{http_code}' --max-time 2 "$URL" 2>/dev/null || echo 000; }
echo "Exercice « $sc » sur $NODE — sonde via VIP $VIP pendant ${DUR}s. Confirmez (OUI) : "; read -r ok; [ "$ok" = "OUI" ] || exit 1
t0=$(date +%s); inject=$((t0+10)); restore=$((t0+DUR-20)); done_i=0; done_r=0
while [ "$(date +%s)" -lt $((t0+DUR)) ]; do
  now=$(date +%s)
  if [ $done_i = 0 ] && [ "$now" -ge $inject ]; then
    case "$sc" in
      app)  docker compose stop app1 app3 2>/dev/null || docker compose stop app1 ;;
      lb)   docker compose stop haproxy ;;
      node) docker compose stop ;;
      db)   docker compose stop db ;;
    esac; done_i=1; echo "$now INJECT" >> "$LOG"
  fi
  if [ $done_r = 0 ] && [ "$now" -ge $restore ]; then
    docker compose up -d >/dev/null 2>&1 || true; done_r=1; echo "$now RESTORE" >> "$LOG"
  fi
  echo "$now $(probe)" >> "$LOG"; sleep 1
done
total=$(grep -vc -e INJECT -e RESTORE "$LOG"); ko=$(grep -v -e INJECT -e RESTORE "$LOG" | awk '$2!="200"' | wc -l)
first_ko=$(grep -v -e INJECT -e RESTORE "$LOG" | awk '$2!="200"{print $1; exit}'); last_ko=$(grep -v -e INJECT -e RESTORE "$LOG" | awk '$2!="200"{l=$1} END{print l}')
{
echo "# Fiche d'exercice de continuité — scénario « $sc »"
echo; echo "- Date : $(date '+%F %T')  — nœud testé : $NODE  — VIP : $VIP"
echo "- Sondes : $total  — échecs : $ko  — disponibilité mesurée : $(awk -v t="$total" -v k="$ko" 'BEGIN{printf "%.1f", (t-k)*100/t}') %"
if [ "$ko" -gt 0 ]; then echo "- Indisponibilité (1er → dernier échec) : $((last_ko-first_ko+1)) s"; else echo "- Aucune interruption observée par le client."; fi
echo "- Objectif RTO du service : voir docs/SMCA.md §4"
echo "- Conclusion (à compléter par le responsable) : ☐ conforme  ☐ non conforme — actions : ..."
echo; echo '```'; cat "$LOG"; echo '```'
} > "$F"; rm -f "$LOG"
echo "Fiche écrite : $F"; sed -n 1,8p "$F"

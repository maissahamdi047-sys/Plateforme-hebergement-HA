#!/usr/bin/env bash
# Pare-feu (firewalld) : seul l'extérieur voit 80/443 (et Grafana 3000) ; les ports internes ne sont ouverts qu'à l'AUTRE VM.
set -euo pipefail
cd "$(dirname "$0")/.."
[ "$(id -u)" -eq 0 ] || { echo "Lancez avec sudo." >&2; exit 1; }
command -v firewall-cmd >/dev/null || { echo "firewalld absent : ouvrez à la main 80,443,3000 pour tous et, depuis l'autre VM uniquement : 5432,6379,26379,26380,8001-8004,8101-8102,8404,8405 + protocole VRRP (112)." >&2; exit 1; }
set -a; . ./.env; set +a
FW="firewall-cmd --permanent"
for p in 80/tcp 443/tcp 3000/tcp; do $FW --add-port=$p >/dev/null; done
$FW --remove-protocol=vrrp >/dev/null 2>&1 || true
$FW --add-rich-rule="rule family=ipv4 source address=$PEER_IP protocol value=vrrp accept" >/dev/null
for p in 5432 6379 26379 26380 8001 8002 8003 8004 8101 8102 8404 8405; do
  $FW --add-rich-rule="rule family=ipv4 source address=$PEER_IP port port=$p protocol=tcp accept" >/dev/null
done
firewall-cmd --reload >/dev/null
echo "✔ pare-feu configuré (ports internes ouverts uniquement à $PEER_IP)"

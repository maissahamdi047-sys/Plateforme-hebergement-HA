#!/usr/bin/env bash
# Prépare une VM : secrets, autorité de certification du labo, certificats, fichiers de configuration (dossier run/).
#   VM1 :  scripts/setup.sh vm1 <IP_VM1> <IP_VM2> <IP_VIRTUELLE>
#   VM2 :  copier d'abord .env et ca/ depuis VM1, puis :  scripts/setup.sh vm2
#   Régénérer certificats et configuration sans toucher aux secrets (après mise à jour du projet) :  scripts/setup.sh refresh
set -euo pipefail
cd "$(dirname "$0")/.."
ROLE="${1:-}"
usage() { sed -n '2,4p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }
need() { command -v "$1" >/dev/null || { echo "Commande manquante : $1" >&2; exit 1; }; }
need openssl; need sed; [ -n "${HP_IFACE:-}" ] || need ip
rnd() { openssl rand -hex "${1:-16}"; }
setvar() { if grep -q "^$1=" .env; then sed -i "s|^$1=.*|$1=$2|" .env; else echo "$1=$2" >> .env; fi; }
isip() { [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; }

case "$ROLE" in
  vm1)
    [ $# -eq 4 ] || usage
    VM1_IP="$2"; VM2_IP="$3"; VIP="$4"
    for i in "$VM1_IP" "$VM2_IP" "$VIP"; do isip "$i" || { echo "Adresse IP invalide : $i" >&2; exit 1; }; done
    [ ! -e .env ] || { echo ".env existe déjà : supprimez-le (et ca/) pour repartir de zéro." >&2; exit 1; }
    umask 077
    cat > .env <<ENV
# Généré par scripts/setup.sh — contient des secrets : ne jamais le publier.
NODE=vm1
NODE_IP=$VM1_IP
PEER_IP=$VM2_IP
VM1_IP=$VM1_IP
VM2_IP=$VM2_IP
VIP=$VIP
VIP_PREFIX=24
IFACE=eth0
KEEPALIVED_PRIORITY=150
VRRP_PASS=$(rnd 4)
VRID=51
DB_ROLE=primary
COMPOSE_PROFILES=vm1
DOMAIN_HELPDESK=helpdesk.lab.local
DOMAIN_SHOP=shop.lab.local
DOMAIN_GRAFANA=grafana.lab.local
DOMAIN_STATS=stats.lab.local
PG_SUPER_PASSWORD=$(rnd 16)
HD_DB_PASSWORD=$(rnd 16)
SHOP_DB_PASSWORD=$(rnd 16)
REPL_PASSWORD=$(rnd 16)
REDIS_PASSWORD=$(rnd 16)
SEED_PASSWORD=$(rnd 6)
GRAFANA_PASSWORD=$(rnd 8)
STATS_AUTH=admin:$(rnd 8)
SEED_DEMO=1
FAILOVER_AFTER=10
BACKUP_DIR=/var/backups/hosting
BACKUP_KEEP_DAYS=14
PEER_SSH=
ENV
    ;;
  vm2)
    [ -f .env ] && [ -f ca/lab-ca.key ] || { echo "Copiez d'abord .env et le dossier ca/ depuis la VM1 (scp -r)." >&2; exit 1; }
    set -a; . ./.env; set +a
    setvar NODE vm2; setvar NODE_IP "$VM2_IP"; setvar PEER_IP "$VM1_IP"; setvar KEEPALIVED_PRIORITY 100; setvar DB_ROLE replica; setvar COMPOSE_PROFILES vm2
    ;;
  refresh)
    [ -f .env ] && [ -f ca/lab-ca.key ] || { echo "Rien à rafraîchir : .env ou ca/ absent (lancez d'abord setup.sh vm1 / vm2)." >&2; exit 1; }
    set -a; . ./.env; set +a
    ;;
  *) usage ;;
esac
chmod 600 .env
# projets déjà installés : ajoute les variables manquantes
grep -q '^FAILOVER_AFTER=' .env || echo 'FAILOVER_AFTER=10' >> .env
for kv in DOMAIN_GRAFANA=grafana.lab.local DOMAIN_STATS=stats.lab.local; do grep -q "^${kv%%=*}=" .env || echo "$kv" >> .env; done
set -a; . ./.env; set +a

# ── interface réseau et préfixe de l'IP de CETTE VM (surcharge possible : HP_IFACE / HP_PREFIX) ──
IFACE_DET="${HP_IFACE:-$(ip -o -4 addr show | awk -v ip="$NODE_IP" '$4 ~ "^"ip"/" {print $2; exit}')}"
PREFIX_DET="${HP_PREFIX:-$(ip -o -4 addr show | awk -v ip="$NODE_IP" '$4 ~ "^"ip"/" {split($4,a,"/"); print a[2]; exit}')}"
[ -n "$IFACE_DET" ] || { echo "L'adresse $NODE_IP n'est configurée sur aucune interface de cette VM. Vérifiez l'IP donnée à setup.sh." >&2; exit 1; }
setvar IFACE "$IFACE_DET"; setvar VIP_PREFIX "${PREFIX_DET:-24}"
set -a; . ./.env; set +a

# ── autorité de certification du labo (une seule, partagée par les deux VM) puis certificats ──
umask 077
mkdir -p ca run/certs
if [ ! -f ca/lab-ca.key ]; then
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 1825 -sha256 \
    -subj "/CN=Hosting Lab CA" -keyout ca/lab-ca.key -out ca/lab-ca.crt 2>/dev/null
fi
for d in "$DOMAIN_HELPDESK" "$DOMAIN_SHOP" "$DOMAIN_GRAFANA" "$DOMAIN_STATS"; do
  openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -keyout "run/certs/$d.key" -subj "/CN=$d" -out "run/certs/$d.csr" 2>/dev/null
  printf 'subjectAltName=DNS:%s,IP:%s\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature\nextendedKeyUsage=serverAuth\n' "$d" "$VIP" > "run/certs/$d.ext"
  openssl x509 -req -in "run/certs/$d.csr" -CA ca/lab-ca.crt -CAkey ca/lab-ca.key -CAcreateserial -days 825 -sha256 -extfile "run/certs/$d.ext" -out "run/certs/$d.crt" 2>/dev/null
  cat "run/certs/$d.crt" "run/certs/$d.key" ca/lab-ca.crt > "run/certs/$d.pem"
  rm -f "run/certs/$d".{csr,ext,crt,key}
done
# certificat de CE nœud (Grafana :3000 et statistiques HAProxy :8404 en HTTPS) : valable pour les IP des deux VM et la VIP
mkdir -p run/tls
openssl req -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -keyout run/tls/node.key -subj "/CN=$NODE" -out run/tls/node.csr 2>/dev/null
printf 'subjectAltName=DNS:%s,DNS:vm1.lab.local,DNS:vm2.lab.local,IP:%s,IP:%s,IP:%s\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature\nextendedKeyUsage=serverAuth\n' "$NODE" "$VM1_IP" "$VM2_IP" "$VIP" > run/tls/node.ext
openssl x509 -req -in run/tls/node.csr -CA ca/lab-ca.crt -CAkey ca/lab-ca.key -CAcreateserial -days 825 -sha256 -extfile run/tls/node.ext -out run/tls/node.crt 2>/dev/null
cat run/tls/node.crt run/tls/node.key > run/tls/node.pem
rm -f run/tls/node.csr run/tls/node.ext
chmod 644 run/tls/*
chmod 644 run/certs/*.pem   # lisibles par le conteneur HAProxy ; le dossier reste privé à l'utilisateur
chmod 755 run run/certs run/tls

# ── génération des fichiers de configuration depuis les modèles ──
vars=(NODE NODE_IP PEER_IP VM1_IP VM2_IP VIP VIP_PREFIX IFACE KEEPALIVED_PRIORITY VRRP_PASS VRID DOMAIN_HELPDESK DOMAIN_SHOP DOMAIN_GRAFANA DOMAIN_STATS STATS_AUTH)
args=(); for v in "${vars[@]}"; do args+=(-e "s|@${v}@|${!v}|g"); done
sed "${args[@]}" haproxy/haproxy.cfg.tpl       > run/haproxy.cfg
sed "${args[@]}" keepalived/keepalived.conf.tpl > run/keepalived.conf
sed "${args[@]}" db/pg_hba.conf.tpl            > run/pg_hba.conf
sed "${args[@]}" prometheus/prometheus.yml.tpl > run/prometheus.yml
if grep -n '@[A-Z_0-9]*@' run/haproxy.cfg run/keepalived.conf run/pg_hba.conf run/prometheus.yml; then echo "Variable non remplacée (voir ci-dessus)" >&2; exit 1; fi
chmod 644 run/*.conf run/*.cfg run/*.yml 2>/dev/null || true

cat <<MSG

✔ $NODE prêt  (IP $NODE_IP, interface $IFACE, IP virtuelle $VIP)

Prochaines étapes :
  1. sudo scripts/firewall.sh                 # ouvre 80/443 et restreint les ports internes à l'autre VM
  2. docker compose up -d --build             # démarre les services de cette VM
  3. scripts/status.sh                        # vérifie l'état
$( [ "$NODE" = vm1 ] && cat <<M1
  Pour la VM2 : scp -r .env ca ${USER:-$(id -un)}@$VM2_IP:~/hosting-platform/   puis, sur la VM2 : scripts/setup.sh vm2
M1
)

Sur votre PC (Windows, PowerShell administrateur) :
  Add-Content C:\\Windows\\System32\\drivers\\etc\\hosts "$VIP $DOMAIN_HELPDESK $DOMAIN_SHOP $DOMAIN_GRAFANA $DOMAIN_STATS"
  Add-Content C:\\Windows\\System32\\drivers\\etc\\hosts "$VM1_IP vm1.lab.local"
  Add-Content C:\\Windows\\System32\\drivers\\etc\\hosts "$VM2_IP vm2.lab.local"
  puis importer ca/lab-ca.crt dans « Autorités de certification racines de confiance » (supprime l'avertissement du navigateur).
Comptes (HelpDesk et boutique) : admin et client, mot de passe : $SEED_PASSWORD
MSG

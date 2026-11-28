#!/usr/bin/env bash
# État de cette VM : qui détient l'IP virtuelle, rôle PostgreSQL et Redis, conteneurs.
cd "$(dirname "$0")/.." || exit 1; set -a; . ./.env; set +a
echo "== $NODE ($NODE_IP) =="
if ip -4 addr show | grep -q " $VIP/"; then echo "IP virtuelle $VIP : DÉTENUE par ce nœud (MASTER)"; else echo "IP virtuelle $VIP : non détenue (BACKUP)"; fi
rec=$(docker compose exec -T db psql -U postgres -Atc "select pg_is_in_recovery()" 2>/dev/null || echo "?")
case "$rec" in f) echo "PostgreSQL : PRIMAIRE";; t) echo "PostgreSQL : réplica (lecture seule)";; *) echo "PostgreSQL : injoignable";; esac
echo "Redis      : $(docker compose exec -T redis redis-cli -h "$NODE_IP" -a "$REDIS_PASSWORD" --no-auth-warning info replication 2>/dev/null | grep -E '^role' | tr -d '\r' || echo injoignable)"
echo; docker compose ps --format 'table {{.Service}}\t{{.Status}}'

#!/bin/sh
# Redis (maître ou réplica). Après une bascule le maître n'est plus forcément la VM1 :
# au démarrage on demande donc aux sentinelles qui est le maître courant.
set -eu
PORT="${REDIS_PORT:-6379}"; DATA="${DATA_DIR:-/data}"; CONF="${CONF_DIR:-/tmp}/redis.conf"
master_ip="$DEFAULT_MASTER_IP"; master_port="$PORT"
for s in $(echo "$SENTINELS" | tr ',' ' '); do
  r=$(timeout 2 redis-cli -h "${s%:*}" -p "${s##*:}" -a "$REDIS_PASSWORD" --no-auth-warning sentinel get-master-addr-by-name "$MASTER_NAME" 2>/dev/null | tr '\n' ' ') || r=""
  set -- $r   # réponse valide = exactement « ip port »
  if [ "$#" -eq 2 ]; then master_ip="$1"; master_port="$2"; echo "[redis] maître courant selon ${s} : $master_ip:$master_port"; break; fi
done
umask 077
cat > "$CONF" <<CFG
port $PORT
bind $NODE_IP
dir $DATA
appendonly yes
appendfsync everysec
requirepass $REDIS_PASSWORD
masterauth $REDIS_PASSWORD
maxmemory ${REDIS_MAXMEMORY:-128mb}
maxmemory-policy volatile-lru
replica-announce-ip $NODE_IP
protected-mode yes
CFG
if [ "$master_ip" != "$NODE_IP" ] || [ "$master_port" != "$PORT" ]; then echo "replicaof $master_ip $master_port" >> "$CONF"; echo "[redis] démarrage en RÉPLICA de $master_ip:$master_port"; else echo "[redis] démarrage en MAÎTRE"; fi
exec redis-server "$CONF"

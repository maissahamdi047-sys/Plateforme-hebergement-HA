#!/bin/sh
# Sentinelle Redis. La configuration n'est générée qu'au 1er démarrage : ensuite Sentinel la réécrit lui-même
# (maître courant, réplicas connus) et on la conserve sur le volume.
set -eu
PORT="${SENTINEL_PORT:-26379}"; DATA="${DATA_DIR:-/data}"; CONF="$DATA/sentinel.conf"
if [ ! -s "$CONF" ]; then
  umask 077
  cat > "$CONF" <<CFG
port $PORT
bind $NODE_IP
dir $DATA
protected-mode yes
requirepass $REDIS_PASSWORD
sentinel sentinel-pass $REDIS_PASSWORD
sentinel announce-ip $NODE_IP
sentinel announce-port $PORT
sentinel monitor $MASTER_NAME $DEFAULT_MASTER_IP ${REDIS_PORT:-6379} ${QUORUM:-2}
sentinel auth-pass $MASTER_NAME $REDIS_PASSWORD
sentinel down-after-milliseconds $MASTER_NAME ${DOWN_AFTER:-5000}
sentinel failover-timeout $MASTER_NAME 15000
sentinel parallel-syncs $MASTER_NAME 1
CFG
fi
exec redis-server "$CONF" --sentinel

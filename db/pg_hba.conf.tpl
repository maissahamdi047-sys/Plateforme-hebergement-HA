# Généré par scripts/setup.sh — seules les deux VM du projet peuvent se connecter
local   all           all                       trust
host    all           postgres  0.0.0.0/0       reject
host    all           all       127.0.0.1/32    scram-sha-256
host    all           all       @VM1_IP@/32     scram-sha-256
host    all           all       @VM2_IP@/32     scram-sha-256
host    replication   replicator @VM1_IP@/32    scram-sha-256
host    replication   replicator @VM2_IP@/32    scram-sha-256

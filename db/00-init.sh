#!/bin/sh
# Exécuté UNE fois, à la création du volume du PRIMAIRE (docker-entrypoint-initdb.d).
# Un rôle et une base par client : le HelpDesk ne peut pas lire la boutique, et inversement.
set -eu
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" <<SQL
CREATE ROLE helpdesk LOGIN PASSWORD '$HD_DB_PASSWORD';
CREATE ROLE shop LOGIN PASSWORD '$SHOP_DB_PASSWORD';
CREATE ROLE replicator REPLICATION LOGIN PASSWORD '$REPL_PASSWORD';
CREATE DATABASE helpdesk OWNER helpdesk;
CREATE DATABASE shop OWNER shop;
REVOKE ALL ON DATABASE helpdesk FROM PUBLIC;
REVOKE ALL ON DATABASE shop FROM PUBLIC;
SELECT pg_create_physical_replication_slot('vm1_slot');
SELECT pg_create_physical_replication_slot('vm2_slot');
SQL

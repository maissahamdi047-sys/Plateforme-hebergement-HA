#!/bin/sh
# Appelé par keepalived à chaque changement d'état (MASTER / BACKUP / FAULT) : la trace sert de preuve lors des exercices.
echo "$(date '+%Y-%m-%d %H:%M:%S') [keepalived] $1 $2 -> état $3"

#!/bin/sh
# Code 0 = HAProxy local répond. Sinon keepalived abaisse la priorité et l'IP virtuelle passe sur l'autre VM.
wget -q -T 1 -O /dev/null http://127.0.0.1:8081/lb-ok

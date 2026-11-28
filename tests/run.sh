#!/usr/bin/env bash
# Lance la suite de tests applicatifs (PostgreSQL et Redis locaux requis, voir tests/*.py pour les variables).
set -euo pipefail
cd "$(dirname "$0")/.." || exit 1
python3 -I tests/test_helpdesk.py app/app.py
python3 -I tests/test_shop.py shop/app.py

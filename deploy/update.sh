#!/usr/bin/env bash
# Обновить код и перезапустить: bash /opt/adbot/deploy/update.sh
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="$(basename "$DIR")"
cd "$DIR"
git pull --ff-only
.venv/bin/pip install -q -r requirements.txt
systemctl restart "$NAME"
systemctl --no-pager --lines=5 status "$NAME" || true

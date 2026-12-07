#!/usr/bin/env bash
# Обновить код и перезапустить: bash /opt/adbot/deploy/update.sh
# Заодно обновляет файл сервиса (лимиты памяти, сторож), поэтому вызывает install.sh: .env он не трогает.
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$DIR"
git pull --ff-only
bash deploy/install.sh

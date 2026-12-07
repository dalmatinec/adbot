#!/usr/bin/env bash
# Установка или обновление на Ubuntu/Debian. Запускать от root:
#   bash /opt/adbot/deploy/install.sh
# Имя сервиса = имя папки (/opt/adbot -> adbot), так можно поставить несколько копий бота.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="$(basename "$DIR")"
cd "$DIR"

if ! python3 -c "import venv, ensurepip" 2>/dev/null; then
    apt-get update -qq && apt-get install -y -qq python3-venv
fi
id "$NAME" >/dev/null 2>&1 || useradd --system --home "$DIR" --shell /usr/sbin/nologin "$NAME"

echo "==> Ставлю зависимости"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

if [ ! -f .env ]; then
    read -rp "Токен бота от @BotFather: " TOKEN
    read -rp "Ваш Telegram ID (несколько через запятую): " OWNERS
    printf 'BOT_TOKEN=%s\nOWNER_IDS=%s\nTZ_NAME=Asia/Almaty\nDATA_DIR=data\nLOG_LEVEL=INFO\n' "$TOKEN" "$OWNERS" > .env
fi
mkdir -p data
chown -R "$NAME:$NAME" data
chown "$NAME:$NAME" .env && chmod 600 .env

sed -e "s#/opt/adbot#$DIR#g" -e "s#^User=adbot#User=$NAME#" -e "s#^Group=adbot#Group=$NAME#" \
    deploy/adbot.service > "/etc/systemd/system/$NAME.service"
systemctl daemon-reload
systemctl enable "$NAME" >/dev/null
systemctl restart "$NAME"
sleep 3
systemctl --no-pager --lines=5 status "$NAME" || true
echo
echo "Готово. Логи: journalctl -u $NAME -f"
echo "Дальше: добавьте бота в чат админом и отправьте там /setgroup, потом /admin в личке"

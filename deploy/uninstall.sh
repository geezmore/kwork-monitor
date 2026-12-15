#!/usr/bin/env bash
# Удаление службы kwork-monitor. По умолчанию файлы проекта (.env, data/, logs/)
# в APP_DIR сохраняются. С флагом --purge каталог APP_DIR удаляется полностью.
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/kwork}"
SERVICE_NAME="kwork-monitor"
PURGE=0
for arg in "$@"; do
    case "$arg" in
        --purge) PURGE=1 ;;
        *) echo "Неизвестный аргумент: $arg" >&2; exit 2 ;;
    esac
done

if [ "$(id -u)" -ne 0 ]; then
    echo "Ошибка: запустите через sudo: sudo bash deploy/uninstall.sh" >&2
    exit 1
fi

systemctl disable --now "$SERVICE_NAME" 2>/dev/null || true
rm -f "/etc/systemd/system/$SERVICE_NAME.service"
systemctl daemon-reload
echo "Служба $SERVICE_NAME удалена."

if [ "$PURGE" -eq 1 ]; then
    rm -rf "$APP_DIR"
    echo "Каталог $APP_DIR удалён (--purge)."
else
    echo "Файлы в $APP_DIR сохранены (.env, data/, logs/). Полное удаление: sudo APP_DIR=$APP_DIR bash deploy/uninstall.sh --purge"
fi

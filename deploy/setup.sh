#!/usr/bin/env bash
# Установка на Ubuntu Server 24.04: пакеты, venv, системный пользователь,
# каталог /opt/kwork, systemd-служба kwork-monitor.
#
# Запуск (из распакованного проекта, с правами root):
#   sudo bash deploy/setup.sh
# Опции через переменные окружения:
#   APP_DIR=/opt/kwork      куда ставить           (по умолчанию /opt/kwork)
#   SERVICE_USER=kwork      системный пользователь (по умолчанию kwork)
# Флаг: --no-start — установить и включить службу, но не запускать сейчас.
#
# Идемпотентно: повторный запуск обновляет код и зависимости,
# существующие .env, data/ и logs/ не трогает.
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/kwork}"
SERVICE_USER="${SERVICE_USER:-kwork}"
SERVICE_NAME="kwork-monitor"
START_SERVICE=1

for arg in "$@"; do
    case "$arg" in
        --no-start) START_SERVICE=0 ;;
        -h|--help) echo "Usage: sudo bash deploy/setup.sh [--no-start]"; exit 0 ;;
        *) echo "Неизвестный аргумент: $arg" >&2; exit 2 ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ "$(basename "$SCRIPT_DIR")" = "deploy" ]; then
    SRC_DIR="$(dirname "$SCRIPT_DIR")"
else
    SRC_DIR="$SCRIPT_DIR"
fi

if [ "$(id -u)" -ne 0 ]; then
    echo "Ошибка: запустите через sudo: sudo bash deploy/setup.sh" >&2
    exit 1
fi

echo "==> SRC_DIR=$SRC_DIR"
echo "==> APP_DIR=$APP_DIR  SERVICE_USER=$SERVICE_USER"

# --- 1. Базовые пакеты -------------------------------------------------------
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y python3 python3-venv python3-pip ca-certificates rsync

# --- 2. Системный пользователь -------------------------------------------------
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
    echo "Создан пользователь $SERVICE_USER"
fi

# --- 3. Код в APP_DIR (не затирая .env, data/, logs/, .venv) --------------------
mkdir -p "$APP_DIR"
if [ "$SRC_DIR" != "$APP_DIR" ]; then
    rsync -a \
        --exclude '.env' \
        --exclude 'data/' \
        --exclude 'logs/' \
        --exclude '.venv/' \
        --exclude '__pycache__/' \
        --exclude '*.pyc' \
        "$SRC_DIR"/ "$APP_DIR"/
    echo "Код скопирован в $APP_DIR"
fi

# --- 4. Виртуальное окружение и зависимости -------------------------------------
if [ ! -x "$APP_DIR/.venv/bin/python" ]; then
    python3 -m venv "$APP_DIR/.venv"
fi
"$APP_DIR/.venv/bin/python" -m pip install --upgrade pip
"$APP_DIR/.venv/bin/python" -m pip install -r "$APP_DIR/requirements.txt"

# --- 5. Каталоги и .env ----------------------------------------------------------
mkdir -p "$APP_DIR/data" "$APP_DIR/logs"

ENV_CREATED=0
if [ ! -f "$APP_DIR/.env" ]; then
    cp "$APP_DIR/.env.example" "$APP_DIR/.env"
    ENV_CREATED=1
fi

# Права: код принадлежит пользователю службы, .env — только ему (640).
chown -R "$SERVICE_USER:$SERVICE_USER" "$APP_DIR"
chmod 640 "$APP_DIR/.env"

# --- 6. systemd-юниты: мониторинг + веб-интерфейс ----------------------------------
WEB_SERVICE_NAME="kwork-web"
sed -e "s#__APP_DIR__#$APP_DIR#g" -e "s#__SERVICE_USER__#$SERVICE_USER#g" \
    "$APP_DIR/deploy/kwork-monitor.service" > "/etc/systemd/system/$SERVICE_NAME.service"
chmod 644 "/etc/systemd/system/$SERVICE_NAME.service"
sed -e "s#__APP_DIR__#$APP_DIR#g" -e "s#__SERVICE_USER__#$SERVICE_USER#g" \
    "$APP_DIR/deploy/kwork-web.service" > "/etc/systemd/system/$WEB_SERVICE_NAME.service"
chmod 644 "/etc/systemd/system/$WEB_SERVICE_NAME.service"
systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null
systemctl enable "$WEB_SERVICE_NAME" >/dev/null
echo "Службы $SERVICE_NAME и $WEB_SERVICE_NAME установлены и включены в автозагрузку"
echo "Веб-интерфейс: http://<IP-сервера>:${WEB_PORT:-8080}/ (порт — WEB_PORT в .env, по умолчанию 8080)"

# --- 7. Проверка .env и (опционально) старт ------------------------------------------
env_val() { grep -E "^$1=" "$APP_DIR/.env" 2>/dev/null | head -n1 | cut -d= -f2- || true; }

if [ "$ENV_CREATED" -eq 1 ] \
   || [ -z "$(env_val TELEGRAM_BOT_TOKEN)" ] \
   || [ -z "$(env_val TELEGRAM_CHAT_ID)" ]; then
    cat <<EOF

[!] Заполните настройки:
  sudo nano $APP_DIR/.env
  (нужны как минимум KWORK_LOGIN, KWORK_PASSWORD, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID)

После заполнения выполните проверки и вход (важно: от имени пользователя службы,
чтобы cookies в data/cookies.json принадлежали ему):
  sudo -u $SERVICE_USER $APP_DIR/.venv/bin/python $APP_DIR/main.py --check
  sudo -u $SERVICE_USER $APP_DIR/.venv/bin/python $APP_DIR/main.py --login
  sudo -u $SERVICE_USER $APP_DIR/.venv/bin/python $APP_DIR/main.py --test-telegram

Затем старт службы:
  sudo systemctl restart $SERVICE_NAME
  sudo systemctl status $SERVICE_NAME
  sudo journalctl -u $SERVICE_NAME -f
EOF
    exit 0
fi

if [ "$START_SERVICE" -eq 1 ]; then
    systemctl restart "$SERVICE_NAME"
    systemctl restart "$WEB_SERVICE_NAME" || true
    echo "Службы перезапущены:"
    systemctl --no-pager --lines=0 status "$SERVICE_NAME" || true
else
    echo "Служба включена, но не запущена (--no-start). Старт: systemctl start $SERVICE_NAME"
fi

echo "Готово. Логи: journalctl -u $SERVICE_NAME -f  |  $APP_DIR/logs/monitor.log"

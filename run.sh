#!/usr/bin/env bash
# Ручной запуск на Ubuntu (без systemd): ./run.sh [args...]
# Например: ./run.sh --check | ./run.sh --login | ./run.sh --once
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8

if [ -x ".venv/bin/python" ]; then
    exec .venv/bin/python main.py "$@"
else
    echo "Внимание: .venv не найден, использую системный python3." >&2
    echo "Рекомендуется: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
    exec python3 main.py "$@"
fi

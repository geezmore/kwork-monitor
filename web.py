#!/usr/bin/env python3
"""Веб-интерфейс настройки монитора Kwork (только stdlib, без зависимостей).

Запуск:  python3 web.py [--host 0.0.0.0] [--port 8080]
Настройки host/port/логина берутся также из .env: WEB_HOST, WEB_PORT,
WEB_USER, WEB_PASSWORD. Если WEB_PASSWORD задан — весь интерфейс закрыт
HTTP Basic Auth (логин по умолчанию admin). Секреты в HTML не отдаются:
поля токенов/паролей пустые, заполнены — только если ввести новые значения.

Сохранение пишет .env и user_profile.md; кнопка «Перезапустить мониторинг»
ставит флаг data/restart.requested — главный процесс сам перезапускается
(execv) в ближайший момент и перечитывает конфигурацию.
"""
from __future__ import annotations

import argparse
import base64
import html
import hmac
import os
import re
import secrets
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"
LOG_PATH = LOG_DIR / "monitor.log"
AI_USAGE_PATH = DATA_DIR / "ai_usage.json"
RESTART_FLAG_PATH = DATA_DIR / "restart.requested"

CSRF_TOKEN = secrets.token_urlsafe(24)

_MESSAGES = {
    "saved": "Настройки сохранены. Нажмите «Перезапустить мониторинг» ниже, чтобы применить.",
    "restart": "Запрошен перезапуск мониторинга — он сам перезапустится в течение пары секунд и перечитает .env.",
}


# ---------------- .env ----------------

def parse_env_file(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return result
    for line in lines:
        m = re.match(r"^\s*([A-Za-z0-9_]+)\s*=\s*(.*)$", line)
        if not m:
            continue
        value = m.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        result[m.group(1)] = value
    return result


def update_env_file(path: Path, updates: dict[str, str]) -> None:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        m = re.match(r"^([A-Za-z0-9_]+)=", line)
        if m and m.group(1) in updates:
            out.append(f"{m.group(1)}={updates[m.group(1)]}")
            seen.add(m.group(1))
        else:
            out.append(line)
    for key, value in updates.items():
        if key not in seen:
            out.append(f"{key}={value}")
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o640)
    except OSError:
        pass
    os.replace(tmp, path)


def profile_path_from_env(env: dict[str, str]) -> Path:
    raw = (env.get("AI_PROFILE_FILE") or "user_profile.md").strip() or "user_profile.md"
    p = Path(raw)
    return p if p.is_absolute() else BASE_DIR / p


def load_web_settings() -> dict[str, str]:
    load_dotenv(ENV_PATH)
    env = parse_env_file(ENV_PATH)
    return {
        "user": env.get("WEB_USER") or os.getenv("WEB_USER") or "admin",
        "password": env.get("WEB_PASSWORD") or os.getenv("WEB_PASSWORD") or "",
        "host": env.get("WEB_HOST") or os.getenv("WEB_HOST") or "0.0.0.0",
        "port": env.get("WEB_PORT") or os.getenv("WEB_PORT") or "8080",
    }


# ---------------- форма -> обновления ----------------

def build_updates(form: dict[str, list[str]], current: dict[str, str]) -> tuple[dict[str, str], str | None, list[str]]:
    errors: list[str] = []

    def get(name: str) -> str:
        values = form.get(name) or [""]
        return str(values[0] or "").replace("\r", " ").replace("\n", " ").strip()

    def get_multiline(name: str) -> str:
        values = form.get(name) or [""]
        return str(values[0] or "")

    def put_int(env_key: str, field: str, lo: int, hi: int) -> None:
        raw = get(field)
        if raw == "":
            return  # пусто — не меняем
        try:
            value = int(raw)
        except ValueError:
            errors.append(f"Поле «{field}»: нужно целое число, получено «{raw}»")
            return
        if not (lo <= value <= hi):
            errors.append(f"Поле «{field}»: допустимо {lo}–{hi}, получено {value}")
            return
        updates[env_key] = str(value)

    def put_text(env_key: str, field: str, *, keep_if_empty: bool = False) -> None:
        value = get(field)
        if keep_if_empty and value == "":
            return
        updates[env_key] = value

    def put_secret(env_key: str, field: str) -> None:
        value = get(field)
        if value != "":
            updates[env_key] = value

    updates: dict[str, str] = {}

    # Telegram
    put_secret("TELEGRAM_BOT_TOKEN", "telegram_bot_token")
    put_text("TELEGRAM_CHAT_ID", "telegram_chat_id")
    # Kwork
    put_text("KWORK_LOGIN", "kwork_login")
    put_secret("KWORK_PASSWORD", "kwork_password")
    put_text("KWORK_COOKIE", "kwork_cookie")
    # Веб-доступ (новый пароль применяется после перезапуска web-службы)
    put_secret("WEB_PASSWORD", "web_password")
    put_text("WEB_USER", "web_user", keep_if_empty=True)
    put_text("WEB_HOST", "web_host", keep_if_empty=True)
    put_text("WEB_PORT", "web_port", keep_if_empty=True)

    # Мониторинг
    put_int("POLL_INTERVAL_SECONDS", "poll_interval_seconds", 30, 3600)
    put_int("MAX_PAGES", "max_pages", 1, 20)
    put_int("DESCRIPTION_LIMIT", "description_limit", 100, 3500)
    put_text("KEYWORDS_INCLUDE", "keywords_include")
    put_text("KEYWORDS_EXCLUDE", "keywords_exclude")
    put_text("CATEGORIES", "categories")
    updates["SEND_STARTUP_MESSAGE"] = "true" if "send_startup_message" in form else "false"
    updates["ALLOW_ANONYMOUS"] = "true" if "allow_anonymous" in form else "false"

    # ИИ
    updates["AI_ENABLED"] = "true" if "ai_enabled" in form else "false"
    put_secret("AI_API_KEY", "ai_api_key")
    # Оба ключа взаимоисключающие по смыслу: новый AI_API_KEY сбрасывает OPENROUTER_API_KEY
    if updates.get("AI_API_KEY"):
        updates["OPENROUTER_API_KEY"] = ""
    put_text("AI_BASE_URL", "ai_base_url", keep_if_empty=True)
    put_text("AI_MODEL", "ai_model", keep_if_empty=True)
    put_text("AI_FALLBACK_MODEL", "ai_fallback_model")
    put_int("AI_MIN_SCORE", "ai_min_score", 0, 10)
    put_int("AI_DAILY_LIMIT", "ai_daily_limit", 0, 10000)
    put_int("AI_TIMEOUT_SECONDS", "ai_timeout_seconds", 5, 600)
    on_error = get("ai_on_error").lower()
    if on_error in {"pass", "drop"}:
        updates["AI_ON_ERROR"] = on_error
    elif on_error:
        errors.append("Поле «ai_on_error»: допустимы только pass или drop")

    profile: str | None = None
    if "ai_profile" in form:
        profile = get_multiline("ai_profile")

    return updates, profile, errors


# ---------------- страница ----------------

def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _secret_chip(env: dict[str, str], key: str) -> str:
    if env.get(key):
        return ' <span class="chip ok">задан</span>'
    return ' <span class="chip">не задан</span>'


def _log_tail(lines_count: int = 15) -> str:
    try:
        lines = LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-lines_count:])
    except OSError:
        return "(лога пока нет)"


def _ai_usage_text() -> str:
    try:
        return AI_USAGE_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        return "(ещё не было ИИ-запросов)"


def render_page(env: dict[str, str], profile_text: str, message: str = "", errors: list[str] | None = None, extra: str = "") -> bytes:
    errors = errors or []

    def text_field(name: str, label: str, env_key: str, hint: str = "") -> str:
        return (
            f'<label>{label}<input type="text" name="{name}" value="{_esc(env.get(env_key, ""))}"></label>'
            + (f'<small>{hint}</small>' if hint else "")
        )

    def secret_field(name: str, label: str, env_key: str, hint: str = "") -> str:
        chip = _secret_chip(env, env_key)
        placeholder = "сохранён — введите новый, чтобы заменить" if env.get(env_key) else "не задан"
        return (
            f'<label>{label}{chip}<input type="password" name="{name}" placeholder="{placeholder}" autocomplete="new-password"></label>'
            + (f"<small>{hint}</small>" if hint else "")
        )

    def number_field(name: str, label: str, env_key: str, lo: int, hi: int) -> str:
        return (
            f'<label>{label}<input type="number" name="{name}" value="{_esc(env.get(env_key, ""))}" '
            f'min="{lo}" max="{hi}"></label>'
        )

    def checkbox(name: str, label: str, env_key: str, default: bool = False) -> str:
        checked = " checked" if env.get(env_key, "").lower() in {"1", "true", "yes", "on"} or (env_key not in env and default) else ""
        return (
            f'<label class="check"><input type="checkbox" name="{name}" value="1"{checked}> {label}</label>'
        )

    ai_on = env.get("AI_ENABLED", "").lower() in {"1", "true", "yes", "on"}
    on_error_now = (env.get("AI_ON_ERROR") or "pass").lower()
    sel_pass = " selected" if on_error_now != "drop" else ""
    sel_drop = " selected" if on_error_now == "drop" else ""

    banner = ""
    if errors:
        items = "".join(f"<li>{_esc(e)}</li>" for e in errors)
        banner += f'<div class="banner error">Исправьте ошибки:<ul>{items}</ul></div>'
    if message:
        banner += f'<div class="banner ok">{_esc(message)}</div>'
    if extra:
        banner += f'<div class="banner"><h3>Результат проверки ИИ</h3><pre>{_esc(extra)}</pre></div>'

    html_doc = f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Kwork Monitor — настройки</title>
<style>
body{{font-family:system-ui,Segoe UI,Roboto,sans-serif;margin:0;background:#0f1115;color:#e6e9ee}}
.wrap{{max-width:860px;margin:24px auto;padding:0 16px 48px}}
h1{{font-size:22px}} h2{{font-size:17px;margin-top:28px;border-bottom:1px solid #2a2f3a;padding-bottom:6px}}
label{{display:block;margin:12px 0 2px;font-weight:600;font-size:14px}}
input[type=text],input[type=password],input[type=number],textarea,select{{width:100%;box-sizing:border-box;margin-top:6px;padding:9px 10px;border-radius:8px;border:1px solid #333a48;background:#171b22;color:#e6e9ee;font-size:15px}}
textarea{{min-height:120px;font-family:inherit}}
small{{color:#8b93a3;display:block;margin-top:3px}}
.check{{font-weight:500}} .check input{{width:auto;margin-right:8px;transform:scale(1.2)}}
button{{background:#2f6fed;color:#fff;border:0;border-radius:8px;padding:11px 18px;font-size:15px;cursor:pointer;margin:14px 8px 0 0}}
button.secondary{{background:#39424f}} button:disabled{{opacity:.5}}
.banner{{border-radius:10px;padding:12px 14px;margin:14px 0;background:#1c2534;border:1px solid #2a3348}}
.banner.ok{{background:#12351f;border-color:#1f6b3a}} .banner.error{{background:#3a1717;border-color:#8a2f2f}}
pre{{white-space:pre-wrap;word-break:break-word;font-size:13px}}
.chip{{font-size:11px;padding:2px 8px;border-radius:99px;background:#39424f;font-weight:400}}
.chip.ok{{background:#1f6b3a}} .grid{{display:grid;grid-template-columns:1fr 1fr;gap:0 20px}}
@media(max-width:640px){{.grid{{grid-template-columns:1fr}}}}
.log{{background:#0b0e13;border:1px solid #242a35;border-radius:8px;padding:10px;font-size:12px;max-height:280px;overflow:auto}}
</style></head><body><div class="wrap">
<h1>Мониторинг Kwork — настройки</h1>
{banner}
<form method="post" action="/save">
<input type="hidden" name="csrf" value="{CSRF_TOKEN}">

<h2>Telegram</h2>
{secret_field("telegram_bot_token", "Токен бота", "TELEGRAM_BOT_TOKEN", "Токен от @BotFather. Пусто — не менять.")}
{text_field("telegram_chat_id", "Chat ID (user-id)", "TELEGRAM_CHAT_ID", "Куда слать задания. Узнать: написать боту и выполнить main.py --get-chat-id.")}

<h2>Kwork</h2>
{text_field("kwork_login", "Логин Kwork", "KWORK_LOGIN")}
{secret_field("kwork_password", "Пароль Kwork", "KWORK_PASSWORD")}
{text_field("kwork_cookie", "Cookie из браузера (необязательно)", "KWORK_COOKIE", "Запасной вход при капче.")}

<h2>Мониторинг</h2>
<div class="grid">
{number_field("poll_interval_seconds", "Интервал проверки, секунд", "POLL_INTERVAL_SECONDS", 30, 3600)}
{number_field("max_pages", "Страниц биржи за проверку", "MAX_PAGES", 1, 20)}
{number_field("description_limit", "Лимит описания в карточке, символов", "DESCRIPTION_LIMIT", 100, 3500)}
</div>
{text_field("keywords_include", "Ключевые слова: включать", "KEYWORDS_INCLUDE", "Через запятую. Пусто — все задания.")}
{text_field("keywords_exclude", "Ключевые слова: исключать", "KEYWORDS_EXCLUDE")}
{text_field("categories", "Категории (ID или часть названия)", "CATEGORIES", "Через запятую. Пусто — все категории.")}
{checkbox("send_startup_message", "Сообщать о старте мониторинга в Telegram", "SEND_STARTUP_MESSAGE", default=True)}
{checkbox("allow_anonymous", "Продолжать без входа при ошибке авторизации", "ALLOW_ANONYMOUS", default=True)}

<h2>ИИ-скрининг заданий</h2>
{checkbox("ai_enabled", "Включить проверку заданий ИИ перед отправкой", "AI_ENABLED")}
<small>Выключено — задания уходят сразу, как раньше. Включено — ИИ ставит оценку 0–10 по профилю ниже; задания ниже порога в Telegram не отправляются.</small>
{secret_field("ai_api_key", "Ключ ИИ API", "AI_API_KEY", "Ranvik (rk_live_…) или любой OpenAI-compatible. Пусто — не менять.")}
<div class="grid">
{text_field("ai_base_url", "Base URL API", "AI_BASE_URL", "Ranvik: https://api.ranvik.ru/v1 · OpenRouter: https://openrouter.ai/api/v1")}
{text_field("ai_model", "Модель", "AI_MODEL")}
{text_field("ai_fallback_model", "Запасная модель", "AI_FALLBACK_MODEL", "Используется только OpenRouter (models[]). Пусто — без запасной.")}
{number_field("ai_min_score", "Минимальный балл (0–10)", "AI_MIN_SCORE", 0, 10)}
{number_field("ai_daily_limit", "Дневной лимит запросов (0 = без лимита)", "AI_DAILY_LIMIT", 0, 10000)}
{number_field("ai_timeout_seconds", "Таймаут запроса, секунд", "AI_TIMEOUT_SECONDS", 5, 600)}
</div>
<label>При ошибке ИИ API
<select name="ai_on_error">
<option value="pass"{sel_pass}>pass — отправить задание без ИИ-разбора (рекомендуется)</option>
<option value="drop"{sel_drop}>drop — не отправлять задание</option>
</select></label>
<label>Профиль фрилансера для ИИ<textarea name="ai_profile">{_esc(profile_text)}</textarea></label>
<small>Что берёте / не берёте, минимальный бюджет, опыт. По этому тексту ИИ оценивает задания и пишет черновики откликов.</small>

<button type="submit">Сохранить настройки</button>
</form>

<form method="post" action="/test-ai" style="display:inline">
<input type="hidden" name="csrf" value="{CSRF_TOKEN}">
<button type="submit" class="secondary">Проверить ИИ на первом задании</button>
</form>
<form method="post" action="/restart" style="display:inline">
<input type="hidden" name="csrf" value="{CSRF_TOKEN}">
<button type="submit" class="secondary">Перезапустить мониторинг (применить настройки)</button>
</form>

<h2>Статус</h2>
<p>ИИ: <b>{'включён' if ai_on else 'выключен'}</b> · счётчик запросов: {_esc(_ai_usage_text())}</p>
<div class="log"><pre>{_esc(_log_tail())}</pre></div>
<p><small>Настройки применяются после перезапуска мониторинга кнопкой выше (или <code>systemctl restart kwork-monitor</code>). Пароль этого веб-интерфейса меняется полем ниже и применяется после перезапуска веб-службы.</small></p>

<details><summary>Доступ к веб-интерфейсу (необязательно)</summary>
<form method="post" action="/save">
<input type="hidden" name="csrf" value="{CSRF_TOKEN}">
{secret_field("web_password", "Новый пароль веб-интерфейса", "WEB_PASSWORD", "Пусто — не менять. Применится после перезапуска веб-службы.")}
{text_field("web_user", "Логин веб-интерфейса", "WEB_USER")}
{text_field("web_host", "Хост веб-сервера", "WEB_HOST", "Применится после перезапуска веб-службы. 0.0.0.0 — доступен из локальной сети.")}
{text_field("web_port", "Порт веб-сервера", "WEB_PORT")}
<button type="submit" class="secondary">Сохранить доступ</button>
</form></details>
</div></body></html>"""
    return html_doc.encode("utf-8")


# ---------------- HTTP ----------------

class Handler(BaseHTTPRequestHandler):
    server_version = "KworkWeb/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(f"[web] {self.address_string()} {fmt % args}\n")

    def _send(self, code: int, body: bytes, content_type: str = "text/html; charset=utf-8", extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        settings = load_web_settings()
        password = settings["password"]
        if not password:
            return True
        header = self.headers.get("Authorization") or ""
        if not header.startswith("Basic "):
            return False
        try:
            decoded = base64.b64decode(header[6:]).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return False
        user, _, pw = decoded.partition(":")
        user_ok = hmac.compare_digest(user, settings["user"])
        pw_ok = hmac.compare_digest(pw, password)
        return user_ok and pw_ok

    def _require_auth(self) -> bool:
        if self._authorized():
            return True
        self._send(
            401,
            b"Authentication required",
            "text/plain; charset=utf-8",
            {"WWW-Authenticate": 'Basic realm="KworkMonitor"'},
        )
        return False

    def _render(self, code: int = 200, message: str = "", errors: list[str] | None = None, extra: str = "") -> None:
        env = parse_env_file(ENV_PATH)
        profile_path = profile_path_from_env(env)
        try:
            profile_text = profile_path.read_text(encoding="utf-8")
        except OSError:
            profile_text = ""
        self._send(code, render_page(env, profile_text, message=message, errors=errors, extra=extra))

    def _read_form(self) -> dict[str, list[str]] | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        body = self.rfile.read(length) if length > 0 else b""
        form = parse_qs(body.decode("utf-8", "replace"))
        csrf = (form.get("csrf") or [""])[0]
        if not hmac.compare_digest(csrf, CSRF_TOKEN):
            self._send(403, b"Bad CSRF token", "text/plain; charset=utf-8")
            return None
        return form

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/healthz":
            self._send(200, b"ok", "text/plain; charset=utf-8")
            return
        if path not in {"/", "/index.html"}:
            self._send(404, b"Not found", "text/plain; charset=utf-8")
            return
        if not self._require_auth():
            return
        query = parse_qs(urlparse(self.path).query)
        key = (query.get("msg") or [""])[0]
        self._render(message=_MESSAGES.get(key, ""))

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path not in {"/save", "/restart", "/test-ai"}:
            self._send(404, b"Not found", "text/plain; charset=utf-8")
            return
        if not self._require_auth():
            return
        form = self._read_form()
        if form is None:
            return

        if path == "/save":
            env = parse_env_file(ENV_PATH)
            updates, profile, errors = build_updates(form, env)
            if errors:
                self._render(code=400, errors=errors)
                return
            update_env_file(ENV_PATH, updates)
            if profile is not None:
                profile_path = profile_path_from_env(parse_env_file(ENV_PATH))
                profile_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = profile_path.with_suffix(".tmp")
                tmp.write_text(profile.rstrip() + "\n", encoding="utf-8")
                try:
                    os.chmod(tmp, 0o640)
                except OSError:
                    pass
                os.replace(tmp, profile_path)
            self._render(message=_MESSAGES["saved"])
            return

        if path == "/restart":
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            RESTART_FLAG_PATH.write_text(time.strftime("%Y-%m-%dT%H:%M:%S"), encoding="utf-8")
            self._render(message=_MESSAGES["restart"])
            return

        if path == "/test-ai":
            try:
                proc = subprocess.run(
                    [sys.executable, str(BASE_DIR / "main.py"), "--test-ai"],
                    cwd=str(BASE_DIR),
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
                out = (proc.stdout or "") + (proc.stderr or "")
                extra = out.strip()[-6000:] or f"(пустой вывод, код {proc.returncode})"
            except subprocess.TimeoutExpired:
                extra = "Таймаут проверки ИИ (300 секунд)."
            except Exception as exc:  # noqa: BLE001
                extra = f"Ошибка запуска проверки: {exc}"
            self._render(extra=extra)
            return


def main(argv: list[str] | None = None) -> int:
    load_dotenv(ENV_PATH)
    settings = load_web_settings()
    parser = argparse.ArgumentParser(description="Веб-интерфейс настройки монитора Kwork.")
    parser.add_argument("--host", default=settings["host"] or "0.0.0.0")
    parser.add_argument("--port", type=int, default=int(settings["port"] or 8080))
    args = parser.parse_args(argv)

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(
        f"KworkMonitor web: http://{args.host}:{args.port}/ "
        f"(auth: {'password' if settings['password'] else 'DISABLED — set WEB_PASSWORD in .env'})",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

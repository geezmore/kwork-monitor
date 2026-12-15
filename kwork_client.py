from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Callable

import httpx

BASE_URL = "https://kwork.ru"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

_USER_ID_RE = re.compile(r'window\.USER_ID\s*=\s*"(\d*)"')
_CSRF_RE = re.compile(r'window\.csrftoken\s*=\s*(null|"[^"]*")')


class KworkError(Exception):
    """Ошибка работы с kwork.ru."""


class LoginError(KworkError):
    """Не удалось войти в аккаунт Kwork."""


def parse_state(html_text: str) -> dict[str, Any]:
    """Достаёт JSON из window.stateData=... на странице kwork.ru."""
    marker = "window.stateData="
    idx = html_text.find(marker)
    if idx < 0:
        raise KworkError(
            "На странице kwork.ru не найден stateData (изменилась вёрстка, капча или сайт недоступен)."
        )
    idx += len(marker)
    while idx < len(html_text) and html_text[idx] in " \t\r\n":
        idx += 1
    try:
        data, _ = json.JSONDecoder().raw_decode(html_text, idx)
    except json.JSONDecodeError as exc:
        raise KworkError(f"Не удалось разобрать stateData: {exc}") from exc
    if not isinstance(data, dict):
        raise KworkError("Неожиданный формат stateData.")
    return data


def extract_wants(state: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    pagination = state.get("pagination")
    meta: dict[str, Any] = pagination if isinstance(pagination, dict) else {}
    wants = meta.get("data")
    if not isinstance(wants, list):
        wants = state.get("wants")
    if not isinstance(wants, list):
        wants = []
    wants = [w for w in wants if isinstance(w, dict) and w.get("id") is not None]
    return wants, meta


def build_categories(state: dict[str, Any]) -> dict[str, str]:
    """Словарь category_id -> человекочитаемое название."""
    result: dict[str, str] = {}

    def _collect(container: Any) -> None:
        if not isinstance(container, dict):
            return
        for top in container.values():
            if not isinstance(top, dict):
                continue
            top_id = top.get("CATID") or top.get("id")
            top_name = top.get("name")
            if top_id is not None and top_name:
                result[str(top_id)] = str(top_name)
            for sub in top.get("cats") or []:
                if isinstance(sub, dict):
                    sub_id = sub.get("CATID") or sub.get("id")
                    if sub_id is not None and sub.get("name"):
                        result[str(sub_id)] = str(sub.get("name"))

    _collect(state.get("categories"))
    _collect(state.get("categoriesWithFavoritesList"))
    return result


class KworkClient:
    def __init__(self, cookies_path: Path, cookie_header: str = "") -> None:
        self.cookies_path = Path(cookies_path)
        self.categories: dict[str, str] = {}
        self.user_id: str | None = None
        self.csrftoken: str | None = None
        self.client = httpx.Client(
            base_url=BASE_URL,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
            },
            timeout=30.0,
            follow_redirects=True,
        )
        self._load_cookies()
        if cookie_header:
            for part in cookie_header.split(";"):
                if "=" not in part:
                    continue
                name, value = part.split("=", 1)
                name, value = name.strip(), value.strip()
                if name:
                    self.client.cookies.set(name, value, domain="kwork.ru", path="/")

    # ---------- cookies ----------

    def _load_cookies(self) -> None:
        if not self.cookies_path.exists():
            return
        try:
            items = json.loads(self.cookies_path.read_text(encoding="utf-8"))
            for item in items:
                if isinstance(item, dict) and item.get("name"):
                    self.client.cookies.set(
                        str(item["name"]),
                        str(item.get("value", "")),
                        domain=item.get("domain") or "kwork.ru",
                        path=item.get("path") or "/",
                    )
        except Exception as exc:  # noqa: BLE001
            logging.warning("Не удалось загрузить сохранённые cookies Kwork: %s", exc)

    def _save_cookies(self) -> None:
        try:
            self.cookies_path.parent.mkdir(parents=True, exist_ok=True)
            items = [
                {
                    "name": c.name,
                    "value": c.value,
                    "domain": c.domain,
                    "path": c.path,
                    "expires": c.expires,
                }
                for c in self.client.cookies.jar
            ]
            tmp = self.cookies_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)  # сессионные cookies — только владельцу
            except OSError:
                pass
            os.replace(tmp, self.cookies_path)
        except Exception as exc:  # noqa: BLE001
            logging.warning("Не удалось сохранить cookies Kwork: %s", exc)

    # ---------- auth ----------

    @staticmethod
    def _extract_user_id(html_text: str) -> str:
        match = _USER_ID_RE.search(html_text)
        return match.group(1) if match else ""

    @staticmethod
    def _extract_csrf(html_text: str) -> str | None:
        match = _CSRF_RE.search(html_text)
        if not match or match.group(1) == "null":
            return None
        return match.group(1).strip('"')

    def check_auth(self) -> bool:
        """Проверяет, авторизован ли клиент на kwork.ru."""
        try:
            response = self.client.get("/projects", params={"page": 1})
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise KworkError(f"Нет связи с kwork.ru: {exc}") from exc
        uid = self._extract_user_id(response.text)
        self.user_id = uid or None
        self.csrftoken = self._extract_csrf(response.text)
        return bool(uid)

    def _post_login(self, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Origin": BASE_URL,
            "Referer": f"{BASE_URL}/login",
            "X-Requested-With": "XMLHttpRequest",
        }
        try:
            response = self.client.post("/api/user/login", json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise KworkError(f"Нет связи с kwork.ru при входе: {exc}") from exc
        self._save_cookies()
        try:
            data = response.json()
        except ValueError as exc:
            raise LoginError(
                f"Неожиданный ответ входа (HTTP {response.status_code}): {response.text[:200]!r}"
            ) from exc
        if not isinstance(data, dict):
            raise LoginError(f"Неожиданный ответ входа: {data!r}")
        return data

    def login(
        self,
        login: str,
        password: str,
        ask: Callable[[str], str] | None = None,
    ) -> dict[str, Any]:
        """Вход по логину и паролю через /api/user/login.

        Если Kwork просит код подтверждения (2FA), нужен колбэк ask для ввода кода.
        """
        if not login or not password:
            raise LoginError("Не заданы логин или пароль Kwork.")
        try:
            self.client.get("/login")
        except httpx.HTTPError:
            pass

        payload: dict[str, Any] = {
            "l_username": login.strip(),
            "l_password": password,
            "jlog": 1,
            "recaptcha_pass_token": "",
            "track_client_id": False,
            "l_remember_me": "1",
            "smart-token": "",
        }
        data = self._post_login(payload)

        if data.get("error_code") == 262:
            data = self._handle_two_factor(payload, data, ask)

        if not data.get("success"):
            error = data.get("error") or data.get("message") or f"код ошибки {data.get('error_code')}"
            hint = ""
            if data.get("recaptcha_show"):
                hint = (
                    " Требуется капча. Попробуйте позже или укажите KWORK_COOKIE в .env "
                    "(строка Cookie из браузера)."
                )
            raise LoginError(f"Вход не удался: {error}.{hint}")

        self.csrftoken = data.get("csrftoken") or self.csrftoken
        self._save_cookies()
        return data

    def _handle_two_factor(
        self,
        payload: dict[str, Any],
        data: dict[str, Any],
        ask: Callable[[str], str] | None,
    ) -> dict[str, Any]:
        if ask is None:
            raise LoginError(
                "Kwork требует код подтверждения (2FA). Запустите интерактивно: python main.py --login"
            )
        email_mask = str(data.get("email_mask") or "")
        phone_mask = str(data.get("phone_mask") or "")
        method = "email"
        if phone_mask:
            answer = ask(
                f"Куда отправить код? Доступно: почта {email_mask or '—'}, телефон {phone_mask}. "
                "Введите email или phone (по умолчанию email): "
            ).strip().lower()
            if answer.startswith("ph") or answer in {"т", "телефон"}:
                method = "phone"

        payload["auth_code_action"] = f"send_{method}"
        payload["auth_code_value"] = ""
        if data.get("recaptcha_pass_token"):
            payload["recaptcha_pass_token"] = data["recaptcha_pass_token"]
        send_result = self._post_login(payload)
        if send_result.get("success"):
            return send_result
        if send_result.get("error_code") != 262 and send_result.get("error"):
            raise LoginError(f"Не удалось отправить код подтверждения: {send_result.get('error')}")

        for attempt in range(1, 6):
            code = ask(f"Введите код подтверждения (попытка {attempt}/5): ").strip()
            if not code:
                continue
            payload["auth_code_action"] = f"check_{method}"
            payload["auth_code_value"] = code
            result = self._post_login(payload)
            if result.get("success"):
                return result
            if result.get("error_code") == 262 and not result.get("error"):
                continue
            error = result.get("error") or "неверный код"
            print(f"Kwork: {error}")
        raise LoginError("Код подтверждения не принят.")

    # ---------- projects ----------

    def fetch_projects_page(self, page: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        try:
            response = self.client.get("/projects", params={"page": page})
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise KworkError(f"Ошибка запроса /projects?page={page}: {exc}") from exc

        state = parse_state(response.text)
        wants, meta = extract_wants(state)
        self.categories.update(build_categories(state))

        uid = self._extract_user_id(response.text)
        if uid:
            self.user_id = uid
        csrf = self._extract_csrf(response.text)
        if csrf:
            self.csrftoken = csrf

        return wants, meta

    def close(self) -> None:
        self.client.close()


def polite_sleep(seconds: float = 0.4) -> None:
    time.sleep(seconds)

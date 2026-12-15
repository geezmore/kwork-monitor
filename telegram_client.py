from __future__ import annotations

import time
from typing import Any

import httpx


class TelegramError(Exception):
    """Ошибка Telegram Bot API."""


class TelegramClient:
    def __init__(self, token: str, chat_id: str = "", timeout: float = 30.0) -> None:
        if not token:
            raise TelegramError("Не задан TELEGRAM_BOT_TOKEN.")
        self.token = token
        self.base = f"https://api.telegram.org/bot{token}"
        self.chat_id = str(chat_id or "")
        self.http = httpx.Client(timeout=timeout)

    def _call(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        try:
            response = self.http.post(f"{self.base}/{method}", json=payload or {})
        except httpx.HTTPError as exc:
            raise TelegramError(f"Нет связи с Telegram API: {exc}") from exc
        try:
            data = response.json()
        except ValueError as exc:
            raise TelegramError(
                f"Telegram API вернул не JSON (HTTP {response.status_code}): {response.text[:200]!r}"
            ) from exc
        if not isinstance(data, dict) or not data.get("ok"):
            description = ""
            retry_after = 0
            if isinstance(data, dict):
                description = str(data.get("description") or "")
                retry_after = int((data.get("parameters") or {}).get("retry_after") or 0)
            error = TelegramError(
                f"Telegram API {method}: {description or f'HTTP {response.status_code}'}"
            )
            error.retry_after = retry_after  # type: ignore[attr-defined]
            error.status_code = response.status_code  # type: ignore[attr-defined]
            raise error
        return data.get("result")

    def get_me(self) -> dict[str, Any]:
        return self._call("getMe")

    def get_chat(self) -> dict[str, Any]:
        if not self.chat_id:
            raise TelegramError("Не задан TELEGRAM_CHAT_ID.")
        return self._call("getChat", {"chat_id": self.chat_id})

    def send_message(self, text: str, disable_notification: bool = False) -> dict[str, Any]:
        if not self.chat_id:
            raise TelegramError("Не задан TELEGRAM_CHAT_ID.")
        if len(text) > 4096:
            text = text[:4095] + "…"
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "disable_notification": disable_notification,
        }
        for attempt in range(3):
            try:
                return self._call("sendMessage", payload)
            except TelegramError as exc:
                retry_after = int(getattr(exc, "retry_after", 0) or 0)
                if retry_after and attempt < 2:
                    time.sleep(min(retry_after, 60) + 1)
                    continue
                raise
        raise TelegramError("Не удалось отправить сообщение в Telegram.")

    def close(self) -> None:
        self.http.close()


def fetch_recent_chats(token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Возвращает (информация о боте, {chat_id: описание}) из getUpdates."""
    if not token:
        raise TelegramError("Не задан TELEGRAM_BOT_TOKEN.")
    http = httpx.Client(timeout=30.0)
    try:
        me_response = http.get(f"https://api.telegram.org/bot{token}/getMe")
        me_data = me_response.json()
        if not me_data.get("ok"):
            raise TelegramError(f"Telegram getMe: {me_data.get('description') or me_data}")
        updates_response = http.get(f"https://api.telegram.org/bot{token}/getUpdates")
        updates_data = updates_response.json()
        if not updates_data.get("ok"):
            raise TelegramError(f"Telegram getUpdates: {updates_data.get('description') or updates_data}")
    except httpx.HTTPError as exc:
        raise TelegramError(f"Нет связи с Telegram API: {exc}") from exc
    finally:
        http.close()

    chats: dict[str, str] = {}
    for update in updates_data.get("result") or []:
        if not isinstance(update, dict):
            continue
        message = update.get("message") or update.get("edited_message") or update.get("channel_post")
        if not isinstance(message, dict):
            continue
        chat = message.get("chat")
        if not isinstance(chat, dict) or chat.get("id") is None:
            continue
        title = chat.get("username") or chat.get("title") or chat.get("first_name") or ""
        chats[str(chat["id"])] = str(title)
    return me_data.get("result") or {}, chats

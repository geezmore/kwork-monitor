from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import httpx

from formatting import clean_text

DEFAULT_PROFILE = """Фрилансер на Kwork (универсал): разработка и доработка сайтов,
парсеры, боты и автоматизация, интеграции и ИИ-сервисы.
Беру задачи с понятным техническим заданием и адекватным бюджетом.
Не беру серые схемы, накрутки, задачи без бюджета и с размытым результатом."""

SYSTEM_PROMPT = """Ты — ИИ-фильтр фрилансера на бирже Kwork. Твоя задача: оценить новое задание
и решить, стоит ли фрилансеру за него браться.

Оценивай строго по профилю фрилансера (он ниже) и по самому заданию:
- соответствие профилю и реальным навыкам;
- адекватность бюджета объёму задачи (демпинг и заниженная цена — минус);
- ясность ТЗ: есть ли конкретный результат, сроки, входные данные;
- риски: размытые требования, «бесплатный тест», серая/незаконная тематика,
  заказчик без истории и с низким процентом найма (если указаны), нереальные сроки.

Шкала score 0–10:
9–10 — идеальное совпадение: профиль, бюджет и ТЗ;
7–8 — хороший вариант, есть небольшие вопросы;
5–6 — спорно: есть риски или вопросы, но задача по профилю;
3–4 — скорее мимо: слабое совпадение, низкий бюджет или мутное ТЗ;
0–2 — пропуск: не по профилю, демпинг, серые схемы или абсурд.

Отвечай ТОЛЬКО валидным JSON-объектом без markdown и без пояснений вокруг, со схемой:
{
  "score": <целое 0-10>,
  "verdict": "<брать|подумать|пропустить>",
  "summary": "<1-2 предложения: суть задачи и главный вывод>",
  "fit_reasons": ["<почему подходит, до 3 пунктов>"],
  "risks": ["<красные флаги и риски, до 3 пунктов>"],
  "plan": ["<как бы вы делали задачу, до 5 коротких шагов>"],
  "price_guess": "<оценка адекватной цены, строка>",
  "duration_guess": "<оценка срока, строка>",
  "questions": ["<вопросы заказчику, до 3>"],
  "reply_draft": "<черновик отклика от первого лица, 3-6 предложений: по делу, без шаблонов и воды, опираясь только на факты из профиля; не выдумывай опыт, которого нет в профиле>"
}
Все строки — на русском языке и краткие."""


class AIScreenError(Exception):
    """Ошибка ИИ-скрининга (сеть, лимит, невалидный ответ модели)."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class AIDailyLimitError(AIScreenError):
    """Достигнут дневной лимит ИИ-запросов (free-тарифы)."""


@dataclass
class AIScreenResult:
    score: int
    verdict: str = ""
    summary: str = ""
    fit_reasons: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    plan: list[str] = field(default_factory=list)
    price_guess: str = ""
    duration_guess: str = ""
    questions: list[str] = field(default_factory=list)
    reply_draft: str = ""
    model: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_profile(path: Path) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8").strip()
        return text or DEFAULT_PROFILE
    except OSError:
        return DEFAULT_PROFILE


def _coerce_str_list(value: Any, max_items: int = 5) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = clean_text(item)
        if text:
            out.append(text)
        if len(out) >= max_items:
            break
    return out


def _coerce_score(value: Any) -> int:
    try:
        score = int(round(float(value)))
    except (TypeError, ValueError):
        return 0
    return max(0, min(10, score))


_STRING_LITERAL_RE = r'"((?:\\.|[^"\\])*)"'


def _decode_json_string(raw: str) -> str:
    try:
        value = json.loads(f'"{raw}"')
        return value if isinstance(value, str) else ""
    except (ValueError, TypeError):
        return raw.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")


def _salvage_parsed(text: str) -> dict[str, Any] | None:
    """Лучшая попытка вытащить поля из обрезанного/битого JSON (например,
    ответ оборвался на лимите max_tokens посреди reply_draft)."""
    score_match = re.search(r'"score"\s*:\s*(-?\d+)', text)
    if not score_match:
        return None

    def get_str(key: str) -> str:
        m = re.search(rf'"{key}"\s*:\s*"((?:\\.|[^"\\])*)"', text, re.S)
        if m:
            return _decode_json_string(m.group(1))
        if key == "reply_draft":  # обрезанная строка в конце ответа
            m2 = re.search(r'"reply_draft"\s*:\s*"(.*)', text, re.S)
            if m2:
                raw = m2.group(1).rstrip()
                raw = re.sub(r'["}]+$', "", raw).rstrip()
                if raw.endswith("\\"):
                    raw = raw[:-1]
                return _decode_json_string(raw)
        return ""

    def get_list(key: str) -> list[str]:
        m = re.search(rf'"{key}"\s*:\s*\[', text)
        if not m:
            return []
        start = m.end()
        end = text.find("]", start)
        segment = text[start : end if end >= 0 else len(text)]
        items: list[str] = []
        for sm in re.finditer(_STRING_LITERAL_RE, segment, re.S):
            value = _decode_json_string(sm.group(1))
            if value.strip():
                items.append(value)
        return items

    return {
        "score": int(score_match.group(1)),
        "verdict": get_str("verdict"),
        "summary": get_str("summary"),
        "fit_reasons": get_list("fit_reasons"),
        "risks": get_list("risks"),
        "plan": get_list("plan"),
        "price_guess": get_str("price_guess"),
        "duration_guess": get_str("duration_guess"),
        "questions": get_list("questions"),
        "reply_draft": get_str("reply_draft"),
    }


def parse_screen_response(data: Any) -> AIScreenResult:
    """Разбирает ответ OpenAI-compatible API в AIScreenResult."""
    if not isinstance(data, dict):
        raise AIScreenError(f"Неожиданный ответ ИИ API: {type(data).__name__}")
    model = str(data.get("model") or "")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        raise AIScreenError("ИИ API не вернул ни одного варианта ответа (choices пуст).")
    first = choices[0] if isinstance(choices[0], dict) else {}
    message = first.get("message") if isinstance(first.get("message"), dict) else {}
    content = message.get("content")
    if isinstance(content, list):  # некоторые провайдеры: content = [{type:text,...}]
        content = "".join(
            str(p.get("text") or "") for p in content if isinstance(p, dict)
        )
    if not isinstance(content, str) or not content.strip():
        raise AIScreenError("ИИ вернул пустой текст ответа.")

    text = content.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)

    parsed: Any = None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0:
            try:
                parsed, _ = json.JSONDecoder().raw_decode(text, start)
            except json.JSONDecodeError:
                parsed = None
        if parsed is None and 0 <= start < end:
            # Частые огрехи моделей: висячие запятые перед } или ]
            cleaned = re.sub(r",\s*([}\]])", r"\1", text[start : end + 1])
            try:
                parsed = json.loads(cleaned)
            except json.JSONDecodeError:
                parsed = None
    if not isinstance(parsed, dict):
        parsed = _salvage_parsed(text)
    if not isinstance(parsed, dict):
        raise AIScreenError(f"ИИ вернул не JSON: {text[:200]!r}")

    score = _coerce_score(parsed.get("score"))
    verdict = clean_text(parsed.get("verdict")).lower() or (
        "брать" if score >= 7 else "подумать" if score >= 5 else "пропустить"
    )
    return AIScreenResult(
        score=score,
        verdict=verdict[:40],
        summary=clean_text(parsed.get("summary")),
        fit_reasons=_coerce_str_list(parsed.get("fit_reasons"), 3),
        risks=_coerce_str_list(parsed.get("risks"), 3),
        plan=_coerce_str_list(parsed.get("plan"), 5),
        price_guess=clean_text(parsed.get("price_guess")),
        duration_guess=clean_text(parsed.get("duration_guess")),
        questions=_coerce_str_list(parsed.get("questions"), 3),
        reply_draft=clean_text(parsed.get("reply_draft")),
        model=model,
    )


class AIScreener:
    """Проверка заданий через OpenAI-compatible API (OpenRouter, DeepSeek, Groq, Ollama...)."""

    def __init__(
        self,
        cfg: Any,
        profile_text: str,
        usage_path: Path | None = None,
        log_path: Path | None = None,
        post_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        self.cfg = cfg
        self.profile_text = profile_text.strip() or DEFAULT_PROFILE
        self.usage_path = Path(usage_path) if usage_path else None
        self.log_path = Path(log_path) if log_path else None
        self._post_fn = post_fn

    # ---------- дневной лимит ----------
    def _usage_today(self) -> tuple[str, int]:
        today = datetime.now(timezone.utc).date().isoformat()
        if self.usage_path is None or not self.usage_path.exists():
            return today, 0
        try:
            data = json.loads(self.usage_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("date") == today:
                return today, int(data.get("count") or 0)
        except Exception:  # noqa: BLE001
            pass
        return today, 0

    def _increment_usage(self) -> None:
        if self.usage_path is None:
            return
        today, count = self._usage_today()
        try:
            self.usage_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.usage_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({"date": today, "count": count + 1}), encoding="utf-8"
            )
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.usage_path)
        except OSError as exc:
            logging.warning("Не удалось обновить счётчик ИИ-запросов: %s", exc)

    def _check_daily_limit(self) -> None:
        limit = int(getattr(self.cfg, "ai_daily_limit", 0) or 0)
        if limit <= 0:
            return
        _, count = self._usage_today()
        if count >= limit:
            raise AIDailyLimitError(
                f"Дневной лимит ИИ-запросов исчерпан ({count}/{limit})."
            )

    # ---------- HTTP ----------
    def _http_post(self, payload: dict[str, Any]) -> dict[str, Any]:
        base = str(getattr(self.cfg, "ai_base_url", "") or "").rstrip("/")
        if not base:
            raise AIScreenError("Не задан AI_BASE_URL.")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "HTTP-Referer": "https://kwork.ru",
            "X-Title": "KworkMonitor-AIScreen",
        }
        api_key = str(getattr(self.cfg, "ai_api_key", "") or "")
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        timeout = float(getattr(self.cfg, "ai_timeout", 60) or 60)
        try:
            with httpx.Client(timeout=timeout) as client:
                response = client.post(f"{base}/chat/completions", json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise AIScreenError(f"Нет связи с ИИ API: {exc}") from exc
        if response.status_code == 429:
            raise AIScreenError("ИИ API: rate limit (429).", status_code=429)
        if response.status_code >= 400:
            raise AIScreenError(
                f"ИИ API вернул HTTP {response.status_code}: {response.text[:300]}",
                status_code=response.status_code,
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise AIScreenError(
                f"ИИ API вернул не JSON (HTTP {response.status_code})."
            ) from exc
        if isinstance(data, dict) and data.get("error"):
            raise AIScreenError(f"ИИ API error: {data.get('error')}")
        return data

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._post_fn is not None:
            return self._post_fn(payload)
        return self._http_post(payload)

    # ---------- лог ----------
    def _log(self, want_id: int | None, result: AIScreenResult | None, error: str = "") -> None:
        if self.log_path is None:
            return
        entry: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "want_id": want_id,
            "error": error,
        }
        if result is not None:
            entry.update(result.to_dict())
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError as exc:
            logging.warning("Не удалось записать лог ИИ: %s", exc)

    # ---------- основной метод ----------
    def screen(self, want: dict[str, Any], category_name: str = "") -> AIScreenResult:
        api_key = str(getattr(self.cfg, "ai_api_key", "") or "")
        if self._post_fn is None and not api_key:
            raise AIScreenError("Не задан AI_API_KEY / OPENROUTER_API_KEY в .env.")
        self._check_daily_limit()

        description = clean_text(want.get("description"))
        if len(description) > 4000:
            description = description[:4000].rstrip() + "…"
        task_text = "\n".join(
            part
            for part in [
                f"Название: {clean_text(want.get('name'))}",
                f"Категория: {category_name}" if category_name else "",
                f"Бюджет (priceLimit): {want.get('priceLimit') or 'не указан'}",
                f"Макс. бюджет (possiblePriceLimit): {want.get('possiblePriceLimit') or 'не указан'}",
                f"Срок по заданию (дней): {want.get('max_days') or 'не указан'}",
                f"Предложений уже подано: {want.get('kwork_count') if want.get('kwork_count') is not None else 'неизвестно'}",
                "",
                "Описание:",
                description,
            ]
            if part
        )
        user_prompt = f"Профиль фрилансера:\n{self.profile_text}\n\nНовое задание:\n{task_text}"

        model = str(getattr(self.cfg, "ai_model", "") or "")
        fallback = str(getattr(self.cfg, "ai_fallback_model", "") or "")
        payload: dict[str, Any] = {
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.2,
            # На длинных заданиях полный JSON с планом и черновиком отклика —
            # 1500-2500 токенов; лимит 1200 обрывал ответ посреди строки.
            "max_tokens": 2500,
        }
        base_url = str(getattr(self.cfg, "ai_base_url", "") or "")
        if fallback and fallback != model and "openrouter.ai" in base_url:
            # Массив models — синтаксис маршрутизации только OpenRouter; другие
            # OpenAI-compatible API (Ranvik, Groq, ...) такой параметр могут отклонить.
            payload["models"] = [model, fallback]
        elif model:
            payload["model"] = model

        want_id = want.get("id")
        want_id_int = int(want_id) if isinstance(want_id, (int, str)) and str(want_id).isdigit() else None

        # Часть free-моделей не умеет response_format — пробуем с ним, при HTTP 400 повторяем без него.
        data: dict[str, Any]
        try:
            data = self._post({**payload, "response_format": {"type": "json_object"}})
        except AIScreenError as exc:
            if exc.status_code == 400:
                data = self._post(payload)
            else:
                self._log(want_id_int, None, error=str(exc))
                raise
        except Exception as exc:  # noqa: BLE001
            self._log(want_id_int, None, error=str(exc))
            raise AIScreenError(str(exc)) from exc
        self._increment_usage()

        try:
            result = parse_screen_response(data)
        except AIScreenError as exc:
            self._log(want_id_int, None, error=str(exc))
            raise
        if not result.model:
            result.model = model
        self._log(want_id_int, result)
        return result

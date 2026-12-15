from __future__ import annotations

import html
import re
from datetime import datetime
from typing import Any

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t]+")


def esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=False)


def clean_text(value: Any) -> str:
    text = _TAG_RE.sub(" ", str(value or ""))
    text = html.unescape(text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _WS_RE.sub(" ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def format_money(value: Any) -> str | None:
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    if amount <= 0:
        return None
    return f"{int(round(amount)):,}".replace(",", " ") + " ₽"


def format_date(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S").strftime("%d.%m.%Y %H:%M")
    except ValueError:
        return text


def _fit_escaped(text: str, budget: int) -> str:
    """Экранирует текст под HTML и укладывает результат в budget символов."""
    full = html.escape(text, quote=False)
    if len(full) <= budget:
        return full
    if budget <= 1:
        return "…"
    out: list[str] = []
    used = 0
    for ch in text:
        piece = html.escape(ch, quote=False)
        if used + len(piece) > budget - 1:
            break
        out.append(piece)
        used += len(piece)
    return "".join(out).rstrip() + "…"


def matches_filters(
    want: dict[str, Any],
    categories: dict[str, str],
    include: list[str],
    exclude: list[str],
    categories_filter: list[str],
) -> bool:
    title = clean_text(want.get("name"))
    description = clean_text(want.get("description"))
    haystack = f"{title}\n{description}".lower()

    if include and not any(keyword.lower() in haystack for keyword in include):
        return False
    if exclude and any(keyword.lower() in haystack for keyword in exclude):
        return False
    if categories_filter:
        cid = str(want.get("category_id") or "")
        cname = (categories.get(cid) or "").strip().lower()
        matched = False
        for token in categories_filter:
            token_l = token.strip().lower()
            if not token_l:
                continue
            if token_l == cid or (cname and token_l in cname):
                matched = True
                break
        if not matched:
            return False
    return True


def project_url(want: dict[str, Any]) -> str:
    return f"https://kwork.ru/projects/{int(want['id'])}/view"


def _short(value: Any, limit: int) -> str:
    text = clean_text(value)
    if len(text) > limit:
        text = text[:limit].rstrip() + "…"
    return text


def _ai_get(ai: Any, key: str, default: Any = None) -> Any:
    if isinstance(ai, dict):
        return ai.get(key, default)
    return getattr(ai, key, default)


def _ai_list(ai: Any, key: str) -> list[str]:
    value = _ai_get(ai, key, [])
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [t for t in (_short(v, 160) for v in value) if t]


def build_ai_block(ai: Any, reply_limit: int = 700) -> str:
    """Блок ИИ-разбора для карточки Telegram. Пустая строка, если разбора нет."""
    if ai is None:
        return ""
    try:
        score = int(_ai_get(ai, "score", 0))
    except (TypeError, ValueError):
        score = 0
    score = max(0, min(10, score))
    verdict = _short(_ai_get(ai, "verdict", ""), 40)
    lines: list[str] = ["", f"🤖 <b>ИИ-разбор: {score}/10" + (f" — {esc(verdict)}" if verdict else "") + "</b>"]

    summary = _short(_ai_get(ai, "summary", ""), 320)
    if summary:
        lines.append(esc(summary))

    fit = _ai_list(ai, "fit_reasons")[:3]
    if fit:
        lines.append("")
        lines.append("<b>✅ Почему подходит:</b>")
        lines.extend(f"• {esc(x)}" for x in fit)

    risks = _ai_list(ai, "risks")[:3]
    if risks:
        lines.append("<b>⚠️ Риски:</b>")
        lines.extend(f"• {esc(x)}" for x in risks)

    plan = _ai_list(ai, "plan")[:5]
    if plan:
        lines.append("<b>🛠 План решения:</b>")
        lines.extend(f"{i}. {esc(x)}" for i, x in enumerate(plan, 1))

    estimate: list[str] = []
    price_guess = _short(_ai_get(ai, "price_guess", ""), 120)
    duration_guess = _short(_ai_get(ai, "duration_guess", ""), 120)
    if price_guess:
        estimate.append(f"цена: {price_guess}")
    if duration_guess:
        estimate.append(f"срок: {duration_guess}")
    if estimate:
        lines.append(f"<b>💡 Оценка ИИ:</b> {esc('; '.join(estimate))}")

    questions = _ai_list(ai, "questions")[:3]
    if questions:
        lines.append("<b>❓ Уточнить у заказчика:</b> " + esc("; ".join(questions)))

    if reply_limit > 0:
        reply = _short(_ai_get(ai, "reply_draft", ""), reply_limit)
        if reply:
            lines.append("<b>✍️ Черновик отклика:</b>")
            lines.append(esc(reply))

    return "\n".join(lines)


def format_project(
    want: dict[str, Any],
    categories: dict[str, str],
    description_limit: int = 900,
    prefix: str = "",
    ai: Any = None,
) -> str:
    title = clean_text(want.get("name")) or "Без названия"
    if len(title) > 300:
        title = title[:300].rstrip() + "…"

    lines: list[str] = []
    if prefix:
        lines.append(prefix)
    lines.append("<b>Новый проект на Kwork</b>")
    lines.append("")
    lines.append(f"<b>{esc(title)}</b>")

    price = format_money(want.get("priceLimit"))
    possible = format_money(want.get("possiblePriceLimit"))
    if price and possible and possible != price:
        lines.append(f"💰 Бюджет: {price} (макс. {possible})")
    elif price or possible:
        lines.append(f"💰 Бюджет: {price or possible}")

    days = str(want.get("max_days") or "").strip()
    if days:
        lines.append(f"⏱ Срок: до {esc(days)} дн.")

    cid = str(want.get("category_id") or "")
    cname = categories.get(cid)
    if cname:
        lines.append(f"📁 Категория: {esc(cname)}")

    user = want.get("user") if isinstance(want.get("user"), dict) else {}
    username = str(user.get("username") or "").strip()
    if username:
        profile_url = str(want.get("wantUserGetProfileUrl") or f"https://kwork.ru/user/{username}")
        if not profile_url.startswith("https://kwork.ru/"):
            profile_url = f"https://kwork.ru/user/{username}"
        buyer = f'<a href="{html.escape(profile_url, quote=True)}">{esc(username)}</a>'
        stats: list[str] = []
        udata = user.get("data") if isinstance(user.get("data"), dict) else {}
        if udata.get("wants_count"):
            stats.append(f"проектов: {esc(udata['wants_count'])}")
        if udata.get("wants_hired_percent"):
            stats.append(f"нанял: {esc(udata['wants_hired_percent'])}%")
        if stats:
            buyer += " (" + ", ".join(stats) + ")"
        lines.append(f"👤 Заказчик: {buyer}")

    meta: list[str] = []
    views = want.get("views_dirty")
    if views not in (None, ""):
        meta.append(f"👁 {esc(views)}")
    kwork_count = want.get("kwork_count")
    if kwork_count not in (None, ""):
        meta.append(f"📨 предложений: {esc(kwork_count)}")
    files = want.get("files") or []
    if isinstance(files, list) and files:
        meta.append(f"📎 файлов: {len(files)}")
    if meta:
        lines.append(" · ".join(meta))

    time_left = want.get("timeLeft")
    if time_left:
        lines.append(f"⏳ Осталось: {esc(time_left)}")
    created = format_date(want.get("date_create"))
    if created:
        lines.append(f"🗓 Опубликован: {esc(created)} (МСК)")

    url = project_url(want)
    footer = f'\n\n🔗 <a href="{url}">Открыть проект на Kwork</a>'
    description = clean_text(want.get("description"))
    base_text = "\n".join(lines)

    desc_header = "\n\n📝 Описание:\n\n" if description else ""
    desc_short = description
    if len(desc_short) > description_limit:
        desc_short = desc_short[:description_limit].rstrip() + "…"

    # ИИ-блок имеет приоритет над полным описанием: сначала пробуем с длинным
    # черновиком отклика, затем короче, затем без него; описание заполняет остаток.
    ai_block = ""
    remaining = 4050
    for reply_limit in (700, 350, 0):
        ai_block = build_ai_block(ai, reply_limit=reply_limit) if ai is not None else ""
        remaining = 4050 - len(base_text) - len(ai_block) - len(desc_header) - len(footer)
        if remaining >= 0:
            break
    if remaining < 0:  # крайний случай: убираем ИИ-блок целиком и описание
        return base_text + footer

    if not description or remaining < 40:
        return base_text + ai_block + footer
    return base_text + ai_block + desc_header + _fit_escaped(desc_short, remaining) + footer

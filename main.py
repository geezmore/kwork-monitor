from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from ai_screen import AIScreener, AIScreenError, load_profile
from config import BASE_DIR, DATA_DIR, LOG_DIR, Config
from formatting import clean_text, format_project, matches_filters, project_url
from kwork_client import KworkClient, KworkError, LoginError, polite_sleep
from storage import SeenStore
from telegram_client import TelegramClient, TelegramError, fetch_recent_chats

STATE_PATH = DATA_DIR / "state.json"
COOKIES_PATH = DATA_DIR / "cookies.json"
AI_USAGE_PATH = DATA_DIR / "ai_usage.json"
AI_LOG_PATH = DATA_DIR / "ai_log.jsonl"
RESTART_FLAG_PATH = DATA_DIR / "restart.requested"


def _flag_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def restart_requested(flag_path: Path, baseline_mtime: float) -> bool:
    """True, если веб-интерфейс после старта процесса попросил перезапуск."""
    return _flag_mtime(flag_path) > baseline_mtime


def _maybe_restart(flag_path: Path, baseline_mtime: float) -> None:
    """Перезапускает процесс сам в себя (execv, тот же PID) — так монитор
    перечитывает .env после правок из веб-интерфейса, без sudo/systemd."""
    if not restart_requested(flag_path, baseline_mtime):
        return
    try:
        flag_path.unlink()
    except OSError:
        pass
    logging.info("Перезапуск по запросу из веб-интерфейса: перечитываю конфигурацию...")
    for handler in logging.getLogger().handlers:
        try:
            handler.flush()
        except Exception:  # noqa: BLE001
            pass
    os.execv(
        sys.executable,
        [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]],
    )


def install_signal_handlers() -> None:
    """SIGTERM (systemd stop) и SIGINT (Ctrl+C) превращаем в KeyboardInterrupt,
    чтобы цикл мониторинга завершился штатно и успел сохранить состояние."""
    def _handler(signum, frame):  # noqa: ANN001, ANN202
        raise KeyboardInterrupt(f"signal {signum}")

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _handler)
        except (ValueError, OSError):
            pass  # не в главном потоке — пропускаем


def setup_logging() -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [
        RotatingFileHandler(
            LOG_DIR / "monitor.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
    ]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%d.%m.%Y %H:%M:%S",
        handlers=handlers,
        force=True,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def make_kwork(cfg: Config) -> KworkClient:
    return KworkClient(cookies_path=COOKIES_PATH, cookie_header=cfg.kwork_cookie)


def make_screener(cfg: Config) -> AIScreener:
    profile_path = Path(cfg.ai_profile_file)
    if not profile_path.is_absolute():
        profile_path = BASE_DIR / profile_path
    return AIScreener(
        cfg=cfg,
        profile_text=load_profile(profile_path),
        usage_path=AI_USAGE_PATH,
        log_path=AI_LOG_PATH,
    )


def require_telegram(cfg: Config, need_chat: bool = True) -> TelegramClient:
    if not cfg.telegram_bot_token:
        raise SystemExit("Не задан TELEGRAM_BOT_TOKEN в .env (токен бота от @BotFather).")
    if need_chat and not cfg.telegram_chat_id:
        raise SystemExit(
            "Не задан TELEGRAM_CHAT_ID в .env. Напишите боту любое сообщение и выполните: "
            "python main.py --get-chat-id"
        )
    return TelegramClient(cfg.telegram_bot_token, cfg.telegram_chat_id)


def ensure_kwork_auth(cfg: Config, client: KworkClient) -> bool:
    """Проверяет вход в Kwork, при необходимости логинится. True — авторизованы."""
    if client.check_auth():
        logging.info("Kwork: вход выполнен (USER_ID=%s).", client.user_id)
        return True

    if not (cfg.kwork_login and cfg.kwork_password):
        message = "Kwork: не заданы KWORK_LOGIN/KWORK_PASSWORD в .env."
        if cfg.allow_anonymous:
            logging.warning("%s Работаю без входа (публичная биржа).", message)
            return False
        raise LoginError(message)

    logging.info("Kwork: выполняю вход в аккаунт...")
    try:
        client.login(cfg.kwork_login, cfg.kwork_password)
    except LoginError as exc:
        if cfg.allow_anonymous:
            logging.warning(
                "Kwork: %s Продолжаю без входа, т.к. ALLOW_ANONYMOUS=true.", exc
            )
            return False
        raise

    if not client.check_auth():
        message = "Kwork: после входа аккаунт всё ещё не авторизован (возможно, капча или 2FA)."
        if cfg.allow_anonymous:
            logging.warning(message)
            return False
        raise LoginError(message)

    logging.info("Kwork: вход выполнен (USER_ID=%s).", client.user_id)
    return True


def seed_store(cfg: Config, kclient: KworkClient, tg: TelegramClient | None, store: SeenStore) -> None:
    """Первый запуск: запоминает все текущие задания, не рассылая их."""
    logging.info("Первый запуск: запоминаю текущие задания биржи (рассылки по ним не будет)...")
    wants, meta = kclient.fetch_projects_page(1)
    all_ids = {int(w["id"]) for w in wants}
    last_page = int(meta.get("last_page") or 1)
    total_pages = min(last_page, 200)
    for page in range(2, total_pages + 1):
        polite_sleep()
        page_wants, _ = kclient.fetch_projects_page(page)
        if not page_wants:
            break
        all_ids.update(int(w["id"]) for w in page_wants)
    store.mark(all_ids)
    store.save()
    logging.info(
        "Запомнено текущих заданий: %d. Дальше в Telegram будут приходить только новые.",
        len(all_ids),
    )

    if cfg.send_startup_message and tg is not None:
        text = (
            "✅ <b>Мониторинг Kwork запущен</b>\n\n"
            f"Текущих заданий сохранено без рассылки: {len(all_ids)}.\n"
            f"Проверка каждые {cfg.poll_interval} сек. Новые задания будут приходить сюда."
        )
        try:
            tg.send_message(text)
        except TelegramError as exc:
            logging.warning("Не удалось отправить стартовое сообщение в Telegram: %s", exc)


def poll_once(
    cfg: Config,
    kclient: KworkClient,
    tg: TelegramClient,
    store: SeenStore,
    screener: AIScreener | None = None,
) -> int:
    collected: dict[int, dict] = {}
    categories: dict[str, str] = {}

    page = 1
    while page <= cfg.max_pages:
        wants, meta = kclient.fetch_projects_page(page)
        categories.update(kclient.categories)
        if not wants:
            break
        unseen = [w for w in wants if int(w["id"]) not in store]
        if not unseen:
            break
        for want in unseen:
            collected[int(want["id"])] = want
        last_page = int(meta.get("last_page") or page)
        if page >= last_page:
            break
        page += 1

    if not collected:
        logging.info("Новых заданий нет.")
        return 0

    ordered = sorted(
        collected.values(),
        key=lambda w: (str(w.get("date_create") or ""), int(w["id"])),
    )
    sent = 0
    for want in ordered:
        wid = int(want["id"])
        if not matches_filters(
            want, categories, cfg.keywords_include, cfg.keywords_exclude, cfg.categories
        ):
            logging.info("Пропущено фильтром: %s — %s", wid, clean_text(want.get("name"))[:90])
            store.mark([wid])
            store.save()  # не теряем отметку при останове посреди пачки (SIGTERM от systemd)
            continue

        # --- ИИ-скрининг (если включён) ---
        ai_result = None
        if cfg.ai_enabled or screener is not None:
            active_screener = screener if screener is not None else make_screener(cfg)
            category_name = categories.get(str(want.get("category_id") or ""), "")
            try:
                ai_result = active_screener.screen(want, category_name)
            except AIScreenError as exc:
                logging.warning(
                    "ИИ-скрининг недоступен для задания %s (%s). %s",
                    wid,
                    exc,
                    "Пропускаю задание." if cfg.ai_on_error == "drop" else "Отправляю без ИИ-разбора.",
                )
                if cfg.ai_on_error == "drop":
                    store.mark([wid])
                    store.save()
                    continue
                ai_result = None
            except Exception as exc:  # noqa: BLE001 — любой сбой ИИ не должен останавливать мониторинг
                logging.warning("Неожиданная ошибка ИИ-скрининга для задания %s: %s", wid, exc)
                if cfg.ai_on_error == "drop":
                    store.mark([wid])
                    store.save()
                    continue
                ai_result = None

            if ai_result is not None:
                try:
                    ai_score = int(ai_result.get("score") if isinstance(ai_result, dict) else ai_result.score)
                except (TypeError, ValueError, AttributeError):
                    ai_score = 0
                logging.info(
                    "ИИ: задание %s score=%d (порог %d) — %s",
                    wid,
                    ai_score,
                    cfg.ai_min_score,
                    clean_text(ai_result.get("verdict") if isinstance(ai_result, dict) else getattr(ai_result, "verdict", ""))[:40],
                )
                if ai_score < cfg.ai_min_score:
                    logging.info(
                        "Пропущено ИИ-фильтром (score %d < %d): %s — %s",
                        ai_score,
                        cfg.ai_min_score,
                        wid,
                        clean_text(want.get("name"))[:90],
                    )
                    store.mark([wid])
                    store.save()
                    continue

        text = format_project(want, categories, cfg.description_limit, ai=ai_result)
        try:
            tg.send_message(text)
        except TelegramError as exc:
            store.save()
            raise KworkError(
                f"Telegram: {exc} (задание {wid} не отправлено, повторим в следующем цикле)."
            ) from exc

        store.mark([wid])
        store.save()  # сразу фиксируем отправку — чтобы не продублировать после рестарта службы
        sent += 1
        logging.info("Отправлено: %s — %s", wid, clean_text(want.get("name"))[:100])
        time.sleep(0.8)

    store.save()
    logging.info("Отправлено новых заданий: %d.", sent)
    return sent


def run_forever(cfg: Config, kclient: KworkClient, tg: TelegramClient, store: SeenStore) -> None:
    ensure_kwork_auth(cfg, kclient)
    if not store.initialized:
        seed_store(cfg, kclient, tg, store)

    logging.info(
        "Мониторинг запущен. Интервал: %d сек., страниц за проверку: %d, фильтры: include=%s exclude=%s categories=%s",
        cfg.poll_interval,
        cfg.max_pages,
        cfg.keywords_include or "нет",
        cfg.keywords_exclude or "нет",
        cfg.categories or "нет",
    )
    if cfg.ai_enabled:
        logging.info(
            "ИИ-скрининг включён: модель=%s fallback=%s порог=%d дневной_лимит=%s при_ошибке=%s ключ=%s",
            cfg.ai_model,
            cfg.ai_fallback_model or "нет",
            cfg.ai_min_score,
            cfg.ai_daily_limit or "без лимита",
            cfg.ai_on_error,
            "задан" if cfg.ai_api_key else "НЕ задан!",
        )
    restart_baseline = _flag_mtime(RESTART_FLAG_PATH)
    while True:
        _maybe_restart(RESTART_FLAG_PATH, restart_baseline)
        started = time.time()
        try:
            poll_once(cfg, kclient, tg, store)
        except Exception as exc:  # noqa: BLE001
            logging.exception("Ошибка цикла мониторинга: %s", exc)
            try:
                ensure_kwork_auth(cfg, kclient)
            except Exception as auth_exc:  # noqa: BLE001
                logging.warning("Повторная проверка входа Kwork не удалась: %s", auth_exc)
        elapsed = time.time() - started
        wait = max(5.0, cfg.poll_interval - elapsed)
        deadline = time.time() + wait
        while time.time() < deadline:
            _maybe_restart(RESTART_FLAG_PATH, restart_baseline)
            time.sleep(min(1.0, max(0.05, deadline - time.time())))


# ---------------- CLI commands ----------------


def cmd_login(cfg: Config) -> int:
    kclient = make_kwork(cfg)
    if kclient.check_auth():
        print(f"Вход уже выполнен (USER_ID={kclient.user_id}). Cookies: {COOKIES_PATH}")
        return 0
    if not (cfg.kwork_login and cfg.kwork_password):
        print("Заполните KWORK_LOGIN и KWORK_PASSWORD в .env")
        return 1
    try:
        kclient.login(cfg.kwork_login, cfg.kwork_password, ask=lambda prompt: input(prompt))
    except (KworkError, LoginError) as exc:
        print(f"Ошибка входа: {exc}")
        return 1
    if kclient.check_auth():
        print(f"Вход выполнен успешно (USER_ID={kclient.user_id}). Cookies сохранены: {COOKIES_PATH}")
        return 0
    print("Вход не подтверждён: kwork.ru не считает сессию авторизованной.")
    return 1


def cmd_check(cfg: Config) -> int:
    ok = True
    kclient = make_kwork(cfg)

    print("1) Kwork...")
    try:
        logged = ensure_kwork_auth(cfg, kclient)
        wants, meta = kclient.fetch_projects_page(1)
        print(
            f"   Страница биржи распарсена: заданий на странице {len(wants)}, "
            f"всего {meta.get('total', '?')}, страниц {meta.get('last_page', '?')}."
        )
        print(
            f"   Аккаунт: {'вход выполнен, USER_ID=' + str(kclient.user_id) if logged else 'без входа (публичная биржа)'}"
        )
        if wants:
            sample = wants[0]
            print(
                f"   Пример задания: #{sample.get('id')} «{clean_text(sample.get('name'))[:60]}» "
                f"→ {project_url(sample)}"
            )
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"   ОШИБКА Kwork: {exc}")

    print("2) Telegram...")
    if not cfg.telegram_bot_token:
        ok = False
        print("   ОШИБКА: не задан TELEGRAM_BOT_TOKEN.")
    else:
        tg = TelegramClient(cfg.telegram_bot_token, cfg.telegram_chat_id)
        try:
            me = tg.get_me()
            print(f"   Бот: @{me.get('username')} (id={me.get('id')})")
            if cfg.telegram_chat_id:
                chat = tg.get_chat()
                title = chat.get("username") or chat.get("title") or chat.get("first_name") or "—"
                print(f"   Чат {cfg.telegram_chat_id} доступен: {title}")
            else:
                ok = False
                print("   ОШИБКА: не задан TELEGRAM_CHAT_ID. Выполните: python main.py --get-chat-id")
        except TelegramError as exc:
            ok = False
            print(f"   ОШИБКА Telegram: {exc}")
        finally:
            tg.close()

    print("3) Фильтры...")
    print(f"   include={cfg.keywords_include or 'нет'} exclude={cfg.keywords_exclude or 'нет'} categories={cfg.categories or 'нет'}")

    print("4) ИИ-скрининг...")
    if not cfg.ai_enabled:
        print("   Выключен (AI_ENABLED=false) — задания уходят без ИИ-разбора.")
    elif not cfg.ai_api_key:
        ok = False
        print("   ОШИБКА: AI_ENABLED=true, но не задан AI_API_KEY/OPENROUTER_API_KEY.")
    else:
        print(f"   Включён: {cfg.ai_base_url} модель={cfg.ai_model} fallback={cfg.ai_fallback_model or 'нет'}")
        print(f"   Порог={cfg.ai_min_score}, дневной лимит={cfg.ai_daily_limit or 'без лимита'}, при ошибке={cfg.ai_on_error}")
        profile_path = Path(cfg.ai_profile_file)
        if not profile_path.is_absolute():
            profile_path = BASE_DIR / profile_path
        print(f"   Профиль: {profile_path} ({'есть' if profile_path.exists() else 'нет — используется встроенный по умолчанию'})")
        print("   Проверка ключа и модели: python main.py --test-ai")

    print("ИТОГ:", "всё готово" if ok else "есть ошибки — смотрите выше")
    return 0 if ok else 1


def cmd_test_telegram(cfg: Config) -> int:
    tg = require_telegram(cfg)
    try:
        tg.send_message("🧪 Тестовое сообщение от монитора Kwork — Telegram настроен.")
    except TelegramError as exc:
        print(f"Ошибка: {exc}")
        return 1
    finally:
        tg.close()
    print("Тестовое сообщение отправлено.")
    return 0


def cmd_test_message(cfg: Config) -> int:
    tg = require_telegram(cfg)
    kclient = make_kwork(cfg)
    try:
        wants, _ = kclient.fetch_projects_page(1)
        if not wants:
            print("На бирже не найдено заданий для примера.")
            return 1
        text = format_project(
            wants[0],
            kclient.categories,
            cfg.description_limit,
            prefix="🧪 <b>Тестовое сообщение</b> — так будет выглядеть новое задание.",
        )
        tg.send_message(text)
    except (KworkError, TelegramError) as exc:
        print(f"Ошибка: {exc}")
        return 1
    finally:
        tg.close()
        kclient.close()
    print("Пример карточки задания отправлен в Telegram.")
    return 0


def cmd_test_ai(cfg: Config) -> int:
    if not cfg.ai_enabled:
        print("ИИ выключен: укажите AI_ENABLED=true (+ключ) в .env")
        return 1
    if not cfg.ai_api_key:
        print("Не задан AI_API_KEY/OPENROUTER_API_KEY в .env")
        return 1
    kclient = make_kwork(cfg)
    try:
        ensure_kwork_auth(cfg, kclient)
        wants, _ = kclient.fetch_projects_page(1)
        if not wants:
            print("На бирже не найдено заданий для тестовой проверки.")
            return 1
        want = wants[0]
        screener = make_screener(cfg)
        result = screener.screen(want, kclient.categories.get(str(want.get("category_id") or ""), ""))
    except AIScreenError as exc:
        print(f"Ошибка ИИ API: {exc}")
        return 1
    except KworkError as exc:
        print(f"Ошибка Kwork: {exc}")
        return 1
    finally:
        kclient.close()
    print(f"Задание #{want.get('id')}: {clean_text(want.get('name'))[:100]}")
    print(f"Модель: {result.model or cfg.ai_model}")
    print(f"Score: {result.score}/10, вердикт: {result.verdict}")
    print(f"Суть: {result.summary}")
    if result.fit_reasons:
        print("Почему подходит:", "; ".join(result.fit_reasons))
    if result.risks:
        print("Риски:", "; ".join(result.risks))
    if result.plan:
        print("План:", " | ".join(result.plan))
    if result.price_guess or result.duration_guess:
        print(f"Оценка ИИ: цена={result.price_guess or '—'}, срок={result.duration_guess or '—'}")
    if result.reply_draft:
        print("Черновик отклика:\n" + result.reply_draft)
    print("ИИ API работает.")
    return 0


def cmd_get_chat_id(cfg: Config) -> int:
    if not cfg.telegram_bot_token:
        print("Сначала укажите TELEGRAM_BOT_TOKEN в .env")
        return 1
    try:
        me, chats = fetch_recent_chats(cfg.telegram_bot_token)
    except TelegramError as exc:
        print(f"Ошибка: {exc}")
        return 1
    print(f"Бот: @{me.get('username')} (id={me.get('id')})")
    if not chats:
        print(
            "Сообщений боту не найдено. Откройте бота в Telegram, нажмите «Start» или напишите "
            "ему любое сообщение и повторите: python main.py --get-chat-id"
        )
        return 1
    print("Найденные чаты (chat_id — кто это):")
    for chat_id, title in chats.items():
        print(f"  {chat_id} — {title}")
    print("Скопируйте нужный chat_id в TELEGRAM_CHAT_ID в .env")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Мониторинг новых проектов на бирже Kwork и отправка их в Telegram."
    )
    parser.add_argument("--once", action="store_true", help="выполнить один цикл проверки и выйти")
    parser.add_argument("--login", action="store_true", help="войти в Kwork (интерактивно, с поддержкой 2FA)")
    parser.add_argument("--check", action="store_true", help="проверить Kwork, вход и Telegram")
    parser.add_argument(
        "--get-chat-id",
        action="store_true",
        help="показать chat_id по сообщениям, отправленным боту",
    )
    parser.add_argument("--test-telegram", action="store_true", help="отправить тестовое сообщение в Telegram")
    parser.add_argument("--test-message", action="store_true", help="отправить пример карточки задания из Kwork")
    parser.add_argument("--test-ai", action="store_true", help="проверить ИИ API на первом задании с биржи (в Telegram не отправляет)")
    parser.add_argument("--reset", action="store_true", help="сбросить список увиденных заданий")
    args = parser.parse_args(argv)

    install_signal_handlers()
    setup_logging()
    cfg = Config.load()

    if args.get_chat_id:
        return cmd_get_chat_id(cfg)

    if args.reset:
        if STATE_PATH.exists():
            STATE_PATH.unlink()
            print("Список увиденных заданий сброшен. При следующем запуске текущие задания будут запомнены без рассылки.")
        else:
            print("Сбрасывать нечего: сохранённых заданий нет.")
        return 0

    if args.login:
        return cmd_login(cfg)
    if args.check:
        return cmd_check(cfg)
    if args.test_telegram:
        return cmd_test_telegram(cfg)
    if args.test_message:
        return cmd_test_message(cfg)
    if args.test_ai:
        return cmd_test_ai(cfg)

    # Мониторинг (--once или бесконечный цикл)
    tg = require_telegram(cfg)
    kclient = make_kwork(cfg)
    store = SeenStore(STATE_PATH)
    try:
        if args.once:
            ensure_kwork_auth(cfg, kclient)
            if not store.initialized:
                seed_store(cfg, kclient, tg, store)
            sent = poll_once(cfg, kclient, tg, store)
            print(f"Готово. Отправлено новых заданий: {sent}.")
            return 0
        run_forever(cfg, kclient, tg, store)
    except KeyboardInterrupt:
        logging.info("Остановлено пользователем (Ctrl+C).")
        return 0
    except (KworkError, TelegramError) as exc:
        logging.error("%s", exc)
        return 1
    finally:
        kclient.close()
        tg.close()


if __name__ == "__main__":
    raise SystemExit(main())

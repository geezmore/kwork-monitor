# Кворк — мониторинг новых заданий Kwork → Telegram

Фоновый сервис для **Ubuntu Server 24.04**: следит за биржей проектов
[kwork.ru/projects](https://kwork.ru/projects) под вашим аккаунтом и присылает в Telegram
каждое **новое** задание (задания, существующие в момент первого запуска, не рассылаются —
они только запоминаются в `data/state.json`).

- Запуск — `systemd`-служба `kwork-monitor` (автоперезапуск, старт после загрузки сервера).
- Пользователь службы — системный `kwork`, каталог — `/opt/kwork`.
- Вход в Kwork — логин/пароль из `.env`; сессия (cookies) — в `data/cookies.json`.
- Python 3.12 из Ubuntu 24.04 (venv), зависимости: `httpx`, `python-dotenv`.
- Windows-вариант из ранней версии проекта (`start.bat`, `install_task.ps1`) сохранён в репозитории,
  но основной сценарий деплоя — Ubuntu (см. ниже).

## Скриншоты

Веб-интерфейс настроек: токен бота, Chat ID, Kwork, фильтры, тумблер ИИ и все поля ИИ,
редактор профиля фрилансера (на скриншоте — демонстрационные данные):

![Веб-интерфейс настроек Kwork Monitor](docs/screenshots/web-ui.png)

Карточка нового задания в Telegram с ИИ-разбором: оценка 8/10, риски,
план решения, оценка цены/срока и готовый черновик отклика:

![Карточка задания в Telegram с ИИ-разбором](docs/screenshots/telegram-card.png)

## Структура

```
кворк/                          # на сервере: /opt/kwork
├─ main.py                      # CLI и цикл мониторинга
├─ config.py                    # настройки из .env
├─ kwork_client.py              # вход в Kwork, загрузка и парсинг биржи
├─ telegram_client.py           # отправка сообщений через Bot API
├─ formatting.py                # фильтры и текст карточки задания
├─ storage.py                   # список увиденных заданий (data/state.json)
├─ run.sh                       # ручной запуск без systemd (./run.sh --check и т.д.)
├─ deploy/
│  ├─ setup.sh                  # установка на Ubuntu: пакеты, venv, юзер, служба
│  ├─ uninstall.sh              # удаление службы (--purge — и каталога)
│  └─ kwork-monitor.service     # шаблон systemd-юнита (__APP_DIR__/__SERVICE_USER__)
├─ .env.example                 # шаблон настроек
├─ .env                         # ВАШИ настройки на сервере (600, не публикуйте)
├─ data/                        # создаётся само: cookies.json, state.json
└─ logs/                        # создаётся само: monitor.log
```

## Шаг 0. Что нужно заранее

1. **Ubuntu Server 24.04** с SSH-доступом и `sudo`.
2. **Аккаунт на kwork.ru** (логин — e-mail или телефон — и пароль).
3. **Telegram-бот**: откройте [@BotFather](https://t.me/BotFather) → `/newbot` → имя/username.
   BotFather пришлёт токен вида `1234567890:AA...`. Напишите боту любое сообщение
   (или нажмите «Start») — понадобится для определения `chat_id`.

## Шаг 1. Скопировать проект на сервер

С рабочего Windows-ПК (PowerShell/git-bash) или с любой машины с доступом к серверу:

```bash
# вариант A: rsync (исключает локальные .env/data/logs/.venv)
rsync -av --exclude .env --exclude data --exclude logs --exclude .venv \
  ./кворк/ user@SERVER:/tmp/kwork-src/

# вариант B: scp всего каталога
scp -r ./кворк user@SERVER:/tmp/kwork-src

# вариант C: git (если проект в репозитории) — git clone ... /tmp/kwork-src
```

> Не копируйте локальный `.env` с пустыми значениями: на сервере `setup.sh` создаст его
> из `.env.example`, заполнять будете уже там. Каталог на сервере —
> любой временный (например `/tmp/kwork-src`), `setup.sh` сам разложит всё в `/opt/kwork`.

## Шаг 2. Установка на Ubuntu

```bash
ssh user@SERVER
cd /tmp/kwork-src
sudo bash deploy/setup.sh
```

Что делает `setup.sh` (идемпотентно — повторный запуск безопасен, это же и есть обновление):

1. `apt-get update` и установка `python3 python3-venv python3-pip ca-certificates rsync`.
2. Создаёт системного пользователя `kwork` (если нет).
3. Копирует код в `/opt/kwork` (не затирая `.env`, `data/`, `logs/`, `.venv`).
4. Создаёт `.venv` в `/opt/kwork` и ставит зависимости из `requirements.txt`.
5. Создаёт `data/` и `logs/`, при отсутствии `.env` — копирует из `.env.example` (права `640`).
6. Рендерит юнит в `/etc/systemd/system/kwork-monitor.service`, `daemon-reload`, `enable`.

Переопределение путей: `sudo APP_DIR=/srv/kwork SERVICE_USER=kwork bash deploy/setup.sh`.
Флаг `--no-start` — установить, но не запускать службу.

Если `.env` ещё не заполнен, скрипт завершится с подсказкой и **не стартует** службу.

## Шаг 3. Настройки `.env` на сервере

```bash
sudo nano /opt/kwork/.env
sudo chown kwork:kwork /opt/kwork/.env   # если nano создал файл от root — вернуть владельцу
chmod 640 /opt/kwork/.env
```

Минимально заполнить:

```dotenv
KWORK_LOGIN=ваш_логин_или_телефон
KWORK_PASSWORD=ваш_пароль
TELEGRAM_BOT_TOKEN=1234567890:AA...
TELEGRAM_CHAT_ID=123456789
```

Остальные параметры (по умолчанию разумны):

| Параметр | По умолчанию | Что делает |
|---|---|---|
| `POLL_INTERVAL_SECONDS` | `120` | Как часто проверять биржу (минимум 30 сек) |
| `MAX_PAGES` | `3` | Страниц биржи за проверку (12 заданий на странице) |
| `KEYWORDS_INCLUDE` | пусто | Только задания, где в заголовке/описании есть хотя бы одно слово: `парсер, бот, telegram` |
| `KEYWORDS_EXCLUDE` | пусто | Пропускать задания с этими словами: `накрутка, отзывы` |
| `CATEGORIES` | пусто | Только эти категории: ID или часть названия, например `41, парсер, бот, сайт` |
| `DESCRIPTION_LIMIT` | `900` | Сколько символов описания показывать в сообщении |
| `SEND_STARTUP_MESSAGE` | `true` | Сообщение «Мониторинг запущен» при первом старте |
| `ALLOW_ANONYMOUS` | `true` | Если вход не удался — продолжить по публичной бирже |
| `KWORK_COOKIE` | пусто | Запасной вход: строка Cookie из браузера (см. «Если что-то не так») |

Узнать `TELEGRAM_CHAT_ID`, не зная его:

```bash
cd /opt/kwork
sudo -u kwork .venv/bin/python main.py --get-chat-id
# (бот уже должен получить от вас сообщение/Start)
```

## Шаг 4. Проверка и первый вход в Kwork

Все ручные команды выполняйте **от имени пользователя `kwork`** (`sudo -u kwork ...`),
иначе `data/cookies.json` и `data/state.json` окажутся owned by root и служба их не прочитает:

```bash
cd /opt/kwork

# диагностика: Kwork, вход в аккаунт, бот, chat_id, фильтры
sudo -u kwork .venv/bin/python main.py --check

# вход в Kwork; если придёт код 2FA на почту/телефон — ввести прямо в SSH-сессии
sudo -u kwork .venv/bin/python main.py --login

# тестовые сообщения в Telegram
sudo -u kwork .venv/bin/python main.py --test-telegram
sudo -u kwork .venv/bin/python main.py --test-message
```

Вместо длинных команд есть обёртка: `./run.sh --check` (но она запускает процесс
от текущего пользователя — для `--login`/`--once` всё равно используйте `sudo -u kwork`).

## Шаг 5. Запуск службы

```bash
# первый цикл вручную: запомнит текущие задания без рассылки + пришлёт «Мониторинг запущен»
sudo -u kwork /opt/kwork/.venv/bin/python /opt/kwork/main.py --once

# теперь в фоне через systemd
sudo systemctl restart kwork-monitor
sudo systemctl status kwork-monitor
sudo journalctl -u kwork-monitor -f     # живой лог службы
tail -f /opt/kwork/logs/monitor.log     # он же в файле
```

Дальше служба работает круглосуточно: `Restart=always` (перезапуск при падении),
старт при загрузке сервера, штатная остановка по `SIGTERM` с сохранением состояния.

### Управление

```bash
sudo systemctl start kwork-monitor
sudo systemctl stop kwork-monitor
sudo systemctl restart kwork-monitor
sudo systemctl enable kwork-monitor     # автозапуск уже включён setup.sh
sudo systemctl disable --now kwork-monitor
sudo journalctl -u kwork-monitor -n 100 --no-pager
```

### Обновление кода

```bash
# на сервере, из свежего каталога с кодом:
cd /tmp/kwork-src-new        # или git pull в том же каталоге, что и раньше
sudo bash deploy/setup.sh    # обновит код/зависимости, .env и data/ не тронет, перезапустит службу
```

### ИИ-скрининг заданий (OpenRouter free и др.)

Перед отправкой в Telegram каждое новое задание (прошедшее ключевые фильтры выше) может
проверять ИИ: он оценивает задание по вашему профилю из `user_profile.md`, ставит
`score 0–10`, выделяет риски, предлагает план решения, оценку цены/срока и черновик отклика.
Задания с оценкой ниже `AI_MIN_SCORE` в Telegram **не отправляются** (пишутся в `data/ai_log.jsonl`).
При ошибке API мониторинг не встаёт: по умолчанию (`AI_ON_ERROR=pass`) задание уходит как раньше, без ИИ-блока.

> Локальная модель на сервере не нужна и не влезет (на боевом сервере ~895 МБ RAM):
> используется внешнее OpenAI-compatible API. Нагрузка — единицы заданий в час,
> бесплатных квот хватает. Если позже добавите VM память до 8 ГБ, тот же код будет
> работать с локальной Ollama — меняется только `AI_BASE_URL`/`AI_MODEL` в `.env`.

Настройка (пример для бесплатных моделей OpenRouter):

1. Создать бесплатный ключ: [openrouter.ai](https://openrouter.ai) → Sign up → Keys → Create key.
2. Отредактировать профиль под себя: `nano /opt/kwork/user_profile.md`
   (что берёте/не берёте, минимальный бюджет, опыт для черновиков откликов).
3. В `/opt/kwork/.env` выставить:

```dotenv
AI_ENABLED=true
OPENROUTER_API_KEY=sk-or-...
AI_BASE_URL=https://openrouter.ai/api/v1
AI_MODEL=z-ai/glm-5.3:free
AI_FALLBACK_MODEL=google/gemma-4-31b-it:free
AI_MIN_SCORE=6
AI_DAILY_LIMIT=40
AI_ON_ERROR=pass
```

4. Проверить ключ на первом задании с биржи (в Telegram ничего не отправляет):

```bash
sudo -u kwork /opt/kwork/.venv/bin/python /opt/kwork/main.py --test-ai
```

5. Перезапустить службу: `sudo systemctl restart kwork-monitor`

Параметры: `AI_DAILY_LIMIT=0` — без лимита (у OpenRouter `:free` без пополнения лимит
порядка 50 запросов/день, при исчерпании мониторинг продолжит работу без ИИ до следующего дня);
`AI_ON_ERROR=drop` — не отправлять задания при недоступности ИИ («drop» не рекомендуется);
счётчик запросов — `data/ai_usage.json`, журнал решений ИИ — `data/ai_log.jsonl`.

### Удаление

```bash
sudo bash deploy/uninstall.sh            # только служба; /opt/kwork с .env/data/логами остаётся
sudo bash deploy/uninstall.sh --purge    # служба + каталог /opt/kwork целиком
```

### Веб-интерфейс настроек (`kwork-web`, порт 8080)

Отдельная служба `kwork-web` (`web.py`, только stdlib) даёт страницу настроек в браузере:
токен бота и Chat ID, логин/пароль Kwork, фильтры мониторинга, тумблер ИИ и все поля ИИ
(ключ, Base URL, модель/запасная, порог балла, дневной лимит, таймаут, поведение при ошибке)
плюс редактор профиля `user_profile.md`, кнопка проверки ИИ (`--test-ai`) и хвост лога.

```bash
sudo systemctl status kwork-web
sudo journalctl -u kwork-web -f
```

- Адрес: `http://<IP-сервера>:8080/` (порт/хост — `WEB_PORT`/`WEB_HOST` в `.env`).
- Доступ закрыт HTTP Basic Auth: логин `WEB_USER` (по умолчанию `admin`), пароль — `WEB_PASSWORD` в `.env`.
  Без пароля интерфейс открыт всем, кто видит сервер, — не оставляйте `WEB_PASSWORD` пустым
  и не публикуйте порт 8080 в интернет без VPN/HTTPS.
- Секреты (токен бота, пароли, ключ ИИ) на страницу не отдаются: поля пустые с пометкой
  «сохранён»; чтобы заменить — введите новое значение, пустое поле сохраняет старое.
- Кнопка **«Перезапустить мониторинг»** пишет флаг `data/restart.requested`; главный процесс
  сам перезапускается (execv, тот же PID) и перечитывает `.env` — sudo для этого не нужно.
- Смена `WEB_PASSWORD`/`WEB_HOST`/`WEB_PORT` применяется после перезапуска веб-службы:
  `sudo systemctl restart kwork-web`.

## Команды приложения

| Команда | Назначение |
|---|---|
| `.venv/bin/python main.py` | Бесконечный мониторинг (так запускается служба) |
| `.venv/bin/python main.py --once` | Один цикл проверки и выход |
| `.venv/bin/python main.py --login` | Вход в Kwork (интерактивно, поддерживает 2FA-код) |
| `.venv/bin/python main.py --check` | Диагностика: Kwork, вход, Telegram, chat_id |
| `.venv/bin/python main.py --get-chat-id` | Показать `chat_id` по сообщениям боту |
| `.venv/bin/python main.py --test-telegram` | Тестовое сообщение в Telegram |
| `.venv/bin/python main.py --test-message` | Пример карточки задания в Telegram |
| `.venv/bin/python main.py --reset` | Забыть увиденные задания (следующий запуск запомнит текущие без рассылки) |

## Как это работает

1. `GET https://kwork.ru/projects?page=N` — обычная HTML-страница биржи; задания лежат
   в `window.stateData` (JSON): id, название, описание, бюджет, срок, категория, заказчик.
2. Первый запуск просматривает все страницы биржи и запоминает текущие id в `data/state.json`.
3. Дальше каждые `POLL_INTERVAL_SECONDS` секунд — первые `MAX_PAGES` страниц, пока встречаются
   незнакомые id. Каждое новое задание, прошедшее фильтры, уходит отдельным сообщением
   в Telegram со ссылкой `https://kwork.ru/projects/<id>/view`; отметка о нём сразу пишется
   на диск (дублей после рестарта службы не будет).
4. Вход в Kwork — `POST /api/user/login` (логин/пароль из `.env`, поле «запомнить меня»);
   cookies сессии лежат в `data/cookies.json`. Если Kwork просит код подтверждения (2FA) —
   его вводят интерактивно при `--login`, после чего cookies сохраняются и службе
   interactive-ввод больше не нужен.
5. Остановка службы (`systemctl stop`) шлёт `SIGTERM` — процесс завершает цикл штатно.

Скрипт только **читает** биржу: отклики не отправляет и аккаунт не меняет.
Интервал по умолчанию 120 секунд — не ставьте меньше 30.

## Если что-то не так

```bash
sudo systemctl status kwork-monitor
sudo journalctl -u kwork-monitor -n 100 --no-pager
tail -n 100 /opt/kwork/logs/monitor.log
sudo -u kwork /opt/kwork/.venv/bin/python /opt/kwork/main.py --check
```

- **Служба падает/рестарт-цикл** — почти всегда пустой/неверный `.env`
  (`TELEGRAM_BOT_TOKEN`/`TELEGRAM_CHAT_ID`) или нет входа в Kwork при `ALLOW_ANONYMOUS=false`.
  Журнал подскажет строку ошибки; `--check` покажет, что именно не так.
- **«Вход не удался… Требуется капча»** — Kwork при входе с нового IP сервера может показать
  капчу. Варианты: подождать и повторить `--login`; либо войти с этого же сервера тем же
  `sudo -u kwork ... --login` после ручного решения; либо указать `KWORK_COOKIE`:
  в браузере войти на kwork.ru → `F12` → Network → запрос `projects` → заголовок `Cookie`
  целиком в `.env` → `KWORK_COOKIE=...` одной строкой. (Сессия от браузера при этом живёт,
  пока не истечёт.)
- **Просит код подтверждения (2FA)** — код вводит человек в SSH при `--login`;
  в systemd так делать нельзя, сначала выполните `--login` вручную от пользователя `kwork`.
- **Permission denied на `data/cookies.json` / `logs/`** — файлы созданы не тем пользователем:
  `sudo chown -R kwork:kwork /opt/kwork` и далее все ручные запуски — через `sudo -u kwork`.
- **В Telegram ничего не приходит** — `--check`, затем `--test-telegram`. Убедитесь, что боту
  писали сообщение/`Start`, а `TELEGRAM_CHAT_ID` — именно ваш чат (у группы начинается с `-`).
- **«На странице kwork.ru не найден stateData»** — Kwork изменил вёрстку или отдаёт капчу
  серверному IP. Смотреть лог; парсер — `kwork_client.py` (`parse_state`, `fetch_projects_page`).
  Временный обход: `KWORK_COOKIE` из браузера.
- **Сбросить историю увиденных заданий**: `sudo -u kwork ... main.py --reset`,
  затем `--once` — текущие задания запомнятся без рассылки.
- **`.env`, `data/cookies.json`, `data/state.json`** — секреты/состояние, права уже выставлены
  (`640` для `.env`), в git не попадают (`.gitignore`). Никому не пересылайте.

## Юнит systemd (что внутри)

`deploy/kwork-monitor.service` — шаблон; `setup.sh` подставляет `APP_DIR` и `SERVICE_USER`
и кладёт результат в `/etc/systemd/system/kwork-monitor.service`:

- `User=kwork`, `WorkingDirectory=/opt/kwork`, `ExecStart=/opt/kwork/.venv/bin/python /opt/kwork/main.py`
- `Restart=always`, `RestartSec=10`, `TimeoutStopSec=30`
- hardening: `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict` с записью
  только в `/opt/kwork/data` и `/opt/kwork/logs`, `ProtectHome=true`

## Windows (legacy)

Исторический вариант для локального запуска на Windows остался в корне:
`start.bat` (консоль), `install_task.ps1` / `uninstall_task.ps1` (автозапуск через
Планировщик задач). Код приложения (`*.py`) платформонезависим — на Windows он работает
точно так же, отличаются только способ установки и служба. Для продакшена используйте Ubuntu.

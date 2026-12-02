# tg_bot_db_service

Платёжный бэкенд (WayForPay → PostgreSQL) и Telegram-бот, выдающий доступ к видеоурокам.

## Как это работает

1. Пользователь оплачивает на сайте через WayForPay.
2. WayForPay шлёт вебхук на `POST /webhook/wayforpay` → создаётся одноразовый токен, в Meta (Purchase) и TikTok (CompletePayment) уходят события покупки.
3. WayForPay перенаправляет пользователя на `/success-page` → редирект в `t.me/<бот>?start=<токен>`.
   Если вебхук ещё не пришёл, показывается страница ожидания, которая сама дождётся токена.
4. Бот активирует токен и отправляет материалы.
5. При возврате/отмене платежа (`Refunded` / `Voided`) доступ отзывается.

## Запуск

```bash
pip install -r requirements.txt
python server.py   # HTTP-сервер (вебхук, success-page)
python bot.py      # Telegram-бот
```

## Переменные окружения (.env)

- `DATABASE_URL` - Строка подключения PostgreSQL |
- `SECRET_KEY` - Секретный ключ мерчанта WayForPay |
- `BOT_USERNAME` - Username бота без `@` |
- `BOT_TOKEN` - Токен Telegram-бота |
- `LESSON_ONE` … `LESSON_FOUR` - `file_id` видеоуроков (получить: `/getid` у бота) |
- `RECEIPT` - `file_id` рецептурной карты (старое имя `RECIEPT` тоже поддерживается) |
- `BONUS` - `file_id` бонусного рецепта |
- `FB_PIXEL_ID`, `FB_ACCESS_TOKEN` - Meta Conversions API |
- `TIKTOK_PIXEL_ID`, `TIKTOK_ACCESS_TOKEN` - TikTok Events API (событие CompletePayment) |
- `PORT` - Порт сервера, по умолчанию `8000` |
- `DB_POOL_MAX` - Размер пула соединений к БД, по умолчанию `10` |
- `VIDEO_COOLDOWN_SECONDS` - Как часто пользователь может повторно запросить видео, по умолчанию `600` |
- `SUCCESS_PAGE_REQUIRE_SIGNATURE` - `1` (по умолчанию) требовать подпись WayForPay на `/success-page` |
- `DECLINE_URL` - Куда отправлять при неуспешной оплате |
- `SITE_URL` - `event_source_url` для Meta, по умолчанию `https://mini-kurs.xyz` |

## Команды администратора

Админ - пользователь с `admin = TRUE` в таблице `users`.

- `/getid` - прислать видео/файл и получить его `file_id`.
- `/sendall` - рассылка всем активированным пользователям; макрос `{name}` подставляет имя. `/cancel` - отмена.

## Страницы для покупателя

Вёрстка страниц `/success-page` лежит в `templates/` (`base.html`, `style.css`, `waiting.html`, `waiting.js`),
подстановка данных - в `pages.py`. После правки шаблонов перезапустите сервер.

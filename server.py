import hashlib
import hmac
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from urllib.parse import urlencode

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, Request, HTTPException, BackgroundTasks
from fastapi.responses import RedirectResponse, JSONResponse

import pages
from pages import message_page

from facebook_capi import send_fb_purchase_event
from tiktok_capi import send_tiktok_purchase_event

import db
from db import (
    init_db,
    create_token,
    revoke_order,
    get_token_by_order
)


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("server")


SECRET_KEY = os.getenv("SECRET_KEY")
BOT_USERNAME = os.getenv("BOT_USERNAME")
DECLINE_URL = os.getenv("DECLINE_URL", "https://mini-kurs.xyz/decline.html")

# Требовать подпись WayForPay на странице успеха
# Отключаем (0) только если ваш returnUrl действительно приходит без подписи
SUCCESS_PAGE_REQUIRE_SIGNATURE = os.getenv("SUCCESS_PAGE_REQUIRE_SIGNATURE", "1") != "0"

if not SECRET_KEY:
    raise ValueError("SECRET_KEY не настроен!")

if not BOT_USERNAME:
    raise ValueError("BOT_USERNAME не настроен!")


# Статусы WayForPay
APPROVED_STATUS = "approved"
REVOKE_STATUSES = {"refunded", "voided"}
FAILED_STATUSES = {"declined", "expired", "refunded", "voided"}


# ==================================================
# STARTUP
# ==================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    logger.info("PostgreSQL успешно инициализирован. Telegram bot: @%s", BOT_USERNAME)
    yield


app = FastAPI(lifespan=lifespan)


# ==================================================
# WAYFORPAY ПРОВЕРКА ВХОДЯЩЕЙ ПОДПИСИ
# ==================================================

def verify_wayforpay_signature(data: dict) -> bool:
    merchant_signature = data.get("merchantSignature")

    if not merchant_signature:
        return False

    def clean_val(key: str) -> str:
        val = data.get(key)
        return "" if val is None else str(val)

    sign_string = ";".join([
        clean_val("merchantAccount"),
        clean_val("orderReference"),
        clean_val("amount"),
        clean_val("currency"),
        clean_val("authCode"),
        clean_val("cardPan"),
        clean_val("transactionStatus"),
        clean_val("reasonCode")
    ])

    expected_signature = hmac.new(
        SECRET_KEY.encode("utf-8"),
        sign_string.encode("utf-8"),
        hashlib.md5
    ).hexdigest()

    return hmac.compare_digest(
        expected_signature.lower(),
        str(merchant_signature).lower()
    )


# ==================================================
# WAYFORPAY ОТВЕТ НА ВЕБХУК
# ==================================================

def wayforpay_accept_response(order_reference: str) -> dict:
    status = "accept"
    timestamp = int(time.time())
    signature = hmac.new(
        SECRET_KEY.encode("utf-8"),
        f"{order_reference};{status};{timestamp}".encode("utf-8"),
        hashlib.md5
    ).hexdigest()

    return {
        "orderReference": order_reference,
        "status": status,
        "time": timestamp,
        "signature": signature
    }


# ==================================================
# WAYFORPAY WEBHOOK
# ==================================================

@app.post("/webhook/wayforpay")
async def wayforpay_webhook(request: Request, background_tasks: BackgroundTasks):
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")

    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")

    order_id = data.get("orderReference")
    transaction_status = str(data.get("transactionStatus", "")).lower()

    # Логируем только номер заказа и статус
    logger.info("WayForPay webhook: order=%s status=%s", order_id, transaction_status)

    # 1. ПРОВЕРЯЕМ ПОДПИСЬ
    if not verify_wayforpay_signature(data):
        logger.warning("Invalid WayForPay signature: order=%s", order_id)
        raise HTTPException(status_code=400, detail="Invalid signature")

    # 2. ORDER ID
    if not order_id:
        raise HTTPException(status_code=400, detail="orderReference missing")

    # 3. ОБРАБОТКА ПО СТАТУСУ
    if transaction_status == APPROVED_STATUS:
        created = await db.run(create_token, uuid.uuid4().hex, order_id)

        if not created:
            logger.info("Token already exists for order: %s", order_id)
        else:
            logger.info("Created token for order: %s", order_id)

            # CAPI отправляем в фоне, чтобы не задерживать ответ WayForPay
            # Отправка только если токен создан именно этим запросом
            try:
                amount = float(data.get("amount") or 290)
            except (TypeError, ValueError):
                amount = 290.0

            # IP и браузер берём только из данных WayForPay: сам вебхук шлёт сервер WayForPay
            event_data = dict(
                order_id=order_id,
                amount=amount,
                currency=data.get("currency") or "UAH",
                email=data.get("email"),
                phone=data.get("phone"),
                client_ip=data.get("clientIp"),
                client_user_agent=data.get("userAgent"),
                event_id=order_id
            )

            background_tasks.add_task(send_fb_purchase_event, **event_data)
            background_tasks.add_task(send_tiktok_purchase_event, **event_data)

    elif transaction_status in REVOKE_STATUSES:
        revoked = await db.run(revoke_order, order_id)
        if revoked:
            logger.warning("Access revoked for order %s (status=%s)", order_id, transaction_status)

    else:
        logger.info("Payment not approved: order=%s status=%s", order_id, transaction_status)

    # 4. ОТВЕТ WAYFORPAY
    return wayforpay_accept_response(order_id)


# ==================================================
# ПРОВЕРКА СТАТУСА ЗАКАЗА (для страницы ожидания)
# ==================================================

MSG_USED = "Це посилання вже було використане. Відкрийте бота доступ уже активовано."
MSG_UNAVAILABLE = "Доступ за цим замовленням недоступний. Зверніться до підтримки."


def order_status_signature(order_id: str) -> str:
    """Подпись для URL проверки статуса: без неё по одному номеру заказа токен не получить."""
    return hmac.new(
        SECRET_KEY.encode("utf-8"),
        f"order-status:{order_id}".encode("utf-8"),
        hashlib.sha256
    ).hexdigest()


def resolve_order(order_id: str) -> tuple[str, str | None]:
    """Возвращает (state, telegram_link). state: pending | ready | used | unavailable."""
    token_data = get_token_by_order(order_id)

    if not token_data:
        return "pending", None

    status = token_data["status"]
    if status == "active":
        return "ready", f"https://t.me/{BOT_USERNAME}?start={token_data['token']}"
    if status == "used":
        return "used", None
    return "unavailable", None


@app.get("/order-status")
async def order_status(order: str, sig: str):
    if not hmac.compare_digest(order_status_signature(order), sig):
        raise HTTPException(status_code=403, detail="Invalid signature")

    state, link = await db.run(resolve_order, order)

    body = {"status": state}
    if link:
        body["link"] = link
    if state == "used":
        body["message"] = MSG_USED
    elif state == "unavailable":
        body["message"] = MSG_UNAVAILABLE

    return JSONResponse(body, headers={"Cache-Control": "no-store"})


# ==================================================
# HTML-СТРАНИЦЫ (вёрстка в templates/, рендер в pages.py)
# ==================================================

def waiting_page(order_id: str):
    status_url = "/order-status?" + urlencode({"order": order_id, "sig": order_status_signature(order_id)})
    return pages.waiting_page(order_id, status_url)


# ==================================================
# SUCCESS PAGE  выдаёт ссылку на бота (или ждёт вебхук)
# ==================================================

@app.api_route("/success-page", methods=["GET", "POST"])
async def success_page(request: Request):
    # Собираем данные из GET query и POST form-data (WayForPay присылает returnUrl)
    data = dict(request.query_params)
    if request.method == "POST":
        try:
            form = await request.form()
            data.update({k: v for k, v in form.items() if isinstance(v, str)})
        except Exception:
            pass

    order_id = data.get("orderReference")

    if not order_id:
        return message_page("Помилка", "Номер замовлення не передано.", status_code=400)

    if SUCCESS_PAGE_REQUIRE_SIGNATURE and not verify_wayforpay_signature(data):
        logger.warning("Success page: invalid or missing signature, order=%s", order_id)
        return message_page(
            "Помилка",
            "Не вдалося перевірити дані оплати. Якщо ви оплатили: напишіть у підтримку, "
            f"вказавши номер замовлення: {order_id}",
            status_code=403
        )

    transaction_status = str(data.get("transactionStatus", "")).lower()
    if transaction_status in FAILED_STATUSES:
        return RedirectResponse(url=DECLINE_URL, status_code=303)

    state, link = await db.run(resolve_order, order_id)

    if state == "ready":
        return RedirectResponse(url=link, status_code=303)
    if state == "used":
        return message_page("Посилання вже використане", MSG_USED)
    if state == "unavailable":
        return message_page("Доступ недоступний", MSG_UNAVAILABLE)

    # Вебхук ещё не пришёл то показываем страницу, которая сама дождётся токена
    return waiting_page(order_id)


# ==================================================
# DECLINE PAGE (ПЕРЕНАПРАВЛЕНИЕ НА САЙТ повтор оплаты)
# ==================================================

@app.api_route("/decline", methods=["GET", "POST"])
async def decline_redirect():
    return RedirectResponse(url=DECLINE_URL, status_code=303)


# ==================================================
# HEALTH CHECK
# ==================================================

@app.get("/")
async def root():
    return {
        "status": "ok",
        "service": "telegram-payment-backend"
    }


# ==================================================
# RUN
# ==================================================

if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8000"))
    uvicorn.run(app, host="0.0.0.0", port=port)

import hashlib
import logging
import os
import time

import httpx
from dotenv import load_dotenv

from facebook_capi import normalize_phone

load_dotenv()

logger = logging.getLogger(__name__)

TIKTOK_EVENTS_URL = "https://business-api.tiktok.com/open_api/v1.3/pixel/track/"
EVENT_SOURCE_URL = os.getenv("SITE_URL", "https://mini-kurs.xyz")

CONTENT_ID = "mini_course_korpus_deserti"
CONTENT_NAME = "Корпусні десерти | Міні-курс"


def hash_data(data: str) -> str:
    """Хеширует строку в SHA-256 по стандартам TikTok."""
    if not data:
        return ""
    return hashlib.sha256(data.strip().lower().encode("utf-8")).hexdigest()


def format_phone_e164(phone: str) -> str:
    """
    TikTok требует телефон с '+' перед хешированием: +380XXXXXXXXX.
    """
    digits = normalize_phone(phone)
    return f"+{digits}" if digits else ""


async def send_tiktok_purchase_event(
    order_id: str,
    amount: float = 290.0,
    currency: str = "UAH",
    email: str = None,
    phone: str = None,
    client_ip: str = None,
    client_user_agent: str = None,
    event_id: str = None,
    ttclid: str = None,
    ttp: str = None
):
    # Читаем переменные при вызове, а не при импорте гарантия, что подтянутся из .env
    pixel_id = os.getenv("TIKTOK_PIXEL_ID")
    access_token = os.getenv("TIKTOK_ACCESS_TOKEN")

    if not pixel_id or not access_token:
        logger.warning("TikTok CAPI: TIKTOK_PIXEL_ID или TIKTOK_ACCESS_TOKEN не установлены, событие не отправлено")
        return

    # Пользовательские данные (email и телефон хешируются)
    user_data = {}
    if email:
        user_data["email"] = hash_data(email)
    phone_e164 = format_phone_e164(phone) if phone else ""
    if phone_e164:
        user_data["phone"] = hash_data(phone_e164)
    if client_ip:
        user_data["ip"] = client_ip
    if client_user_agent:
        user_data["user_agent"] = client_user_agent

    # Идентификаторы TikTok из кук/URL (если сайт их передаёт)
    if ttclid:
        user_data["ttclid"] = ttclid
    if ttp:
        user_data["ttp"] = ttp

    # external_id привязываем к номеру заказа
    user_data["external_id"] = hash_data(order_id)

    payload = {
        "pixel_code": pixel_id,
        "event": "CompletePayment",  # стандартное событие покупки в TikTok
        "event_id": event_id or f"purchase_{order_id}",
        "timestamp": str(int(time.time())),
        "context": {
            "page": {"url": EVENT_SOURCE_URL},
            "user": user_data
        },
        "properties": {
            "currency": currency,
            "value": amount,
            "contents": [
                {
                    "content_id": CONTENT_ID,
                    "content_name": CONTENT_NAME,
                    "content_type": "product",
                    "price": amount,
                    "quantity": 1
                }
            ]
        }
    }

    headers = {
        "Access-Token": access_token,
        "Content-Type": "application/json"
    }

    logger.info("[TikTok CAPI] Sending CompletePayment event for order %s", order_id)

    try:
        timeout_config = httpx.Timeout(10.0, connect=5.0)
        async with httpx.AsyncClient(timeout=timeout_config) as client:
            response = await client.post(TIKTOK_EVENTS_URL, json=payload, headers=headers)

        # TikTok отвечает HTTP 200 даже на ошибки реальный результат в поле "code" (0 = успех)
        try:
            body = response.json()
        except ValueError:
            body = None

        if response.status_code == 200 and isinstance(body, dict) and body.get("code") == 0:
            logger.info("[TikTok CAPI] OK order=%s response=%s", order_id, response.text)
        else:
            logger.error("[TikTok CAPI] ERROR order=%s status=%s response=%s",
                         order_id, response.status_code, response.text)

    except httpx.RequestError as req_err:
        logger.error("[TikTok CAPI] Network/timeout error order=%s: %s", order_id, req_err)
    except Exception:
        logger.exception("[TikTok CAPI] Unexpected error order=%s", order_id)

import hashlib
import logging
import os
import re
import time

import httpx
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

EVENT_SOURCE_URL = os.getenv("SITE_URL", "https://mini-kurs.xyz")


def hash_data(data: str) -> str:
    """Хеширует строку в SHA-256 по стандартам Meta."""
    if not data:
        return ""
    return hashlib.sha256(data.strip().lower().encode("utf-8")).hexdigest()


def normalize_phone(phone: str) -> str:
    """
    Хеширования номера для Мета
    """
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) == 10 and digits.startswith("0"):
        digits = "38" + digits
    return digits


async def send_fb_purchase_event(
    order_id: str,
    amount: float = 290.0,
    currency: str = "UAH",
    email: str = None,
    phone: str = None,
    client_ip: str = None,
    client_user_agent: str = None,
    event_id: str = None
):
    # Читаем переменные при вызове, а не при импорте гарантия что подтянет с .env
    pixel_id = os.getenv("FB_PIXEL_ID")
    access_token = os.getenv("FB_ACCESS_TOKEN")

    if not pixel_id or not access_token:
        logger.warning("Meta CAPI: FB_PIXEL_ID или FB_ACCESS_TOKEN не установлены, событие не отправлено")
        return

    # access_token защита что бы тело запроса не ушло в логи
    url = f"https://graph.facebook.com/v19.0/{pixel_id}/events"

    user_data = {}
    if email:
        user_data["em"] = [hash_data(email)]
    normalized_phone = normalize_phone(phone) if phone else ""
    if normalized_phone:
        user_data["ph"] = [hash_data(normalized_phone)]
    if client_ip:
        user_data["client_ip_address"] = client_ip
    if client_user_agent:
        user_data["client_user_agent"] = client_user_agent

    payload = {
        "access_token": access_token,
        "data": [
            {
                "event_name": "Purchase",
                "event_time": int(time.time()),
                "event_id": event_id or f"purchase_{order_id}",
                "event_source_url": EVENT_SOURCE_URL,
                "action_source": "website",
                "user_data": user_data,
                "custom_data": {
                    "currency": currency,
                    "value": amount,
                    "order_id": order_id
                }
            }
        ],
    }

    logger.info("[CAPI] Sending Purchase event for order %s", order_id)

    try:
        # Таймауты: 5 сек на подключение, 10 сек на получение ответа
        timeout_config = httpx.Timeout(10.0, connect=5.0)
        async with httpx.AsyncClient(timeout=timeout_config) as client:
            response = await client.post(url, json=payload)

        if response.status_code == 200:
            logger.info("[CAPI] OK order=%s response=%s", order_id, response.text)
        else:
            logger.error("[CAPI] ERROR order=%s status=%s response=%s",
                         order_id, response.status_code, response.text)

    except httpx.RequestError as req_err:
        logger.error("[CAPI] Network/timeout error order=%s: %s", order_id, req_err)
    except Exception:
        logger.exception("[CAPI] Unexpected error order=%s", order_id)

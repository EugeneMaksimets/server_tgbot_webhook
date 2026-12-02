"""
HTML-страницы для покупателя (/success-page).

Сама вёрстка в папке templates/:
    base.html      общий каркас страницы
    style.css      стили
    waiting.html   разметка страницы ожидания оплаты
    waiting.js     скрипт, который ждёт подтверждения и открывает Telegram

Здесь только подстановка данных
"""

import html
from pathlib import Path
from string import Template

from fastapi.responses import HTMLResponse

TEMPLATES_DIR = Path(__file__).parent / "templates"


def _read(name: str) -> str:
    return (TEMPLATES_DIR / name).read_text(encoding="utf-8")


# Файлы читаются один раз при запуске сервера (после правки шаблонов сервер нужно перезапустить)
BASE = Template(_read("base.html"))
WAITING = Template(_read("waiting.html"))
STYLE = _read("style.css")
WAITING_JS = _read("waiting.js")


def render_page(title: str, content: str, script: str = "", status_code: int = 200) -> HTMLResponse:
    """Собирает полную страницу из каркаса base.html."""
    page = BASE.substitute(
        title=html.escape(title),
        style=f"<style>\n{STYLE}\n</style>",
        content=content,
        script=f"<script>\n{script}\n</script>" if script else "",
    )
    return HTMLResponse(page, status_code=status_code, headers={"Cache-Control": "no-store"})


def message_page(title: str, text: str, status_code: int = 200) -> HTMLResponse:
    """Простая страница: заголовок + текст (ошибки, «ссылка уже использована» и т.д.)."""
    content = f"<h1>{html.escape(title)}</h1>\n<p>{html.escape(text)}</p>"
    return render_page(title, content, status_code=status_code)


def waiting_page(order_id: str, status_url: str) -> HTMLResponse:
    """Страница ожидания: крутит индикатор, пока не придёт вебхук, затем открывает бота."""
    timeout_text = (
        "Оплата ще обробляється. Оновіть сторінку за хвилину або напишіть у підтримку, "
        f"вказавши номер замовлення: {order_id}"
    )
    content = WAITING.substitute(
        status_url=html.escape(status_url, quote=True),
        timeout_text=html.escape(timeout_text, quote=True),
    )
    return render_page("Підтвердження оплати", content, script=WAITING_JS)

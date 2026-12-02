import asyncio
import logging
import math
import os
import time

from aiogram import Bot, Dispatcher, F, types
from aiogram.exceptions import TelegramRetryAfter, TelegramForbiddenError
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove
from dotenv import load_dotenv

load_dotenv()

import db
from db import (
    check_and_use_token,
    is_user_activated,
    get_all_activated_users_with_names,
    is_admin
)

BOT_TOKEN = os.getenv("BOT_TOKEN")
LESSON_ONE = os.getenv("LESSON_ONE")
LESSON_TWO = os.getenv("LESSON_TWO")
LESSON_THREE = os.getenv("LESSON_THREE")
LESSON_FOUR = os.getenv("LESSON_FOUR")
RECEIPT = os.getenv("RECEIPT") or os.getenv("RECIEPT") # в первой версии была опечатка (в Railway мог не поменть)
BONUS = os.getenv("BONUS")

# Как часто пользователь может повторно запросить видео (сек). Защита от флуд-лимитов Telegram
VIDEO_COOLDOWN_SECONDS = int(os.getenv("VIDEO_COOLDOWN_SECONDS", "600"))

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN не настроен!")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

u_have_accept = "🎉 Ви вже маєте активний доступ!"
send_u_video = "Надсилаю ваші відео уроки..."
if_dont_send_video = "Якщо ви не отримали відео, натисніть кнопку \"Отримати відео\" або скористайтеся командою /start"
dont_have_access = "Привіт! 👋\n\n " \
    "❌ У вас немає активного доступу. " \
    "\nДля отримання доступу необхідно оплатити доступ https://mini-kurs.xyz/ та перейти по персональному посиланню."
successful_payment = "🎉 Оплата успішно підтверджена!\n\n" \
    "Доступ активовано. Ласкаво просимо!"
used_link = "❌ Посилання недійсне або вже використане."

GET_VIDEO_BTN = "🎁 Отримати відео"
CANCEL_SENDALL_BTN = "❌ Отменить рассылку"


# ==========================================
# ADMIN PANEL
# СОСТОЯНИЯ (FSM)
# ==========================================

# Ожидание отправки файла/видео
class GetIdState(StatesGroup):
    waiting_for_file = State()

# Ожидание текста для рассылки
class SendAllState(StatesGroup):
    waiting_for_message = State()


# ==========================================
# ФИЛЬТР АДМИНИСТРАТОРА
# ==========================================

class AdminFilter(BaseFilter):
    async def __call__(self, message: types.Message) -> bool:
        # Возвращает True, только если is_admin в БД равен True
        if not message.from_user:
            return False
        return await db.run(is_admin, message.from_user.id)


# ==========================================
# ХЭНДЛЕРЫ ДЛЯ ПОЛУЧЕНИЯ FILE_ID (По команде /getid)
# ==========================================

@dp.message(Command("getid"), AdminFilter())
async def cmd_get_id(message: types.Message, state: FSMContext):
    await state.set_state(GetIdState.waiting_for_file)
    await message.answer("Пришлите видео или файл, и я верну его file_id.")


# Ловит документ ТОЛЬКО если бот находится в состоянии waiting_for_file
@dp.message(GetIdState.waiting_for_file, F.document)
async def process_document_file_id(message: types.Message, state: FSMContext):
    await message.reply(
        f"Рабочий file_id документа:\n<code>{message.document.file_id}</code>",
        parse_mode="HTML"
    )
    await state.clear()


# Ловит видео ТОЛЬКО если бот находится в состоянии waiting_for_file
@dp.message(GetIdState.waiting_for_file, F.video)
async def process_video_file_id(message: types.Message, state: FSMContext):
    await message.reply(
        f"Рабочий file_id видео:\n<code>{message.video.file_id}</code>",
        parse_mode="HTML"
    )
    await state.clear()


# Если в состоянии ожидания прислали текст, а не файл выходим из FSM
@dp.message(GetIdState.waiting_for_file)
async def process_invalid_input(message: types.Message, state: FSMContext):
    await message.answer("Это не файл и не видео. Режим получения ID отменен.")
    await state.clear()


# --- РАССЫЛКА /sendall ---

# Клавиатура с кнопкой отмены для админа
cancel_kb = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=CANCEL_SENDALL_BTN)]],
    resize_keyboard=True
)


def personalize(text: str | None, name: str) -> str | None:
    """Подставляет имя вместо макроса {name} (вариант {{name}} тоже поддерживается)."""
    if not text:
        return text
    return text.replace("{{name}}", name).replace("{name}", name)


@dp.message(Command("sendall"), AdminFilter())
async def cmd_sendall(message: types.Message, state: FSMContext):
    await state.set_state(SendAllState.waiting_for_message)
    await message.answer(
        "📝 Введите текст для рассылки всем пользователям. "
        "Для персонализации используйте макрос {name} он заменится на имя пользователя.\n"
        "Также можно отправлять медиафайлы.\n\n"
        "❌ Чтобы отменить рассылку, отправьте /cancel или нажмите кнопку ниже.",
        reply_markup=cancel_kb
    )


# Ловим команду /cancel или кнопку отмены в состоянии ожидания текста рассылки
@dp.message(SendAllState.waiting_for_message, Command("cancel"), AdminFilter())
@dp.message(SendAllState.waiting_for_message, F.text == CANCEL_SENDALL_BTN, AdminFilter())
async def cancel_sendall(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "🚫 Рассылка отменена.",
        reply_markup=ReplyKeyboardRemove()
    )


@dp.message(SendAllState.waiting_for_message, AdminFilter())
async def process_sendall(message: types.Message, state: FSMContext):
    # Защита от случайной рассылки команды (например, /start) всем пользователям
    if message.text and message.text.startswith("/"):
        await message.answer(
            "⚠️ Команды не рассылаются. Отправьте текст/медиа для рассылки или /cancel для отмены."
        )
        return

    # Сразу выходим из состояния, чтобы повторное сообщение админа не запустило вторую рассылку
    await state.clear()

    text_template = message.text or message.caption

    users = await db.run(get_all_activated_users_with_names)

    await message.answer(
        f"🚀 Начинаю рассылку для {len(users)} пользователей.",
        reply_markup=ReplyKeyboardRemove()
    )

    success_count = 0
    fail_count = 0

    for user in users:
        user_id = user["tg_user_id"]
        personalized_text = personalize(text_template, user["name"])

        # Цикл 'while' нужен на случай, если Telegram временно попросит притормозить (ошибка 429)
        while True:
            try:
                if message.text:
                    await bot.send_message(chat_id=user_id, text=personalized_text)
                elif message.photo:
                    await bot.send_photo(chat_id=user_id, photo=message.photo[-1].file_id, caption=personalized_text)
                elif message.video:
                    await bot.send_video(chat_id=user_id, video=message.video.file_id, caption=personalized_text)
                elif message.document:
                    await bot.send_document(chat_id=user_id, document=message.document.file_id, caption=personalized_text)
                else:
                    # Для остальных типов медиа (стикеры, голосовые и т.д.)
                    await message.copy_to(chat_id=user_id)

                success_count += 1

                # Задержка 50мс, чтобы не превысить лимиты Telegram
                await asyncio.sleep(0.05)
                break

            except TelegramRetryAfter as e:
                logging.warning("Флуд-лимит Telegram! Засыпаю на %s сек.", e.retry_after)
                await asyncio.sleep(e.retry_after)
                # Повторяем отправку этому же пользователю

            except TelegramForbiddenError:
                logging.info("Пользователь %s заблокировал бота.", user_id)
                fail_count += 1
                break

            except Exception as e:
                logging.error("Не удалось отправить сообщение пользователю %s: %s", user_id, e)
                fail_count += 1
                break

    await message.answer(
        f"✅ Рассылка завершена!\n\n"
        f"Успешно доставлено: {success_count}\n"
        f"Ошибок (блокировок): {fail_count}"
    )


# ==========================================
# ВЫДАЧА ВИДЕО С ОГРАНИЧЕНИЕМ ЧАСТОТЫ
# ==========================================

# user_id -> время последней выдачи (time.monotonic). Хранится в памяти, сбрасывается при рестарте.
_last_delivery: dict[int, float] = {}


def reserve_delivery(user_id: int) -> int:
    """
    Пытается занять слот на выдачу видео.
    Возвращает 0, если можно отправлять, иначе ждет
    """
    now = time.monotonic()
    last = _last_delivery.get(user_id)
    if last is not None and now - last < VIDEO_COOLDOWN_SECONDS:
        return math.ceil(VIDEO_COOLDOWN_SECONDS - (now - last))
    _last_delivery[user_id] = now
    return 0


async def deliver_videos(message: types.Message, intro_text: str, force: bool = False):
    """
    Отправляет приветствие и материалы курса.
    force=True отправить без проверки кулдауна (сразу после оплаты)
    """
    tg_user_id = message.from_user.id

    wait = reserve_delivery(tg_user_id)
    if wait and not force and not await db.run(is_admin, tg_user_id):
        minutes = max(1, math.ceil(wait / 60))
        await send_text(
            f"⏳ Відео вже надіслано вище в цьому чаті. "
            f"Повторно отримати їх можна через {minutes} хв.",
            message
        )
        return

    await send_text(intro_text, message)
    await send_text(send_u_video, message)
    await send_text(if_dont_send_video, message)
    await give_access(bot, tg_user_id)


# ==========================================
# ОСНОВНОЙ ХЭНДЛЕР /START И КНОПКА
# ==========================================

# Клавиатура с кнопкой "Отримати відео"
get_video_kb = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=GET_VIDEO_BTN)]],
    resize_keyboard=True
)


async def has_access(tg_user_id: int) -> bool:
    return await db.run(is_user_activated, tg_user_id) or await db.run(is_admin, tg_user_id)


@dp.message(Command("start"))
async def cmd_start(
    message: types.Message,
    command: CommandObject
):
    token = command.args
    tg_user_id = message.from_user.id
    user_name = message.from_user.full_name

    # Пользователь уже с доступом
    if await has_access(tg_user_id):
        await deliver_videos(message, u_have_accept)
        return

    # Обычный /start без токена
    if not token:
        await send_text(dont_have_access, message)
        return

    # Проверяем и активируем токен
    is_valid = await db.run(
        check_and_use_token,
        token=token,
        tg_user_id=tg_user_id,
        raw_name=user_name
    )

    if is_valid:
        await deliver_videos(message, successful_payment, force=True)
    else:
        await send_text(used_link, message)


# ==========================================
# ОБРАБОТКА НАЖАТИЯ КНОПКИ "Отримати відео"
# ==========================================

@dp.message(F.text == GET_VIDEO_BTN)
async def process_get_video_btn(message: types.Message):
    if await has_access(message.from_user.id):
        await deliver_videos(message, u_have_accept)
    else:
        await send_text(dont_have_access, message)


# ==========================================
# БЛОКИРОВКА ПИСЬМА ДЛЯ ОБЫЧНЫХ ПОЛЬЗОВАТЕЛЕЙ
# ==========================================

# Ловит ВСЕ остальные сообщения от не-админов
@dp.message(~AdminFilter())
async def block_user_input(message: types.Message):
    if message.from_user and await db.run(is_user_activated, message.from_user.id):
        await send_text(if_dont_send_video, message)
    else:
        await send_text(dont_have_access, message)


# ==========================================
# ФУНКЦИЯ ВЫДАЧИ ДОСТУПА
# ==========================================

async def give_access(bot: Bot, user_id: int):
    """
    Функция для выдачи доступа пользователю.
    """
    documents = [
        (RECEIPT, "Рецептурна карта"),
        (BONUS, "Бонусний рецепт"),
    ]

    for file_id, caption in documents:
        if not file_id:
            logging.error("Файл з підписом '%s' відсутній в .env!", caption)
            continue
        try:
            await bot.send_document(chat_id=user_id, document=file_id, caption=caption)
            await asyncio.sleep(1.0)  # Задержка между отправками, чтобы не словить флуд-лимит
        except Exception as e:
            logging.error("Помилка при відправці файлу користувачу %s: %s", user_id, e)

    lessons = [
        (LESSON_ONE, "Перше заняття, підготовка 🎉🎉🎉"),
        (LESSON_TWO, "Готуємо корпусне серце ❤️❤️❤️"),
        (LESSON_THREE, "Готуємо корпусну фісташку 💚💚💚"),
        (LESSON_FOUR, "Готуємо корпусну малину 💖💖💖"),
    ]

    for lesson_id, caption in lessons:
        if not lesson_id:
            logging.error("Змінна уроку з підписом '%s' відсутня в .env!", caption)
            continue

        try:
            await bot.send_video(chat_id=user_id, video=lesson_id, caption=caption)
            await asyncio.sleep(1.0)  # Задержка между отправками, чтобы не словить флуд-лимит
        except Exception as e:
            logging.error("Помилка при відправці уроку користувачу %s: %s", user_id, e)


async def send_text(text: str, message: types.Message):
    await asyncio.sleep(0.05)
    await message.answer(text, reply_markup=get_video_kb)


async def main():
    logging.basicConfig(level=logging.INFO)
    logging.info("Telegram bot started")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())

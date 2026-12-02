import asyncio
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial

import psycopg2
from psycopg2 import pool as pg_pool
from psycopg2.extras import RealDictCursor
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise ValueError("DATABASE_URL не настроен!")

# Размер пула соединений. Executor для запросов к БД имеет столько же потоков,
# поэтому пул никогда не исчерпается (каждый поток держит максимум одно соединение)
DB_POOL_MAX = int(os.getenv("DB_POOL_MAX", "10"))

_pool = None
_pool_lock = threading.Lock()
_executor = ThreadPoolExecutor(max_workers=DB_POOL_MAX, thread_name_prefix="db")


def _get_pool():
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = pg_pool.ThreadedConnectionPool(1, DB_POOL_MAX, DATABASE_URL)
    return _pool


@contextmanager
def get_connection():
    """
    Берёт соединение из пула и возвращает его обратно.
    Транзакция коммитится при успешном выходе и откатывается при исключении.
    Сломанные соединения (например, после рестарта БД) закрываются, а не возвращаются в пул
    """
    pool = _get_pool()
    conn = pool.getconn()
    broken = False
    try:
        with conn:
            yield conn
    except (psycopg2.OperationalError, psycopg2.InterfaceError):
        broken = True
        raise
    finally:
        pool.putconn(conn, close=broken or bool(conn.closed))


async def run(fn, *args, **kwargs):
    """
    Выполняет синхронную функцию БД в отдельном потоке,
    чтобы не блокировать event loop (бот / FastAPI)
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_executor, partial(fn, *args, **kwargs))


def init_db():
    with get_connection() as conn:
        with conn.cursor() as cursor:
            # Таблица payment_tokens
            # status: active -> used; revoked: оплата возвращена/отменена
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS payment_tokens (
                    token VARCHAR(64) PRIMARY KEY,
                    order_id VARCHAR(128) NOT NULL UNIQUE,
                    status VARCHAR(20) NOT NULL DEFAULT 'active',
                    tg_user_id BIGINT,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    used_at TIMESTAMP
                );
            """)

            # Таблица users
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    tg_user_id BIGINT PRIMARY KEY,
                    admin BOOLEAN NOT NULL DEFAULT FALSE,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    name VARCHAR(255) NOT NULL
                );
            """)


def create_token(token: str, order_id: str) -> bool:
    """Создаёт токен для заказа. Возвращает True, если токен действительно создан (а не уже существовал)"""
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO payment_tokens (token, order_id, status)
                VALUES (%s, %s, 'active')
                ON CONFLICT (order_id) DO NOTHING;
                """,
                (token, order_id)
            )
            return cursor.rowcount == 1


def revoke_order(order_id: str) -> bool:
    """Отзывает доступ по заказу (возврат / отмена платежа). Возвращает True, если заказ найден."""
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                UPDATE payment_tokens
                SET status = 'revoked'
                WHERE order_id = %s AND status <> 'revoked';
                """,
                (order_id,)
            )
            return cursor.rowcount > 0


def get_token_by_order(order_id: str):
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT token, order_id, status, tg_user_id, created_at, used_at
                FROM payment_tokens
                WHERE order_id = %s;
                """,
                (order_id,)
            )
            return cursor.fetchone()


def check_and_use_token(
    token: str,
    tg_user_id: int,
    raw_name: str | None = None
) -> bool:
    """
    Проверяет и использует токен.
    Если токен active:
        Обновляет status='used', tg_user_id, used_at в payment_tokens
        Переносит tg_user_id, created_at из payment_tokens в users
        Устанавливает admin = FALSE
        Устанавливает name из Telegram, если пустое == 'Друг'
    """
    clean_name = raw_name.strip() if raw_name and raw_name.strip() else None

    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                UPDATE payment_tokens
                SET
                    status = 'used',
                    tg_user_id = %s,
                    used_at = CURRENT_TIMESTAMP
                WHERE token = %s AND status = 'active'
                RETURNING token, created_at;
                """,
                (tg_user_id, token)
            )

            row = cursor.fetchone()

            if not row:
                return False

            created_at = row[1]

            cursor.execute(
                """
                INSERT INTO users (tg_user_id, admin, created_at, name)
                VALUES (
                    %s,
                    FALSE,
                    %s,
                    COALESCE(%s, 'Друг')
                )
                ON CONFLICT (tg_user_id) DO UPDATE
                SET name = EXCLUDED.name;
                """,
                (tg_user_id, created_at, clean_name)
            )

            return True


def is_user_activated(tg_user_id: int) -> bool:
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT EXISTS(
                    SELECT 1
                    FROM payment_tokens
                    WHERE tg_user_id = %s
                      AND status = 'used'
                );
                """,
                (tg_user_id,)
            )
            return cursor.fetchone()[0]


def is_admin(tg_user_id: int) -> bool:
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT admin FROM users WHERE tg_user_id = %s;",
                (tg_user_id,)
            )
            result = cur.fetchone()
            return bool(result and result[0])


def get_all_activated_users_with_names():
    """
    Возвращает список словарей c tg_user_id и name для всех пользователей с активным доступом.
    Каждый пользователь ровно один раз, даже если у него несколько использованных токенов.
    Если у пользователя нет записи в users, берёт name = 'Друг'.
    """
    with get_connection() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cursor:
            cursor.execute(
                """
                SELECT DISTINCT ON (pt.tg_user_id)
                    pt.tg_user_id,
                    COALESCE(u.name, 'Друг') AS name
                FROM payment_tokens pt
                LEFT JOIN users u ON pt.tg_user_id = u.tg_user_id
                WHERE pt.status = 'used' AND pt.tg_user_id IS NOT NULL
                ORDER BY pt.tg_user_id;
                """
            )
            return cursor.fetchall()

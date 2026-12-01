"""Penyimpanan riwayat percakapan per chat menggunakan PostgreSQL.

Modul ini menyimpan pesan user dan model ke database PostgreSQL sehingga bot
dapat mengingat konteks percakapan sebelumnya dalam satu chat.
Hanya teks yang disimpan; konten non-teks seperti gambar diabaikan.
"""

import json
import logging
from contextlib import contextmanager

import psycopg2
from google.genai import types
from psycopg2.extras import RealDictCursor

import config

logger = logging.getLogger(__name__)

CREATE_TABLES_SQL = """
CREATE TABLE IF NOT EXISTS telegram_updates (
    update_id BIGINT PRIMARY KEY,
    chat_id BIGINT NOT NULL,
    body TEXT NOT NULL,
    sent_at BIGINT,
    reply TEXT,
    state TEXT NOT NULL DEFAULT 'pending',
    available_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS telegram_updates_pending ON telegram_updates (available_at)
    WHERE state IN ('pending', 'ready');
CREATE INDEX IF NOT EXISTS telegram_updates_sending ON telegram_updates (state)
    WHERE state='sending';
CREATE TABLE IF NOT EXISTS expense_operations (
    update_id BIGINT REFERENCES telegram_updates,
    operation_key TEXT NOT NULL,
    result JSONB,
    PRIMARY KEY (update_id, operation_key)
);
CREATE TABLE IF NOT EXISTS messages (
    id BIGSERIAL PRIMARY KEY,
    chat_id BIGINT NOT NULL,
    role TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_messages_chat_id ON messages(chat_id);
"""

_DEFAULT_LIMIT = 20


@contextmanager
def _get_cursor(commit: bool = False):
    """Context manager untuk mendapatkan cursor PostgreSQL."""
    conn = None
    try:
        conn = psycopg2.connect(config.DATABASE_URL)
        cursor = conn.cursor(cursor_factory=RealDictCursor)
        yield cursor
        if commit:
            conn.commit()
    except Exception:
        if conn is not None:
            conn.rollback()
        raise
    finally:
        if conn is not None:
            conn.close()


def init_db() -> None:
    """Inisialisasi tabel messages dan migrasi skema lama jika perlu."""
    with _get_cursor(commit=True) as cursor:
        cursor.execute(CREATE_TABLES_SQL)

        # Deteksi skema lama yang masih menggunakan kolom parts_json.
        cursor.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_name = 'messages' AND column_name = 'parts_json'
            """
        )
        if cursor.fetchone():
            cursor.execute("ALTER TABLE messages ADD COLUMN IF NOT EXISTS text TEXT")
            cursor.execute("SELECT id, parts_json FROM messages")
            rows = cursor.fetchall()
            for row in rows:
                try:
                    content = types.Content.model_validate(json.loads(row["parts_json"]))
                    text = _content_to_text(content)
                except Exception:
                    text = ""
                cursor.execute(
                    "UPDATE messages SET text = %s WHERE id = %s",
                    (text, row["id"]),
                )
            cursor.execute("ALTER TABLE messages DROP COLUMN parts_json")
            cursor.execute("ALTER TABLE messages ALTER COLUMN text SET NOT NULL")
            logger.info("Migrasi skema lama parts_json -> text selesai")

    logger.info("Database memory siap digunakan")


def _content_to_text(content: types.Content) -> str:
    """Gabungkan semua teks dari part-part content menjadi satu string."""
    texts = []
    for part in content.parts or []:
        text = getattr(part, "text", None)
        if text:
            texts.append(text)
    return "".join(texts)


def load_history(chat_id: int | str, limit: int = _DEFAULT_LIMIT) -> list[types.Content]:
    """Muat riwayat pesan terakhir untuk chat_id tertentu.

    Args:
        chat_id: ID chat Telegram.
        limit: jumlah pesan terakhir yang dimuat.

    Returns:
        List types.Content yang siap dikirim ke Gemini.
    """
    with _get_cursor() as cursor:
        cursor.execute(
            """
            SELECT role, text
            FROM (
                SELECT id, role, text
                FROM messages
                WHERE chat_id = %s
                ORDER BY id DESC
                LIMIT %s
            ) sub
            ORDER BY id ASC
            """,
            (str(chat_id), limit),
        )
        rows = cursor.fetchall()

    history = []
    for row in rows:
        try:
            history.append(
                types.Content(role=row["role"], parts=[types.Part(text=row["text"])])
            )
        except Exception as exc:
            logger.warning("Gagal memuat pesan dari history chat %s: %s", chat_id, exc)
            continue
    return history


def append_history(chat_id: int | str, contents: list[types.Content]) -> None:
    """Simpan daftar contents ke database untuk chat_id tertentu.

    Args:
        chat_id: ID chat Telegram.
        contents: list types.Content yang akan disimpan.
    """
    if not contents:
        return

    records = [
        (str(chat_id), content.role, _content_to_text(content))
        for content in contents
    ]

    with _get_cursor(commit=True) as cursor:
        cursor.executemany(
            """
            INSERT INTO messages (chat_id, role, text)
            VALUES (%s, %s, %s)
            """,
            records,
        )


def clear_history(chat_id: int | str) -> None:
    """Hapus seluruh riwayat untuk chat_id tertentu."""
    with _get_cursor(commit=True) as cursor:
        cursor.execute(
            "DELETE FROM messages WHERE chat_id = %s",
            (str(chat_id),),
        )

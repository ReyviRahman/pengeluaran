"""Persist Telegram work and serialize worksheet mutations across workers."""
import json
import logging
from contextlib import contextmanager

from memory import _get_cursor


def enqueue(update_id, chat_id, body, sent_at):
    with _get_cursor(commit=True) as cur:
        cur.execute("""
            INSERT INTO telegram_updates (update_id, chat_id, body, sent_at)
            VALUES (%s,%s,%s,%s) ON CONFLICT (update_id) DO NOTHING
        """, (update_id, chat_id, body, sent_at))


@contextmanager
def next_job():
    # All chats share one worksheet. Keep the lock while external I/O is in
    # flight, but commit checkpoints through separate short transactions.
    with _get_cursor() as cur:
        cur.execute("SELECT pg_try_advisory_lock(84217631) AS acquired")
        if not cur.fetchone()["acquired"]:
            yield None
            return
        cur.execute("""
            UPDATE telegram_updates SET state='delivery_unknown' WHERE state='sending'
            RETURNING update_id
        """)
        for interrupted in cur.fetchall():
            logging.warning("Pengiriman terputus update_id=%s", interrupted["update_id"])
        cur.connection.commit()
        cur.execute("""
            SELECT * FROM telegram_updates
            WHERE state IN ('ready','pending') AND available_at <= now()
            ORDER BY available_at, update_id LIMIT 1
        """)
        job = cur.fetchone()
        cur.connection.commit()
        yield job


def begin_delivery(update_id):
    with _get_cursor(commit=True) as cur:
        cur.execute("""
            UPDATE telegram_updates SET state='sending' WHERE update_id=%s AND state='ready'
        """, (update_id,))
        return cur.rowcount == 1


def checkpoint(update_id, state, delay=0):
    with _get_cursor(commit=True) as cur:
        cur.execute("""
            UPDATE telegram_updates SET state=%s,
                available_at=clock_timestamp() + %s * interval '1 second'
            WHERE update_id=%s
        """, (state, delay, update_id))


def reserve(update_id, key):
    with _get_cursor(commit=True) as cur:
        cur.execute("""
            INSERT INTO expense_operations (update_id, operation_key)
            VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING operation_key
        """, (update_id, key))
        return cur.fetchone() is not None


def record(update_id, key, result):
    with _get_cursor(commit=True) as cur:
        cur.execute("""
            UPDATE expense_operations SET result=%s::jsonb
            WHERE update_id=%s AND operation_key=%s
        """, (json.dumps(result), update_id, key))


def operations(update_id):
    with _get_cursor() as cur:
        cur.execute("""
            SELECT operation_key, result FROM expense_operations
            WHERE update_id=%s ORDER BY operation_key
        """, (update_id,))
        return cur.fetchall()


def save_reply(job, reply):
    with _get_cursor(commit=True) as cur:
        cur.executemany(
            "INSERT INTO messages (chat_id,role,text) VALUES (%s,%s,%s)",
            [(job["chat_id"], "user", job["body"]), (job["chat_id"], "model", reply)],
        )
        cur.execute("""
            UPDATE telegram_updates SET reply=%s, state='ready' WHERE update_id=%s
        """, (reply, job["update_id"]))

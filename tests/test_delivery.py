"""Set TEST_DATABASE_URL to exercise the worker against an isolated PostgreSQL schema."""
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import psycopg2
import pytest
from fastapi.testclient import TestClient
from psycopg2.extensions import make_dsn

import agent
import config
import inbox
import main
import memory
import telegram
import tools


@pytest.mark.parametrize(("result", "expected"), [
    ({"count": 1, "items": [{"Keterangan": "Kopi", "Pengeluaran": 10000}], "total": 10000}, "Rp10.000"),
    ({"count": 0, "items": [], "total": 0}, "Belum ada"),
    ({"error": "timeout"}, "belum bisa dibaca"),
])
def test_daily_first_message_at_jakarta_midnight(monkeypatch, result, expected):
    read = MagicMock(return_value=result)
    monkeypatch.setattr(tools, "get_expenses", read)
    monkeypatch.setattr(agent, "get_client", lambda: pytest.fail("Unexpected Gemini call"))
    monkeypatch.setattr(memory, "load_history", lambda *_: pytest.fail("Unexpected history read"))
    stamp = int(datetime(2026, 11, 30, 17, tzinfo=timezone.utc).timestamp())
    reply, _ = agent.run_agent("Pengeluaran hari ini?", chat_id=5, update_id=1, sent_at=stamp)
    assert expected in reply
    read.assert_called_once_with(filter_date="2026-12-01")
    assert agent.daily_reply("pengeluaran makan hari ini", "2026-12-01") is None


@pytest.fixture
def db(monkeypatch):
    dsn = os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Requires TEST_DATABASE_URL")
    schema = "bot_test_" + uuid.uuid4().hex
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f"CREATE SCHEMA {schema}")
    monkeypatch.setattr(config, "DATABASE_URL", make_dsn(dsn, options=f"-c search_path={schema}"))
    monkeypatch.setattr(config, "WEBHOOK_SECRET", "")
    monkeypatch.setattr(telegram, "set_webhook", AsyncMock())
    monkeypatch.setattr(telegram, "run_worker", AsyncMock())
    monkeypatch.setattr(telegram, "send_chat_action", AsyncMock())
    memory.init_db()
    try:
        yield
    finally:
        with conn.cursor() as cur:
            cur.execute(f"DROP SCHEMA {schema} CASCADE")
        conn.close()


def state(uid):
    with memory._get_cursor() as cur:
        cur.execute("SELECT state FROM telegram_updates WHERE update_id=%s", (uid,))
        return cur.fetchone()["state"]


def test_duplicate_webhook_tool_and_timeout(db, monkeypatch):
    sheet = MagicMock()
    headers = ["Tgl", "Keterangan", "Pengeluaran"]
    rows = []
    sheet.row_values.side_effect = lambda _: headers.copy()
    sheet.get_all_values.return_value = [headers, ["", "", "", "", "total", "saldo"]]
    sheet.col_count = 26
    def header(row, col, label):
        assert (row, col) == (1, 7)
        headers.extend(["", "", "", label])
    sheet.update_cell.side_effect = header
    def append(row, **kwargs):
        rows.append(row)
        raise TimeoutError("Lost acknowledgement")
    sheet.append_row.side_effect = append
    sheet.col_values.side_effect = lambda col: [row[col-1] for row in rows]
    monkeypatch.setattr(config, "GOOGLE_SHEET_ID", "test")
    monkeypatch.setattr(tools, "_get_sheet", lambda: sheet)
    call = SimpleNamespace(name="add_expense", args={"keterangan":"Kopi", "jumlah":10000})
    candidate = SimpleNamespace(content=SimpleNamespace())
    model = MagicMock()
    response = SimpleNamespace(candidates=[candidate], function_calls=[call, call])
    model.models.generate_content.side_effect = [response, TimeoutError(), response, TimeoutError()]
    monkeypatch.setattr(agent, "get_client", lambda: model)
    send = AsyncMock()
    monkeypatch.setattr(telegram, "send_message", send)
    payload = {"update_id": 42, "message": {"chat": {"id": 1}, "text": "Kopi 10k"}}
    with TestClient(main.app) as client:
        with ThreadPoolExecutor(max_workers=4) as pool:
            statuses = list(pool.map(lambda _: client.post("/webhook", json=payload).status_code, range(4)))
        assert statuses == [200]*4
        send.assert_not_called()
        # A second intentional purchase with the same text remains valid.
        assert client.post("/", json=dict(payload, update_id=43)).status_code == 200
    with inbox.next_job() as job:
        assert job["update_id"] == 42
        assert not telegram.process_next()
    assert telegram.process_next()
    assert telegram.process_next()
    assert not telegram.process_next()
    assert len(rows) == 2
    assert rows[0][-1] != rows[1][-1]
    assert send.await_count == 2
    assert "sudah tercatat" in send.await_args.args[1]
    assert state(42) == state(43) == "sent"


def test_delivery_retry_and_restart(db, monkeypatch):
    run = MagicMock(return_value=("Total Rp10.000", []))
    monkeypatch.setattr(agent, "run_agent", run)
    send = AsyncMock(side_effect=[httpx.ConnectTimeout("offline"), None])
    monkeypatch.setattr(telegram, "send_message", send)
    inbox.enqueue(1, 5, "pengeluaran hari ini", None)
    assert telegram.process_next()
    assert state(1) == "ready"
    inbox.checkpoint(1, "ready")
    assert telegram.process_next()
    assert state(1) == "sent"
    run.assert_called_once()
    assert len(memory.load_history(5)) == 2
    inbox.enqueue(2, 5, "halo", None)
    send.side_effect = httpx.ReadTimeout("Lost acknowledgement")
    assert telegram.process_next()
    assert state(2) == "delivery_unknown"
    inbox.enqueue(3, 5, "halo", None)
    inbox.checkpoint(3, "ready")
    assert inbox.begin_delivery(3)
    assert not telegram.process_next()
    assert state(3) == "delivery_unknown"
    assert send.await_count == 3


def test_recover_after_sheet_write_before_receipt(db, monkeypatch):
    inbox.enqueue(9, 2, "Kopi 10k", None)
    key = '["add_expense", {"keterangan": "kopi"}]'
    assert inbox.reserve(9, key)
    exists = MagicMock(return_value=True)
    monkeypatch.setattr(tools, "transaction_exists", exists)
    send = AsyncMock()
    monkeypatch.setattr(telegram, "send_message", send)
    monkeypatch.setattr(agent, "run_agent", lambda *a, **kw: pytest.fail("Replanned committed write"))
    assert telegram.process_next()
    exists.assert_called_once_with(agent.transaction_id(9, key))
    assert "sudah tercatat" in send.await_args.args[1]
    assert state(9) == "sent"

def test_telegram_rate_limit_retries_reply(db, monkeypatch):
    inbox.enqueue(20, 2, "halo", None)
    monkeypatch.setattr(agent, "run_agent", MagicMock(return_value=("Halo", [])))
    request = httpx.Request("POST", "https://example.invalid")
    rejected = httpx.Response(429, request=request, json={"parameters": {"retry_after": 60}})
    send = AsyncMock(side_effect=[httpx.HTTPStatusError("rate limited", request=request, response=rejected), None])
    monkeypatch.setattr(telegram, "send_message", send)
    assert telegram.process_next()
    assert state(20) == "ready"
    assert not telegram.process_next()
    inbox.checkpoint(20, "ready")
    assert telegram.process_next()
    assert state(20) == "sent"
    agent.run_agent.assert_called_once()

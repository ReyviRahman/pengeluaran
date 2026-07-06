from unittest.mock import MagicMock, patch

import pytest
from google.genai import types

import memory


@pytest.fixture
def mock_pg():
    """Fixture untuk mock koneksi dan cursor PostgreSQL."""
    cursor = MagicMock()
    cursor.fetchall.return_value = []

    conn = MagicMock()
    conn.cursor.return_value = cursor

    with patch("memory.psycopg2.connect", return_value=conn):
        yield conn, cursor


def test_init_db_creates_table(mock_pg):
    _, cursor = mock_pg
    cursor.fetchone.return_value = None
    memory.init_db()
    assert cursor.execute.called
    # Pastikan SQL pembuatan tabel dieksekusi.
    executed_sql = "\n".join(call.args[0] for call in cursor.execute.call_args_list)
    assert "CREATE TABLE IF NOT EXISTS messages" in executed_sql
    assert "text TEXT" in executed_sql


def test_init_db_migrates_old_schema(mock_pg):
    _, cursor = mock_pg
    cursor.fetchone.return_value = {"column_name": "parts_json"}
    cursor.fetchall.return_value = [
        {"id": 1, "parts_json": '{"role": "user", "parts": [{"text": "halo"}]}'},
        {"id": 2, "parts_json": '{"role": "model", "parts": [{"text": "halo juga"}]}'},
    ]

    memory.init_db()

    executed_sql = "\n".join(call.args[0] for call in cursor.execute.call_args_list)
    assert "ADD COLUMN IF NOT EXISTS text" in executed_sql
    assert "DROP COLUMN parts_json" in executed_sql
    assert "ALTER COLUMN text SET NOT NULL" in executed_sql

    update_calls = [
        call for call in cursor.execute.call_args_list
        if "UPDATE messages SET text" in call.args[0]
    ]
    assert len(update_calls) == 2
    assert update_calls[0].args[1] == ("halo", 1)
    assert update_calls[1].args[1] == ("halo juga", 2)


def test_load_history_empty(mock_pg):
    _, cursor = mock_pg
    cursor.fetchall.return_value = []

    history = memory.load_history(12345)

    assert history == []
    cursor.execute.assert_called_once()
    args = cursor.execute.call_args.args
    assert args[1] == ("12345", 20)


def test_load_history_returns_contents(mock_pg):
    _, cursor = mock_pg
    cursor.fetchall.return_value = [
        {"role": "user", "text": "halo"},
        {"role": "model", "text": "halo juga"},
    ]

    history = memory.load_history(12345)

    assert len(history) == 2
    assert history[0].role == "user"
    assert history[0].parts[0].text == "halo"
    assert history[1].role == "model"
    assert history[1].parts[0].text == "halo juga"


def test_load_history_with_limit(mock_pg):
    _, cursor = mock_pg
    cursor.fetchall.return_value = []

    memory.load_history(12345, limit=5)

    args = cursor.execute.call_args.args
    assert args[1] == ("12345", 5)


def test_append_history_saves_contents(mock_pg):
    _, cursor = mock_pg
    contents = [
        types.Content(role="user", parts=[types.Part(text="halo")]),
        types.Content(role="model", parts=[types.Part(text="halo juga")]),
    ]

    memory.append_history(12345, contents)

    assert cursor.executemany.called
    args = cursor.executemany.call_args.args
    records = args[1]
    assert len(records) == 2
    assert records[0] == ("12345", "user", "halo")
    assert records[1] == ("12345", "model", "halo juga")


def test_append_history_ignores_image_parts(mock_pg):
    _, cursor = mock_pg
    contents = [
        types.Content(
            role="user",
            parts=[types.Part(inline_data=types.Blob(data=b"fake", mime_type="image/png"))],
        ),
    ]

    memory.append_history(12345, contents)

    records = cursor.executemany.call_args.args[1]
    assert records[0] == ("12345", "user", "")


def test_append_history_empty_list_does_nothing(mock_pg):
    _, cursor = mock_pg
    memory.append_history(12345, [])
    cursor.executemany.assert_not_called()


def test_clear_history_deletes_rows(mock_pg):
    _, cursor = mock_pg
    memory.clear_history(12345)

    assert cursor.execute.called
    args = cursor.execute.call_args.args
    assert "DELETE FROM messages" in args[0]
    assert args[1] == ("12345",)

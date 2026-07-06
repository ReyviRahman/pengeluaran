from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import agent


def _make_text_response(text: str):
    """Buat mock response Gemini yang hanya mengandung teks."""
    part = SimpleNamespace(text=text)
    content = SimpleNamespace(parts=[part])
    candidate = SimpleNamespace(content=content)
    return SimpleNamespace(candidates=[candidate], text=text, function_calls=[])


def test_run_agent_returns_text():
    """Prompt sederhana harus dijawab dengan teks dari Gemini."""
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = _make_text_response(
        "Halo! Ada yang bisa saya bantu?"
    )

    with patch("agent.get_client", return_value=mock_client):
        reply, _ = agent.run_agent("halo")

    assert reply == "Halo! Ada yang bisa saya bantu?"
    mock_client.models.generate_content.assert_called_once()


def test_run_agent_returns_fallback_on_empty_text():
    """Jika Gemini mengembalikan teks kosong, fungsi harus mengembalikan fallback."""
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = _make_text_response("")

    with patch("agent.get_client", return_value=mock_client):
        reply, _ = agent.run_agent("halo")

    assert reply == agent.FALLBACK_MESSAGE


def test_run_agent_saves_original_user_message_to_memory():
    """Memory harus menyimpan pesan asli user, bukan pesan dengan konteks runtime."""
    mock_client = MagicMock()
    mock_client.models.generate_content.return_value = _make_text_response(
        "Halo Rey! Ada yang bisa dibantu?"
    )

    with (
        patch("agent.get_client", return_value=mock_client),
        patch("agent.memory.load_history", return_value=[]),
        patch("agent.memory.append_history") as append_history,
    ):
        reply, _ = agent.run_agent("halo", chat_id=5988314673)

    assert reply == "Halo Rey! Ada yang bisa dibantu?"
    append_history.assert_called_once()
    chat_id, saved_contents = append_history.call_args.args
    assert chat_id == 5988314673
    assert saved_contents[0].role == "user"
    assert saved_contents[0].parts[0].text == "halo"
    assert "[Konteks:" not in saved_contents[0].parts[0].text
    assert saved_contents[1].role == "model"
    assert saved_contents[1].parts[0].text == "Halo Rey! Ada yang bisa dibantu?"

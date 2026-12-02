import logging
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from google import genai
from google.genai import errors, types

import config
import memory
import inbox
import tools
from tools import TOOL_DECLARATIONS, TOOL_FUNCTIONS

logger = logging.getLogger(__name__)

# Client disimpan sebagai singleton. google-genai SDK memiliki underlying httpx
# session yang akan ditutup saat Client di-garbage-collect; membuat client baru
# tiap request sering menyebabkan error "Cannot send a request, as the client
# has been closed" (googleapis/python-genai#1763).
_client: genai.Client | None = None


def get_client() -> genai.Client:
    global _client
    if _client is None:
        if not config.GEMINI_API_KEY:
            raise ValueError("GEMINI_API_KEY belum diatur di file .env")
        _client = genai.Client(api_key=config.GEMINI_API_KEY)
    return _client

THINKING_LEVEL = "minimal"  # minimal = cepat & murah

HARI = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli",
        "Agustus", "September", "Oktober", "November", "Desember"]
MAX_TOOL_ITERATIONS = 5
FALLBACK_MESSAGE = "Bot belum berhasil menyelesaikan permintaan ini."
GEMINI_BUSY_MESSAGE = "Google Gemini sedang sibuk. Coba kirim pesan ini lagi sebentar lagi."

def render_system_prompt() -> str:
    """Baca prompts/system.md dan isi template variables.
    """
    raw = (Path(__file__).parent / "prompts" / "system.md").read_text(encoding="utf-8")

    replacements = {
        "{{currentDateContext}}": (
            "Tanggal dan jam SAAT INI selalu diberikan di awal setiap pesan user "
            "(dalam tanda [Konteks: ...]). Jadikan itu satu-satunya acuan waktu untuk "
            "menghitung 'hari ini', 'besok', 'lusa', dan sebagainya."
        ),
    }
    for key, value in replacements.items():
        raw = raw.replace(key, value)
    return raw

SYSTEM_PROMPT = render_system_prompt()

GENERATE_CONFIG = types.GenerateContentConfig(
    system_instruction=SYSTEM_PROMPT,
    tools=[types.Tool(function_declarations=TOOL_DECLARATIONS)],
    thinking_config=types.ThinkingConfig(thinking_level=THINKING_LEVEL),
    temperature=0.7,
)

WIB = timezone(timedelta(hours=7), "WIB")
DAILY_QUERY = re.compile(
    r"(?:(?:berapa|cek|lihat|tampilkan|rincian|daftar|apa saja|total) )*"
    r"pengeluaran(?:ku| saya| aku)? hari ini(?: (?:berapa|apa saja|apa aja|dong|ya))*"
)


def daily_reply(text, date):
    query = " ".join(text.casefold().strip(" .?!").split())
    if not DAILY_QUERY.fullmatch(query):
        return None
    result = tools.get_expenses(filter_date=date)
    if "error" in result:
        return "Pengeluaran hari ini belum bisa dibaca dari Google Sheets. Coba lagi sebentar."
    if not result["count"]:
        return "Belum ada pengeluaran hari ini."

    def rupiah(amount):
        return f"Rp{amount:,.0f}".replace(",", ".")

    lines = [f"Total pengeluaran hari ini {rupiah(result['total'])} ({result['count']} transaksi)."]
    if "berapa" not in query and "total" not in query:
        for item in result["items"]:
            line = f"{item['Keterangan'][:160]}: {rupiah(item['Pengeluaran'])}"
            if sum(map(len, lines)) + len(lines) + len(line) > 3900:
                lines.append("Daftar selengkapnya ada di Sheet.")
                break
            lines.append(line)
    return "\n".join(lines)


def transaction_id(update_id, key):
    digest = hashlib.sha256(key.encode()).hexdigest()[:24]
    return f"tg-{update_id}-{digest}"


UNCERTAIN = "Status perubahan belum bisa dipastikan. Periksa Sheet sebelum mengulang."


def recover_operation(update_id, key, result):
    if result is not None:
        return result
    name, args = json.loads(key)
    if name == "add_expense" and tools.transaction_exists(transaction_id(update_id, key)):
        return {"success": True, "message": f"Pengeluaran {args['keterangan']} sudah tercatat."}
    return {"error": UNCERTAIN}


class OperationInterrupted(Exception):
    """Resume a reserved mutation from its database receipt."""


def mutate(update_id, name, args, cache, date):
    args = args.copy()
    if name == "add_expense":
        args["tanggal"] = tools._parse_date_flexible(args.get("tanggal") or date)
        args["jumlah"] = float(args["jumlah"])
        args["keterangan"] = args["keterangan"].strip()
    identity = {k: v.casefold() if isinstance(v, str) else v for k, v in args.items()}
    key = json.dumps([name, identity], sort_keys=True, ensure_ascii=False)
    if key in cache:
        return cache[key]
    if update_id is not None:
        if not inbox.reserve(update_id, key):
            raise OperationInterrupted("Operasi sudah diklaim")
        if name == "add_expense":
            args["transaction_id"] = transaction_id(update_id, key)
    cache[key] = {"error": UNCERTAIN}
    try:
        result = TOOL_FUNCTIONS[name](**args)
        if update_id is not None:
            if result.get("uncertain"):
                result = recover_operation(update_id, key, None)
            inbox.record(update_id, key, result)
    except Exception as exc:
        if update_id is not None:
            raise OperationInterrupted(key) from exc
        raise
    cache[key] = result
    return result


def receipt(results):
    return "\n".join(r.get("message") or r.get("error", UNCERTAIN) for r in results)


def run_agent(
    user_message: str,
    chat_id: int | str | None = None,
    history: list | None = None,
    images: list[tuple[bytes, str]] | None = None,
    *, update_id: int | None = None, sent_at: int | None = None,
) -> tuple[str, list]:
    """Jalankan satu giliran percakapan.

    Args:
        user_message: pesan user terbaru (sudah digabung buffer kalau dari WA).
        chat_id: ID chat Telegram. Jika diberikan, history akan dimuat dan
            disimpan otomatis oleh memory.py.
        history: list of types.Content dari giliran-giliran sebelumnya.
            Digunakan jika chat_id tidak diberikan, misalnya untuk unit test.
        images: daftar (bytes, mime) gambar dari customer untuk dibaca Gemini.

    Returns:
        (jawaban_text, history_baru) -- history_baru sudah termasuk giliran ini.
    """
    now = datetime.fromtimestamp(sent_at, WIB) if sent_at is not None else datetime.now(WIB)
    today = now.date().isoformat()
    base_history = list(history or [])
    direct = daily_reply(user_message or "", today) if not images else None
    if chat_id is not None and direct is None:
        base_history = memory.load_history(chat_id)

    date_ctx = (f"Hari ini {HARI[now.weekday()]}, {now.day} {BULAN[now.month - 1]} {now.year} "
                f"({now:%Y-%m-%d}), pukul {now:%H:%M}")

    if not user_message:
        user_message = "(customer mengirim gambar tanpa teks)"

    parts = [types.Part(text=f"[Konteks: {date_ctx}]\n{user_message}")]
    for img_bytes, mime in (images or []):
        parts.append(types.Part.from_bytes(data=img_bytes, mime_type=mime))

    contents = list(base_history)
    contents.append(types.Content(role="user", parts=parts))
    user_memory = types.Content(role="user", parts=[types.Part(text=user_message)])

    def finish(reply):
        model_memory = types.Content(role="model", parts=[types.Part(text=reply)])
        if chat_id is not None and update_id is None:
            memory.append_history(chat_id, [user_memory, model_memory])
        return reply, contents

    if direct is not None:
        contents.append(types.Content(role="model", parts=[types.Part(text=direct)]))
        return finish(direct)

    mutations = {}
    try:
        for _ in range(MAX_TOOL_ITERATIONS):
            try:
                response = get_client().models.generate_content(
                    model=config.GEMINI_MODEL,
                    contents=contents,
                    config=GENERATE_CONFIG,
                )
            except errors.ServerError as exc:
                if exc.code != 503:
                    raise
                logger.warning("Gemini 503 untuk update_id=%s", update_id)
                return finish(receipt(mutations.values()) or GEMINI_BUSY_MESSAGE)

            candidate = response.candidates[0]
            contents.append(candidate.content)  # simpan giliran model (text/function call)

            function_calls = response.function_calls or []
            if not function_calls:
                return finish(response.text or receipt(mutations.values()) or FALLBACK_MESSAGE)

            # Eksekusi SEMUA function call di giliran ini, balikan hasilnya
            result_parts = []
            for fc in function_calls:
                logger.info("update_id=%s tool=%s", update_id, fc.name)
                func = TOOL_FUNCTIONS.get(fc.name)
                if fc.name in {"add_expense", "delete_expense"}:
                    result = mutate(update_id, fc.name, dict(fc.args), mutations, today)
                    if result.get("error") == UNCERTAIN:
                        return finish(receipt(mutations.values()))
                elif func is None:
                    result = {"error": f"Tool '{fc.name}' tidak dikenal."}
                else:
                    result = func(**dict(fc.args))
                result_parts.append(types.Part.from_function_response(
                    name=fc.name, response={"result": result},
                ))
            contents.append(types.Content(role="user", parts=result_parts))

    except OperationInterrupted:
        raise
    except Exception:
        logger.exception("Gagal memproses update_id=%s", update_id)
    return finish(receipt(mutations.values()) or FALLBACK_MESSAGE)

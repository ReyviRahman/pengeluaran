import logging

import httpx

import asyncio
import inbox
import agent
import config

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
# Matikan logging httpx agar URL dengan token bot tidak tercetak di log.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

TELEGRAM_API_BASE = f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}"


async def send_message(chat_id: int, text: str) -> None:
    """Mengirim pesan balasan ke Telegram."""
    url = f"{TELEGRAM_API_BASE}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
    }

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(url, json=payload)
        response.raise_for_status()
        if not response.json().get("ok"):
            raise ValueError("Telegram belum mengonfirmasi pengiriman")


async def send_chat_action(chat_id: int, action: str) -> None:
    """Mengirim status typing/typing indicator ke Telegram."""
    url = f"{TELEGRAM_API_BASE}/sendChatAction"
    payload = {
        "chat_id": chat_id,
        "action": action,
    }

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
    except Exception as exc:
        logger.error("Error saat kirim chat action ke Telegram: %s", exc)


def process_next() -> bool:
    with inbox.next_job() as job:
        if job is None:
            return False
        uid = job["update_id"]
        if job["state"] == "pending":
            try:
                previous = inbox.operations(uid)
                if previous:
                    # A worker stopped after reserving a mutation. Reconcile the
                    # receipt without asking Gemini to plan new writes.
                    results = [agent.recover_operation(uid, op["operation_key"], op["result"])
                               for op in previous]
                    reply = agent.receipt(results) + "\nProses sempat terputus. Periksa hasil tiap item."
                else:
                    asyncio.run(send_chat_action(job["chat_id"], "typing"))
                    reply, _ = agent.run_agent(job["body"], chat_id=job["chat_id"],
                                               update_id=uid, sent_at=job["sent_at"])
                inbox.save_reply(job, reply)
            except Exception:
                inbox.checkpoint(uid, "pending", delay=10)
                raise
        else:
            reply = job["reply"]

        if not inbox.begin_delivery(uid):
            return True
        try:
            asyncio.run(send_message(job["chat_id"], reply[:4096]))
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
            inbox.checkpoint(uid, "ready", delay=10)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 429:
                delay = exc.response.json().get("parameters", {}).get("retry_after", 10)
                inbox.checkpoint(uid, "ready", delay=max(1, delay))
            else:
                state = "failed" if 400 <= status < 500 else "delivery_unknown"
                inbox.checkpoint(uid, state)
                logger.error("update_id=%s sendMessage HTTP %s state=%s", uid, status, state)
        except Exception as exc:
            inbox.checkpoint(uid, "delivery_unknown")
            logger.error("update_id=%s hasil pengiriman belum pasti (%s)", uid, type(exc).__name__)
        else:
            inbox.checkpoint(uid, "sent")
        return True


async def run_worker(stop):
    while not stop.is_set():
        try:
            if await asyncio.to_thread(process_next):
                continue
        except Exception:
            logger.exception("Worker Telegram gagal memproses antrean")
        try:
            await asyncio.wait_for(stop.wait(), timeout=1)
        except TimeoutError:
            pass


async def set_webhook() -> dict | None:
    """Mendaftarkan webhook ke Telegram."""
    url = f"{TELEGRAM_API_BASE}/setWebhook"
    webhook_url = f"{config.WEBHOOK_URL.rstrip('/')}/webhook"

    payload = {
        "url": webhook_url,
    }

    if config.WEBHOOK_SECRET:
        payload["secret_token"] = config.WEBHOOK_SECRET

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
            result = response.json()

        if not result.get("ok"):
            logger.error("Gagal set webhook: %s", result)
            return None

        logger.info("Webhook berhasil didaftarkan: %s", result.get("result", True))
        return result
    except httpx.TimeoutException:
        logger.error("Timeout saat menghubungi Telegram API. Cek koneksi internet atau firewall.")
        return None
    except httpx.HTTPStatusError as exc:
        logger.error("HTTP error saat set webhook: %s - %s", exc.response.status_code, exc.response.text)
        return None
    except Exception as exc:
        logger.error("Unexpected error saat set webhook: %s", exc)
        return None

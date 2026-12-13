import json
from fastapi import HTTPException, Request
from qstash import AsyncQStash, Receiver
from app.config import settings
QUEUE_NAME = "codelens-index"


def is_qstash_enabled() -> bool:
    return bool(settings.qstash_token) and settings.public_base_url.startswith("https://")

async def enqueue_index_batch(payload: dict) -> None:
    client = AsyncQStash(token=settings.qstash_token)
    callback_url = f"{settings.public_base_url.rstrip('/')}/api/internal/index-batch"
    await client.message.enqueue_json(
        queue=QUEUE_NAME,
        url=callback_url,
        body=payload,
        retries=3,
    )


async def verify_qstash_payload(request: Request) -> dict:
    raw_body = (await request.body()).decode("utf-8")

    if is_qstash_enabled():
        signature = request.headers.get("Upstash-Signature", "")
        if not signature:
            raise HTTPException(status_code=401, detail="Missing Upstash-Signature header")

        receiver = Receiver(
            current_signing_key=settings.qstash_current_signing_key,
            next_signing_key=settings.qstash_next_signing_key,
        )
        callback_url = f"{settings.public_base_url.rstrip('/')}/api/internal/index-batch"
        try:
            receiver.verify(body=raw_body, signature=signature, url=callback_url)
        except Exception:
            raise HTTPException(status_code=401, detail="Invalid QStash signature")

    return json.loads(raw_body)
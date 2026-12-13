import json
from fastapi import HTTPException, Request
from qstash import AsyncQStash, Receiver
from app.config import settings
QUEUE_NAME = "codelens-index"
CALLBACK_PATH = "/api/internal/index-batch"
client = AsyncQStash(token=settings.qstash_token)

def is_qstash_enabled() -> bool:
    return bool(
        settings.qstash_token
        and settings.qstash_current_signing_key
        and settings.qstash_next_signing_key
        and settings.public_base_url.startswith("https://")
    )
def get_callback_url() -> str:
    return (
        f"{settings.public_base_url.rstrip('/')}"
        f"{CALLBACK_PATH}"
    )

async def enqueue_index_batch(payload: dict) -> None:
    if not is_qstash_enabled():
        raise RuntimeError("QStash is not properly configured")

    await client.message.enqueue_json(
        queue=QUEUE_NAME,
        url=get_callback_url(),
        body=payload,
        retries=3,
    )

async def verify_qstash_payload(request: Request) -> dict:
    if not is_qstash_enabled():
        raise HTTPException(
            status_code=503,
            detail="QStash is not configured",
        )
    raw_body = await request.body()
    signature = request.headers.get("Upstash-Signature")
    if not signature:
        raise HTTPException(
            status_code=401,
            detail="Missing Upstash-Signature header",
        )
    receiver = Receiver(
        current_signing_key=settings.qstash_current_signing_key,
        next_signing_key=settings.qstash_next_signing_key,
    )
    try:
        receiver.verify(
            body=raw_body.decode("utf-8"),
            signature=signature,
            url=get_callback_url(),
        )
    except Exception:
        raise HTTPException(
            status_code=401,
            detail="Invalid QStash signature",
        )
    try:
        return json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(
            status_code=400,
            detail="Invalid JSON payload",
        )
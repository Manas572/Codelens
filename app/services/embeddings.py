import asyncio
import time
from collections import deque
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from tenacity import retry, stop_after_attempt, wait_exponential
from app.config import settings

EMBED_MODEL = "models/gemini-embedding-001"
EMBED_DIM = 768
BATCH_SIZE = 30
TEXTS_PER_MINUTE = 90  

_window: deque[tuple[float, int]] = deque()  
_lock = asyncio.Lock()


def _client() -> GoogleGenerativeAIEmbeddings:
    return GoogleGenerativeAIEmbeddings(
        model=EMBED_MODEL,
        google_api_key=settings.gemini_api_key,
        output_dimensionality=EMBED_DIM,
    )


async def _reserve(n: int) -> None:
    """Wait until n more texts fit inside the last 60 seconds."""
    async with _lock:
        while True:
            now = time.monotonic()
            while _window and now - _window[0][0] >= 60:
                _window.popleft()
            if sum(count for _, count in _window) + n <= TEXTS_PER_MINUTE:
                _window.append((now, n))
                return
            await asyncio.sleep(60 - (now - _window[0][0]))


@retry(
    stop=stop_after_attempt(6),
    wait=wait_exponential(multiplier=5, min=5, max=60),
    reraise=True,
)
async def _embed_batch(texts: list[str]) -> list[list[float]]:
    await _reserve(len(texts))  # inside the retry, so retries are counted too
    return await _client().aembed_documents(
        texts,
        task_type="RETRIEVAL_DOCUMENT",
        output_dimensionality=EMBED_DIM,
    )


async def embed_chunks(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    vectors: list[list[float]] = []
    for i in range(0, len(texts), BATCH_SIZE):
        vectors.extend(await _embed_batch(texts[i : i + BATCH_SIZE]))
    return vectors


@retry(
    stop=stop_after_attempt(4),
    wait=wait_exponential(multiplier=1, min=1, max=10),
    reraise=True,
)
async def embed_query(question: str) -> list[float]:
    return await _client().aembed_query(
        question,
        task_type="RETRIEVAL_QUERY",
        output_dimensionality=EMBED_DIM,
    )
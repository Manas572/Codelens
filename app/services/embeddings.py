from langchain_google_genai import GoogleGenerativeAIEmbeddings
from tenacity import retry, stop_after_attempt, wait_exponential
from app.config import settings
EMBED_MODEL = "models/gemini-embedding-001"
EMBED_DIM = 768
BATCH_SIZE = 50


def _client() -> GoogleGenerativeAIEmbeddings:
    return GoogleGenerativeAIEmbeddings(
        model=EMBED_MODEL,
        google_api_key=settings.gemini_api_key,
        output_dimensionality=EMBED_DIM,
    )

@retry(
    stop=stop_after_attempt(4),
    wait=wait_exponential(multiplier=1, min=2, max=20),
    reraise=True,
)
async def _embed_batch(texts: list[str]) -> list[list[float]]:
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
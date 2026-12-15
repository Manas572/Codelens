import asyncio
import logging
from app.db import AppState
from app.services.embeddings import embed_chunks
from app.services.github import RepoFile, fetch_file_contents
from app.services.parsers import CodeChunk, parse_file_to_chunks
from app.services.vector_store import upsert_chunks

logger = logging.getLogger(__name__)


def _parse_batch_sync(files: list[RepoFile], contents: dict[str, str]) -> tuple[list[CodeChunk], dict[str, int]]:
    all_chunks: list[CodeChunk] = []
    counts_by_file: dict[str, int] = {}
    for f in files:
        code = contents.get(f.path, "")
        chunks = parse_file_to_chunks(f.path, f.language, code) if code else []
        all_chunks.extend(chunks)
        counts_by_file[f.path] = len(chunks)
    return all_chunks, counts_by_file


async def process_file_batch(repo_id: str, owner: str, name: str, raw_files: list[dict]) -> dict:
    if AppState.db_pool is None:
        raise RuntimeError("Database pool not initialized")
    try:
        files = [RepoFile(**f) for f in raw_files]
        contents = await fetch_file_contents(owner, name, files)
        chunks, counts_by_file = await asyncio.to_thread(_parse_batch_sync, files, contents)
        vectors = await embed_chunks([c.content for c in chunks]) if chunks else []

        async with AppState.db_pool.acquire() as conn:
            if chunks:
                await upsert_chunks(conn, repo_id, chunks, vectors)

            async with conn.transaction():
                await conn.executemany(
                    """
                    INSERT INTO indexed_files (repo_id, file_path, blob_sha, chunk_count)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (repo_id, file_path) DO UPDATE SET
                        blob_sha = EXCLUDED.blob_sha,
                        chunk_count = EXCLUDED.chunk_count,
                        indexed_at = NOW()
                    """,
                    [(repo_id, f.path, f.blob_sha, counts_by_file.get(f.path, 0)) for f in files],
                )
                processed = await conn.fetchval(
                    "SELECT COUNT(*) FROM indexed_files WHERE repo_id = $1",
                    repo_id,
                )
                await conn.execute(
                    """
                    UPDATE repos
                    SET processed_files = $2,
                        status = CASE
                            WHEN $2 >= total_files THEN 'ready'
                            WHEN status = 'failed' THEN 'failed'
                            ELSE 'indexing'
                        END
                    WHERE id = $1
                    """,
                    repo_id,
                    processed,
                )
    except Exception:
        logger.exception("Indexing batch failed for repository %s", repo_id)
        try:
            async with AppState.db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE repos SET status = 'failed' WHERE id = $1 AND status != 'ready'",
                    repo_id,
                )
        except Exception:
            logger.exception("Could not mark repository %s as failed", repo_id)
        raise

    return {"repo_id": repo_id, "files_in_batch": len(files), "chunks_upserted": len(chunks)}

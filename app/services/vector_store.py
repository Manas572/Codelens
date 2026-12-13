import uuid
import asyncpg
from app.services.parsers import CodeChunk

def _vec_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vec) + "]"

async def upsert_chunks(
    conn: asyncpg.Connection,
    repo_id: str,
    chunks: list[CodeChunk],
    embeddings: list[list[float]],
) -> int:
    if not chunks:
        return 0

    file_paths = list({c.file_path for c in chunks})
    rows = [
        (
            uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"{repo_id}:{c.file_path}:{c.start_line}:{c.end_line}:{c.node_type}",
            ),
            repo_id,
            c.file_path,
            c.language,
            c.symbol_name,
            c.parent,
            c.qualified_name,
            c.node_type,
            c.start_line,
            c.end_line,
            c.content,
            _vec_literal(emb),
        )
        for c, emb in zip(chunks, embeddings)
    ]

    async with conn.transaction():
        await conn.execute(
            "DELETE FROM code_chunks WHERE repo_id = $1 AND file_path = ANY($2::text[])",
            repo_id,
            file_paths,
        )
        await conn.executemany(
            """
            INSERT INTO code_chunks (
                id, repo_id, file_path, language, symbol_name, parent,
                qualified_name, node_type, start_line, end_line, content, embedding
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12::vector)
            ON CONFLICT (id) DO UPDATE SET
                symbol_name = EXCLUDED.symbol_name,
                parent = EXCLUDED.parent,
                qualified_name = EXCLUDED.qualified_name,
                content = EXCLUDED.content,
                embedding = EXCLUDED.embedding
            """,
            rows,
        )

    return len(rows)


async def hybrid_search(
    conn: asyncpg.Connection,
    repo_id: str,
    query_text: str,
    query_embedding: list[float],
    limit: int = 8,
    rrf_k: int = 60,
) -> list[dict]:
    async with conn.transaction():
        await conn.execute("SET LOCAL hnsw.iterative_scan = 'relaxed_order'")
        rows = await conn.fetch(
            """
            WITH semantic AS (
                SELECT id, ROW_NUMBER() OVER (ORDER BY embedding <=> $2::vector) AS rank_ix
                FROM code_chunks
                WHERE repo_id = $1
                ORDER BY embedding <=> $2::vector
                LIMIT 30
            ),
            keyword AS (
                SELECT id, ROW_NUMBER() OVER (
                    ORDER BY ts_rank_cd(fts, websearch_to_tsquery('english', $3)) DESC
                ) AS rank_ix
                FROM code_chunks
                WHERE repo_id = $1
                  AND fts @@ websearch_to_tsquery('english', $3)
                LIMIT 30
            ),
            fused AS (
                SELECT
                    COALESCE(s.id, k.id) AS id,
                    COALESCE(1.0 / ($4 + s.rank_ix), 0.0) +
                    COALESCE(1.0 / ($4 + k.rank_ix), 0.0) AS rrf_score
                FROM semantic s
                FULL OUTER JOIN keyword k ON s.id = k.id
            )
            SELECT
                c.file_path, c.language, c.symbol_name, c.parent,
                c.qualified_name, c.node_type, c.start_line, c.end_line,
                c.content, f.rrf_score
            FROM fused f
            JOIN code_chunks c ON c.id = f.id
            ORDER BY f.rrf_score DESC
            LIMIT $5
            """,
            repo_id,
            _vec_literal(query_embedding),
            query_text,
            rrf_k,
            limit,
        )
    return [dict(r) for r in rows]
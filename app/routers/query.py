from uuid import UUID
import asyncpg
from fastapi import APIRouter, Depends, HTTPException
from app.db import get_db
from app.auth import get_current_user
from app.schemas.query import CitationResponse, QueryRequest, QueryResponse
from app.services.embeddings import embed_query
from app.services.llm import answer_repo_question
from app.services.vector_store import hybrid_search

router = APIRouter(prefix="/api/repos", tags=["query"], dependencies=[Depends(get_current_user)])


@router.post("/{repo_id}/query", response_model=QueryResponse)
async def query_repo(
    repo_id: UUID,
    payload: QueryRequest,
    conn: asyncpg.Connection = Depends(get_db),
):
    repo = await conn.fetchrow(
        "SELECT owner, name, default_branch, status FROM repos WHERE id = $1",
        repo_id,
    )
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")
    if repo["status"] != "ready":
        raise HTTPException(status_code=409, detail=f"Repository is currently '{repo['status']}'")

    qvec = await embed_query(payload.question)
    chunks = await hybrid_search(conn, str(repo_id), payload.question, qvec, limit=payload.top_k)

    repo_slug = f"{repo['owner']}/{repo['name']}"
    result = await answer_repo_question(repo_slug, payload.question, chunks)

    citations = [
        CitationResponse(
            file_path=c.file_path,
            symbol_name=c.symbol_name,
            start_line=c.start_line,
            end_line=c.end_line,
            reason=c.reason,
            github_url=(
                f"https://github.com/{repo['owner']}/{repo['name']}"
                f"/blob/{repo['default_branch']}/{c.file_path}#L{c.start_line}-L{c.end_line}"
            ),
        )
        for c in result.citations
    ]

    return QueryResponse(
        answer_markdown=result.answer_markdown,
        citations=citations,
        retrieved_chunks=len(chunks),
    )
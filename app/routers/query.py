from uuid import UUID
import asyncpg
from fastapi import APIRouter, Depends, HTTPException
from app.auth import AuthUser, get_optional_user
from app.db import get_db
from app.schemas.query import CitationResponse, QueryRequest, QueryResponse
from app.services.embeddings import embed_query
from app.services.llm import answer_repo_question
from app.services.vector_store import hybrid_search

router = APIRouter(prefix="/api/repos", tags=["query"])

@router.post("/{repo_id}/query", response_model=QueryResponse)
async def query_repo(repo_id: UUID,payload: QueryRequest,user: AuthUser | None = Depends(get_optional_user),conn: asyncpg.Connection = Depends(get_db),):
    repo = await conn.fetchrow(
        """
        SELECT r.owner, r.name, r.default_branch, r.status, r.is_demo,
               EXISTS(
                   SELECT 1 FROM user_repos ur
                   WHERE ur.repo_id = r.id AND ur.user_id = $2
               ) AS is_owner
        FROM repos r
        WHERE r.id = $1
        """,
        repo_id,
        user.id if user else "",
    )
    if not repo:
        raise HTTPException(status_code=404, detail="Repository not found")
    if not repo["is_demo"] and not repo["is_owner"]:
        if user is None:
            raise HTTPException(status_code=401, detail="Sign in to query this repository")
        raise HTTPException(status_code=403, detail="You do not have access to this repository")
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
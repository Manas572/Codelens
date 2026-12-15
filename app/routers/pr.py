import json
import re
from uuid import UUID
import asyncpg
import httpx
from fastapi import APIRouter, Depends, HTTPException
from app.auth import AuthUser, get_optional_user
from app.db import get_db
from app.schemas.pr import PRCommentResponse, ReviewPRRequest, ReviewPRResponse
from app.services.embeddings import embed_query
from app.services.github import fetch_pr_files
from app.services.llm import PRReviewOutput, review_pull_request
from app.services.vector_store import hybrid_search

router = APIRouter(prefix="/api/repos", tags=["pr"])


def _build_pr_search_query(diff_files: list[dict]) -> str:
    paths = [f["filename"] for f in diff_files[:10]]
    identifiers = set()
    for f in diff_files[:10]:
        for m in re.findall(r"(?:def|class|function|const|export)\s+([A-Za-z_]\w+)", f.get("patch", "")):
            identifiers.add(m)
    return " ".join(paths + list(identifiers)[:15])[:800]

@router.post("/{repo_id}/review-pr", response_model=ReviewPRResponse)
async def review_pr(
    repo_id: UUID,
    payload: ReviewPRRequest,
    user: AuthUser | None = Depends(get_optional_user),
    conn: asyncpg.Connection = Depends(get_db),
):
    repo = await conn.fetchrow(
        """
        SELECT r.owner, r.name, r.status, r.total_files, r.is_demo,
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
            raise HTTPException(status_code=401, detail="Sign in to review PRs for this repository")
        raise HTTPException(status_code=403, detail="You do not have access to this repository")

    if not payload.force_refresh:
        cached = await conn.fetchrow(
            """
            SELECT review_markdown FROM pr_reviews
            WHERE repo_id = $1 AND pr_number = $2
            ORDER BY created_at DESC
            LIMIT 1
            """,
            repo_id,
            payload.pr_number,
        )
        if cached:
            parsed = PRReviewOutput.model_validate(json.loads(cached["review_markdown"]))
            return ReviewPRResponse(
                pr_number=payload.pr_number,
                cached=True,
                summary=parsed.summary,
                comments=[PRCommentResponse(**c.model_dump()) for c in parsed.comments],
                files_reviewed=0,
            )

    if user is None:
        raise HTTPException(status_code=401, detail="Sign in with Google to run a new PR review")

    try:
        diff_files = await fetch_pr_files(repo["owner"], repo["name"], payload.pr_number)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        raise HTTPException(status_code=404 if code == 404 else 502, detail=f"GitHub PR error ({code})")

    if not diff_files:
        raise HTTPException(status_code=400, detail="Pull request has no changed files")

    context_chunks: list[dict] = []
    if repo["status"] == "ready" and repo["total_files"] > 0:
        search_q = _build_pr_search_query(diff_files)
        if search_q.strip():
            qvec = await embed_query(search_q)
            context_chunks = await hybrid_search(conn, str(repo_id), search_q, qvec, limit=8)

    repo_slug = f"{repo['owner']}/{repo['name']}"
    review = await review_pull_request(repo_slug, payload.pr_number, diff_files, context_chunks)

    await conn.execute(
        "INSERT INTO pr_reviews (repo_id, pr_number, review_markdown) VALUES ($1, $2, $3)",
        repo_id,
        payload.pr_number,
        review.model_dump_json(),
    )

    return ReviewPRResponse(
        pr_number=payload.pr_number,
        cached=False,
        summary=review.summary,
        comments=[PRCommentResponse(**c.model_dump()) for c in review.comments],
        files_reviewed=len(diff_files),
    )
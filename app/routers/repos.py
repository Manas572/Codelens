from dataclasses import asdict
from uuid import UUID
import asyncpg
import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from app.auth import AuthUser, get_current_user, get_optional_user
from app.config import settings
from app.db import get_db
from app.schemas.repos import (IndexEnqueueResponse,IndexRepoRequest,RepoListResponse,RepoResponse)
from app.services.github import fetch_repo_tree
from app.services.indexing import process_file_batch
from app.services.qstash import enqueue_index_batch, is_qstash_enabled

router = APIRouter(prefix="/api/repos", tags=["repos"])
BATCH_SIZE = 15

async def _run_local_batches(repo_id: str, owner: str, name: str, batches: list[list[dict]]) -> None:
    for batch in batches:
        await process_file_batch(repo_id, owner, name, batch)


@router.get("", response_model=RepoListResponse)
async def list_repos(user: AuthUser | None = Depends(get_optional_user),conn: asyncpg.Connection = Depends(get_db),):
    if user is None:
        rows = await conn.fetch(
            """
            SELECT id, owner, name, default_branch, status, total_files,
                   processed_files, is_demo, FALSE AS is_owner, created_at
            FROM repos
            WHERE is_demo = TRUE
            ORDER BY created_at DESC
            """
        )
        return RepoListResponse(
            repos=[RepoResponse(**dict(r)) for r in rows],
            slots_used=0,
            slots_max=settings.max_repos_per_user,
        )

    rows = await conn.fetch(
        """
        SELECT r.id, r.owner, r.name, r.default_branch, r.status, r.total_files,
               r.processed_files, r.is_demo, (ur.user_id IS NOT NULL) AS is_owner, r.created_at
        FROM repos r
        LEFT JOIN user_repos ur ON ur.repo_id = r.id AND ur.user_id = $1
        WHERE r.is_demo = TRUE OR ur.user_id IS NOT NULL
        ORDER BY (ur.user_id IS NOT NULL) DESC, r.created_at DESC
        """,
        user.id,
    )
    repos = [RepoResponse(**dict(r)) for r in rows]
    slots_used = sum(1 for r in repos if r.is_owner)
    return RepoListResponse(repos=repos, slots_used=slots_used, slots_max=settings.max_repos_per_user)


@router.get("/{repo_id}/status", response_model=RepoResponse)
async def get_repo_status(repo_id: UUID,user: AuthUser | None = Depends(get_optional_user),conn: asyncpg.Connection = Depends(get_db),):
    row = await conn.fetchrow(
        """
        SELECT r.id, r.owner, r.name, r.default_branch, r.status, r.total_files,
               r.processed_files, r.is_demo,
               EXISTS(SELECT 1 FROM user_repos ur WHERE ur.repo_id = r.id AND ur.user_id = $2) AS is_owner,
               r.created_at
        FROM repos r
        WHERE r.id = $1
        """,
        repo_id,
        user.id if user else "",
    )
    if not row:
        raise HTTPException(status_code=404, detail="Repository not found")
    if not row["is_demo"] and not row["is_owner"]:
        raise HTTPException(status_code=403 if user else 401, detail="Not authorized to view this repository")
    return RepoResponse(**dict(row))


@router.post("/index", status_code=202, response_model=IndexEnqueueResponse)
async def index_repo(payload: IndexRepoRequest,background_tasks: BackgroundTasks,user: AuthUser = Depends(get_current_user),conn: asyncpg.Connection = Depends(get_db),):
    owner, name = payload.owner_and_name
    already_linked = await conn.fetchval(
        """
        SELECT EXISTS(
            SELECT 1 FROM user_repos ur
            JOIN repos r ON r.id = ur.repo_id
            WHERE ur.user_id = $1 AND r.owner = $2 AND r.name = $3
        )
        """,
        user.id,
        owner,
        name,
    )
    if not already_linked:
        current_count = await conn.fetchval(
            "SELECT COUNT(*) FROM user_repos WHERE user_id = $1",
            user.id,
        )
        if current_count >= settings.max_repos_per_user:
            raise HTTPException(
                status_code=403,
                detail=f"Repository limit reached ({settings.max_repos_per_user}/{settings.max_repos_per_user}). Remove one from Account to add another.",
            )
    try:
        branch, files = await fetch_repo_tree(owner, name, payload.branch)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        raise HTTPException(status_code=404 if code == 404 else 502, detail=f"GitHub API error ({code})")

    if not files and not payload.allow_empty:
        raise HTTPException(status_code=400, detail="No supported code files found in repository")
    
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", user.id)
        row = await conn.fetchrow(
            """
            INSERT INTO repos (owner, name, default_branch, status, total_files)
            VALUES ($1, $2, $3, 'indexing', $4)
            ON CONFLICT (owner, name) DO UPDATE SET
                default_branch = EXCLUDED.default_branch,
                total_files = EXCLUDED.total_files,
                status = 'indexing'
            RETURNING id
            """,
            owner,
            name,
            branch,
            len(files),
        )
        repo_id = row["id"]

        linked = await conn.fetchval(
            "SELECT EXISTS(SELECT 1 FROM user_repos WHERE user_id = $1 AND repo_id = $2)",
            user.id,
            repo_id,
        )
        if not linked:
            count = await conn.fetchval("SELECT COUNT(*) FROM user_repos WHERE user_id = $1", user.id)
            if count >= settings.max_repos_per_user:
                raise HTTPException(status_code=403,detail=f"Repository limit reached ({settings.max_repos_per_user}/{settings.max_repos_per_user}).",)
            await conn.execute(
                "INSERT INTO user_repos (user_id, repo_id) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                user.id,
                repo_id,
            )

    repo_id_str = str(repo_id)
    current_paths = [f.path for f in files]
    await conn.execute(
        "DELETE FROM indexed_files WHERE repo_id = $1 AND NOT (file_path = ANY($2::text[]))",
        repo_id,
        current_paths,
    )
    await conn.execute(
        "DELETE FROM code_chunks WHERE repo_id = $1 AND NOT (file_path = ANY($2::text[]))",
        repo_id,
        current_paths,
    )

    existing_rows = await conn.fetch(
        "SELECT file_path, blob_sha FROM indexed_files WHERE repo_id = $1",
        repo_id,
    )
    existing_shas = {r["file_path"]: r["blob_sha"] for r in existing_rows}
    pending = [asdict(f) for f in files if existing_shas.get(f.path) != f.blob_sha]

    if not pending:
        await conn.execute(
            "UPDATE repos SET processed_files = $2, status = 'ready' WHERE id = $1",
            repo_id,
            len(files),
        )
        return IndexEnqueueResponse(
            repo_id=repo_id,
            status="ready",
            total_files=len(files),
            batches_queued=0,
            mode="already_up_to_date",
        )

    batches = [pending[i : i + BATCH_SIZE] for i in range(0, len(pending), BATCH_SIZE)]
    if is_qstash_enabled():
        for batch in batches:
            await enqueue_index_batch(
                {"repo_id": repo_id_str, "owner": owner, "name": name, "files": batch}
            )
        mode = "qstash"
    else:
        background_tasks.add_task(_run_local_batches, repo_id_str, owner, name, batches)
        mode = "local_background"

    return IndexEnqueueResponse(
        repo_id=repo_id,
        status="indexing",
        total_files=len(files),
        batches_queued=len(batches),
        mode=mode,
    )

@router.delete("/{repo_id}", status_code=204)
async def remove_repo(repo_id: UUID,user: AuthUser = Depends(get_current_user),conn: asyncpg.Connection = Depends(get_db),):
    async with conn.transaction():
        deleted = await conn.fetchval(
            "DELETE FROM user_repos WHERE user_id = $1 AND repo_id = $2 RETURNING repo_id",
            user.id,
            repo_id,
        )
        if not deleted:
            raise HTTPException(status_code=404, detail="Repository not found in your account")

        await conn.execute(
            """
            DELETE FROM repos r
            WHERE r.id = $1
              AND r.is_demo = FALSE
              AND NOT EXISTS (SELECT 1 FROM user_repos ur WHERE ur.repo_id = r.id)
            """,
            repo_id,
        )
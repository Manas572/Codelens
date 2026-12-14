from dataclasses import asdict
from uuid import UUID
import asyncpg
import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from app.db import get_db
from app.auth import get_current_user
from app.schemas.repos import IndexEnqueueResponse, IndexRepoRequest, RepoResponse
from app.services.github import fetch_repo_tree
from app.services.indexing import process_file_batch
from app.services.qstash import enqueue_index_batch, is_qstash_enabled

router = APIRouter(prefix="/api/repos", tags=["repos"], dependencies=[Depends(get_current_user)])
BATCH_SIZE = 15


async def _run_local_batches(repo_id: str, owner: str, name: str, batches: list[list[dict]]) -> None:
    for batch in batches:
        await process_file_batch(repo_id, owner, name, batch)


@router.get("", response_model=list[RepoResponse])
async def list_repos(conn: asyncpg.Connection = Depends(get_db)):
    rows = await conn.fetch(
        """
        SELECT id, owner, name, default_branch, status, total_files, processed_files, created_at
        FROM repos
        ORDER BY created_at DESC
        """
    )
    return [dict(r) for r in rows]


@router.get("/{repo_id}/status", response_model=RepoResponse)
async def get_repo_status(repo_id: UUID, conn: asyncpg.Connection = Depends(get_db)):
    row = await conn.fetchrow(
        """
        SELECT id, owner, name, default_branch, status, total_files, processed_files, created_at
        FROM repos
        WHERE id = $1
        """,
        repo_id,
    )
    if not row:
        raise HTTPException(status_code=404, detail="Repository not found")
    return dict(row)


@router.post("/index", status_code=202, response_model=IndexEnqueueResponse)
async def index_repo(
    payload: IndexRepoRequest,
    background_tasks: BackgroundTasks,
    conn: asyncpg.Connection = Depends(get_db),
):
    owner, name = payload.owner_and_name
    try:
        branch, files = await fetch_repo_tree(owner, name, payload.branch)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        raise HTTPException(status_code=404 if code == 404 else 502, detail=f"GitHub API error ({code})")
    if not files:
        raise HTTPException(status_code=400, detail="No supported code files found in repository")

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
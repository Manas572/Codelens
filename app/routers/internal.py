from fastapi import APIRouter, Depends

from app.services.indexing import process_file_batch
from app.services.qstash import verify_qstash_payload

router = APIRouter(prefix="/api/internal", tags=["internal"])


@router.post("/index-batch")
async def handle_index_batch(payload: dict = Depends(verify_qstash_payload)):
    return await process_file_batch(
        repo_id=payload["repo_id"],
        owner=payload["owner"],
        name=payload["name"],
        raw_files=payload["files"],
    )
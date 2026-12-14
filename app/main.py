from contextlib import asynccontextmanager
import asyncpg
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from app.config import settings
from app.auth import get_current_user
from app.db import AppState, close_db_pool, get_db, init_db_pool
from app.routers import internal, pr, query, repos
@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        await init_db_pool()
    except Exception as e:
        print(f"Failed to connect to database: {e}")
    yield
    await close_db_pool()


app = FastAPI(title="CodeLens API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_url],
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.api_route("/health", methods=["GET", "HEAD"])
async def health_check():
    if AppState.db_pool is None:
        raise HTTPException(status_code=503, detail="Database connection unavailable")
    return {"status": "awake", "db_connected": True}

@app.get("/api/repos", dependencies=[Depends(get_current_user)])
async def list_repos(conn: asyncpg.Connection = Depends(get_db)):
    rows = await conn.fetch(
        """
        SELECT id, owner, name, default_branch, status, total_files, processed_files, created_at
        FROM repos
        ORDER BY created_at DESC
        """
    )
    return {"repos": [dict(r) for r in rows]}

app.include_router(repos.router)
app.include_router(internal.router)
app.include_router(query.router)
app.include_router(pr.router)
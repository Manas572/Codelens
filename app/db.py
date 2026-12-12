from typing import AsyncIterator
import asyncpg
from fastapi import HTTPException
from app.config import settings

class AppState:
    db_pool: asyncpg.Pool | None = None

async def init_db_pool() -> None:
    AppState.db_pool = await asyncpg.create_pool(
        settings.database_url,
        min_size=2,
        max_size=10,
    )
    print("Database pool established successfully.")

async def close_db_pool() -> None:
    if AppState.db_pool:
        await AppState.db_pool.close()
        AppState.db_pool = None
        print("Database pool closed.")

async def get_db() -> AsyncIterator[asyncpg.Connection]:
    if AppState.db_pool is None:
        raise HTTPException(status_code=503, detail="Database not connected")

    async with AppState.db_pool.acquire() as conn:
        yield conn
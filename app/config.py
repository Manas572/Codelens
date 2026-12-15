from pydantic_settings import BaseSettings, SettingsConfigDict
from functools import lru_cache

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    database_url: str
    frontend_url: str = "http://localhost:5173"
    public_base_url: str = "http://127.0.0.1:8000"
    qstash_token: str = ""
    qstash_current_signing_key: str = ""
    qstash_next_signing_key: str = ""
    gemini_api_key: str = ""
    groq_api_key: str = ""
    github_token: str = ""
    qstash_url: str=""
    auth_url: str=""
    jwks_url: str = ""
    max_repos_per_user: int = 5


@lru_cache
def get_settings() -> Settings:
    return Settings()

settings = get_settings()
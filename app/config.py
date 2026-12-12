from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    database_url: str
    frontend_url: str = "http://localhost:5173"
    public_base_url: str = "http://127.0.0.1:8000"
    qdrant_url: str = ""
    qdrant_api_key: str = ""
    qstash_token: str = ""
    qstash_current_signing_key: str = ""
    qstash_next_signing_key: str = ""
    gemini_api_key: str = ""
    groq_api_key: str = ""
    github_token: str = ""


settings = Settings()
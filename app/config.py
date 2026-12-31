from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env", extra="ignore")

    database_url: str = "postgresql+psycopg://quickbite:quickbite@localhost:55432/quickbite"
    vercel: bool = False
    demo_access_password: SecretStr = SecretStr("")
    llm_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = "gemini-2.5-flash"
    embedding_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    embedding_api_key: SecretStr = SecretStr("")
    embedding_model: str = "gemini-embedding-001"
    policies_dir: Path = PROJECT_ROOT / "docs" / "policies"
    demo_customer_id: int = 1
    max_tool_calls: int = Field(default=5, ge=1, le=5)

    @field_validator("database_url")
    @classmethod
    def use_psycopg3(cls, value: str) -> str:
        # Managed providers usually supply a plain postgresql:// connection string.
        for prefix in ("postgresql://", "postgres://"):
            if value.startswith(prefix):
                return "postgresql+psycopg://" + value[len(prefix) :]
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()

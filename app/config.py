from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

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

    def hosted_database_url(self) -> str:
        if "database_url" not in self.model_fields_set or not self.database_url.startswith(
            "postgresql+psycopg://"
        ):
            raise ValueError("Vercel requires an explicit PostgreSQL DATABASE_URL")
        modes = parse_qs(urlsplit(self.database_url).query, keep_blank_values=True).get("sslmode")
        if modes not in (["require"], ["verify-ca"], ["verify-full"]):
            raise ValueError(
                "Hosted DATABASE_URL must use sslmode=require, verify-ca or verify-full"
            )
        return self.database_url


@lru_cache
def get_settings() -> Settings:
    return Settings()

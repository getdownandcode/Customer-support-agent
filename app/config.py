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
    local_demo_mode: bool = False
    showcase_enabled: bool = False
    # Deprecated: retained for backwards-compatible env parsing only. Never used for hosted auth.
    demo_access_password: SecretStr = SecretStr("")
    public_base_url: str = ""
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: SecretStr = SecretStr("")
    oidc_scopes: str = "openid profile email"
    oidc_timeout_seconds: float = Field(default=10.0, gt=0, le=30)
    auth_session_ttl_seconds: int = Field(default=60 * 60 * 24 * 7, ge=60, le=60 * 60 * 24 * 30)
    auth_login_state_ttl_seconds: int = Field(default=600, ge=60, le=3600)
    refund_proposal_ttl_seconds: int = Field(default=600, ge=60, le=3600)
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

    @property
    def local_demo_misconfigured(self) -> bool:
        return self.vercel and self.local_demo_mode

    @property
    def local_demo_enabled(self) -> bool:
        return self.local_demo_mode and not self.vercel

    def normalized_public_base_url(self) -> str:
        raw = self.public_base_url.strip().rstrip("/")
        if not raw:
            raise ValueError("Set PUBLIC_BASE_URL.")
        parsed = urlsplit(raw)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("PUBLIC_BASE_URL must be an absolute http(s) URL.")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("PUBLIC_BASE_URL must not include credentials, query or fragment.")
        if parsed.path not in {"", "/"}:
            raise ValueError("PUBLIC_BASE_URL must be an origin without a path.")
        if self.vercel and parsed.scheme != "https":
            raise ValueError("Hosted PUBLIC_BASE_URL must use https.")
        return f"{parsed.scheme}://{parsed.netloc}"

    def normalized_oidc_issuer(self) -> str:
        raw = self.oidc_issuer.strip()
        if not raw:
            raise ValueError("Set OIDC_ISSUER.")
        parsed = urlsplit(raw)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("OIDC_ISSUER must be an absolute http(s) URL.")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("OIDC_ISSUER must not include credentials, query or fragment.")
        if self.vercel and parsed.scheme != "https":
            raise ValueError("Hosted OIDC_ISSUER must use https.")
        return raw

    def oidc_redirect_uri(self) -> str:
        return f"{self.normalized_public_base_url()}/auth/callback"

    def oidc_config_error(self) -> str | None:
        if self.local_demo_misconfigured:
            return "LOCAL_DEMO_MODE cannot be enabled on Vercel."
        try:
            self.normalized_public_base_url()
            self.normalized_oidc_issuer()
        except ValueError as error:
            return str(error)
        if not self.oidc_client_id.strip():
            return "Set OIDC_CLIENT_ID."
        if not self.oidc_client_secret.get_secret_value().strip():
            return "Set OIDC_CLIENT_SECRET."
        scopes = self.oidc_scopes.split()
        if "openid" not in scopes:
            return "OIDC_SCOPES must include openid."
        return None

    def auth_configured(self) -> bool:
        return self.oidc_config_error() is None

    def cookie_secure(self) -> bool:
        if self.vercel:
            return True
        try:
            return self.normalized_public_base_url().startswith("https://")
        except ValueError:
            return False

    def session_cookie_name(self) -> str:
        return "__Host-qb_session" if self.cookie_secure() else "qb_session"

    def login_binding_cookie_name(self) -> str:
        return "qb_oidc_binding"


@lru_cache
def get_settings() -> Settings:
    return Settings()

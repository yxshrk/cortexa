"""Centralized env-var loading. See backend/.env.example for the full list."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Always resolve .env relative to backend/, regardless of which dir we're run from.
_BACKEND_DIR = Path(__file__).resolve().parent
_ENV_PATH = _BACKEND_DIR / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(_ENV_PATH), extra="ignore")

    # Supabase (service-role on the backend; bypasses RLS).
    # Accept either SUPABASE_SERVICE_ROLE_KEY (canonical) or SUPABASE_KEY
    # for ergonomics — but it MUST be the secret / service_role key.
    # The publishable / anon key will fail RLS-protected writes.
    supabase_url: str = Field(alias="SUPABASE_URL")
    supabase_service_role_key: str = Field(
        validation_alias=AliasChoices(
            "SUPABASE_SERVICE_ROLE_KEY",
            "SUPABASE_SECRET_KEY",
            "SUPABASE_KEY",
        ),
    )

    # External APIs (routes that need an unset key fail loudly when called)
    openai_key: str | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENAI_KEY", "OPENAI_API_KEY", "OPENAI_API"),
    )
    hyperspell_key: str | None = Field(default=None, alias="HYPERSPELL_KEY")
    # Claude writes the code fixes (services/code_agent.py). Unset falls back to
    # whatever credentials the Anthropic SDK finds, e.g. `ant auth login`.
    anthropic_api_key: str | None = Field(default=None, alias="ANTHROPIC_API_KEY")

    # Spending limits for code fixes, counted from token usage.
    max_usd_per_fix: float = Field(default=3.0, gt=0, alias="MAX_USD_PER_FIX")
    max_usd_per_user_per_day: float = Field(default=15.0, gt=0, alias="MAX_USD_PER_USER_PER_DAY")
    # Also work the fix queue inside the API process. Handy in development. Turn
    # off when `python worker.py` runs on its own, so deploys don't interrupt fixes.
    run_worker_in_api: bool = Field(default=True, alias="RUN_WORKER_IN_API")

    # GitHub App (services/github_app.py). All five or none: see github_configured.
    github_app_id: str | None = Field(default=None, alias="GITHUB_APP_ID")
    github_app_slug: str | None = Field(default=None, alias="GITHUB_APP_SLUG")
    github_client_id: str | None = Field(default=None, alias="GITHUB_CLIENT_ID")
    github_client_secret: str | None = Field(default=None, alias="GITHUB_CLIENT_SECRET")
    github_private_key: str | None = Field(
        default=None,
        alias="GITHUB_PRIVATE_KEY",
        description="PEM text; literal \\n sequences are accepted so it fits on one line.",
    )
    github_callback_url: str = Field(
        default="http://localhost:3000/github/callback", alias="GITHUB_CALLBACK_URL"
    )

    # Reserved: the Linear and Devin executors are still stubs.
    linear_token: str | None = Field(default=None, alias="LINEAR_TOKEN")
    linear_team_id: str | None = Field(default=None, alias="LINEAR_TEAM_ID")
    devin_token: str | None = Field(default=None, alias="DEVIN_TOKEN")

    # App
    env: str = Field(default="dev", alias="ENV")
    port: int = Field(default=8000, alias="PORT")
    cors_origins: str = Field(
        default="http://localhost:3000,http://localhost:3001",
        alias="CORS_ORIGINS",
    )

    @property
    def github_configured(self) -> bool:
        return all(
            (
                self.github_app_id,
                self.github_app_slug,
                self.github_client_id,
                self.github_client_secret,
                self.github_private_key,
            )
        )

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]

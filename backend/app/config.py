from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HARNESS_", env_file=REPO / ".env", extra="ignore")

    port: int = 7440
    workflows_dir: Path = REPO / "workflows"
    data_dir: Path = REPO / "data"
    models_yaml: Path = REPO / "config" / "models.yaml"
    env_file: Path = REPO / ".env"
    frontend_dist: Path = REPO / "frontend" / "dist"
    # Origins whose pages may use the owner cookie for writes and WebSockets.
    allowed_origins: list[str] = [
        "http://localhost:7440", "http://localhost:7441",
        "http://127.0.0.1:7440", "http://127.0.0.1:7441",
    ]
    # Client hosts an operator token is accepted from (never through a proxy).
    operator_hosts: list[str] = ["127.0.0.1", "::1"]
    tokens_dir: Path = Path.home() / ".config" / "harness"
    telegram_api_base: str = "https://api.telegram.org"
    claude_command: list[str] = ["claude"]
    claude_sessions_dir: Path = Path.home() / ".claude" / "sessions"
    # Where Claude Code persists conversation transcripts (projects/<dir>/<session>.jsonl).
    # A recorded session id with no transcript here is not resumable; --resume aborts on it.
    claude_projects_dir: Path = Path.home() / ".claude" / "projects"
    # Per-slug operator files (mcp.json carries the operator token): None means
    # tokens_dir / "operator", outside the repo and Read-denied to the operator.
    operator_dir: Path | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()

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
    tokens_dir: Path = Path.home() / ".config" / "harness"
    claude_command: list[str] = ["claude"]
    claude_sessions_dir: Path = Path.home() / ".claude" / "sessions"
    # Per-slug operator files (mcp.json carries the operator token): None means
    # tokens_dir / "operator", outside the repo and Read-denied to the operator.
    operator_dir: Path | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()

import logging
import re
import sys
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

REPO = Path(__file__).resolve().parents[2]
log = logging.getLogger(__name__)
# An exact https origin, or a local preview over http; never `null`, `*`, a path or credentials.
# Where the published TV page (the Cast receiver of the app ID in mobile/cast.json) is hosted.
TV_PAGE_ORIGIN = "https://teamai.antoniobruchi.dev"
TV_ORIGIN = re.compile(r"https://[a-z0-9.-]+(:\d+)?|http://(localhost|127\.0\.0\.1)(:\d+)?")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HARNESS_", env_file=REPO / ".env", extra="ignore")

    port: int = 7440
    workflows_dir: Path = REPO / "workflows"  # the shipped examples, tracked in git; read-only
    data_dir: Path = REPO / "data"
    # The user's workflows (gitignored); None means data_dir / "workflows".
    user_workflows_dir: Path | None = None
    models_yaml: Path = REPO / "config" / "models.yaml"
    local_models_yaml: Path = REPO / "config" / "local-models.yaml"  # this machine's own models; gitignored
    services_yaml: Path = REPO / "config" / "external-resources.yaml"
    local_services_yaml: Path = REPO / "config" / "local-external-resources.yaml"  # this machine's own services; gitignored
    env_file: Path | None = REPO / ".env"  # None: no settings file (a package reads none)
    frontend_dist: Path = REPO / "frontend" / "dist"
    # Origins whose pages may use the owner cookie for writes and WebSockets.
    allowed_origins: list[str] = [
        "http://localhost:7440", "http://localhost:7441",
        "http://127.0.0.1:7440", "http://127.0.0.1:7441",
    ]
    # Origins of a TV page hosted elsewhere that may call /api/tv/ cross-origin. The default is the published
    # page, so casting needs no setting. HARNESS_TV_ORIGINS replaces it (comma-separated exact origins, e.g.
    # https://tv.example.com; http only for localhost and 127.0.0.1). Anything else is dropped with a warning.
    # Set but empty: no cross-origin access.
    tv_origins: Annotated[list[str], NoDecode] = [TV_PAGE_ORIGIN]
    # Client hosts an operator token is accepted from (never through a proxy).
    operator_hosts: list[str] = ["127.0.0.1", "::1"]
    # The address a phone reaches TeamAI at (HARNESS_PUBLIC_URL, e.g. https://<machine>.<tailnet>.ts.net):
    # Connect phone's link uses it when the page was opened on this machine at localhost.
    public_url: str | None = None
    # An owner sign-in from any other device must be allowed once in Settings → Devices (spec Part 4).
    device_approval: bool = True
    # The Operator may hand the owner a shell command to run (spec Part 3). Off unless set in .env
    # (HARNESS_SHELL_HANDOFF=1); nothing on the web writes it.
    shell_handoff: bool = False
    # A package's server folders, by name -> path on its server. None on the canvas, where a server
    # folder is mounted from its local snapshot.
    package_folders: dict[str, str] | None = None
    tokens_dir: Path = Path.home() / ".config" / "harness"
    # Tickets the operators file (markdown, one per file), outside the repo.
    tickets_dir: Path = Path.home() / ".local" / "share" / "harness" / "tickets"
    routine_api_base: str = "https://api.anthropic.com"
    telegram_api_base: str = "https://api.telegram.org"
    github_api_base: str = "https://api.github.com"
    claude_sessions_dir: Path = Path.home() / ".claude" / "sessions"
    # Per-slug operator files (mcp.json carries the operator token), set up by
    # scripts/setup-operator-user.sh. None: Start refuses.
    operator_dir: Path | None = None
    # The operator runs as its own OS user through one sudo rule (scripts/setup-operator-user.sh).
    # Unset (or with operator_dir unset), Start refuses: the Operator never runs as the owner.
    operator_os_user: str | None = None
    # The agent of a workflow's Operator until one is chosen on its node; the installer sets `codex`
    # on a machine set up with Codex alone.
    default_operator_agent: Literal["claude_code", "opencode", "codex"] = "claude_code"
    operator_sudo: list[str] = ["sudo", "-n", "-H"]
    operator_claude: Path | None = None  # None: <that user's home>/.local/bin/claude
    operator_python: Path | None = None  # runs the MCP server; None: the backend's own python
    # The path that the sudo rule names; macOS has kill in /bin only.
    operator_kill: str = "/bin/kill" if sys.platform == "darwin" else "/usr/bin/kill"
    # OpenCode as the Operator: the binary in that user's home.
    operator_opencode: Path | None = None  # None: <that user's home>/.local/bin/opencode
    operator_codex: Path | None = None  # None: <that user's home>/.local/bin/codex
    codex_start_timeout_s: float = 30.0  # the whole launch: from the spawn to the thread opened
    codex_rpc_timeout_s: float = 10.0  # for each turn/start or turn/steer the server must answer
    codex_sandbox_ok: bool = True  # false where Codex's sandbox is broken: monitor mode then refuses
    # The Operator key proxy's loopback listener: 0 picks a free port at boot.
    operator_proxy_port: int = 0
    opencode_poll_s: float = 1.0
    opencode_wake_retry_s: float = 2.0  # between pushes of a wake the server refused
    opencode_start_timeout_s: float = 30.0  # for its server to answer after the spawn
    # The super-operator: one Claude Code session as the backend's own OS user (the owner).
    super_claude: Path | None = None  # None: `claude` on the backend's PATH
    reviewer_model: str | None = None  # dogs out: the reviewer's model; None: the CLI's default
    # The operator's own git repos (scripts/setup-operator-user.sh); unset, it has none.
    operator_repos: Path | None = None
    # Phone voice: a local faster-whisper worker run under its own Python.
    voice_python: Path = Path.home() / ".local/share/eyeball-voice/bin/python"
    voice_model: str = "Systran/faster-whisper-large-v3"
    voice_device: str = "cuda"
    voice_compute_type: str = "float16"
    voice_expect_language: str = "it"
    voice_fallback_language: str = "en"
    voice_timeout_s: float = 60.0
    # A separate transcribe service replaces the local worker when its URL is set.
    voice_service_url: str = ""
    voice_service_token: str = ""
    # Extra allowance for the first call after a worker start (the model loads then).
    voice_load_timeout_s: float = 180.0
    # The one slice every sandboxed run shares, with its overall cap (no swap).
    sandbox_memory_max: str = "12G"
    sandbox_tasks_max: int = 512
    sandbox_slice: str = "teamai-sandbox.slice"
    # Units with this prefix belong to the sandbox; a starting backend stops leftovers.
    sandbox_unit_prefix: str = "teamai-sbx-"

    @field_validator("data_dir")
    @classmethod
    def _absolute(cls, v: Path) -> Path:
        # Sandboxed runs start in another folder, so a relative HARNESS_DATA_DIR would point nowhere there.
        return v.resolve()

    @field_validator("tv_origins", mode="before")
    @classmethod
    def _origins(cls, v: object) -> object:
        items = v.split(",") if isinstance(v, str) else v
        if not isinstance(items, list):
            return v
        kept = []
        for item in items:
            origin = str(item).strip().rstrip("/").lower()
            if not origin:
                continue
            if TV_ORIGIN.fullmatch(origin):
                kept.append(origin)
            else:
                log.warning("HARNESS_TV_ORIGINS: %r is not an exact https origin; it is ignored", origin)
        return kept

    @field_validator("sandbox_memory_max")
    @classmethod
    def _memory_max(cls, v: str) -> str:
        if not re.fullmatch(r"\d+[MG]", v):
            raise ValueError("sandbox_memory_max must be digits and M or G, e.g. 12G")
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()

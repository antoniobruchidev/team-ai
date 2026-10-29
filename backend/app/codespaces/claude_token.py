"""The Claude token a Codespace job runs under: write-only, owner-only on disk."""

from app.config import Settings
from app.github.service import GitHubError, _clean_token
from app.tokens import _write_secret


class ClaudeTokenStore:
    def __init__(self, settings: Settings):
        self._file = settings.tokens_dir / "codespace_claude_token"

    def token(self) -> str | None:
        try:
            raw = self._file.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return None
        return _clean_token(raw) if raw.strip() else None

    def configured(self) -> bool:
        try:
            return self.token() is not None
        except GitHubError:
            return False

    def configure(self, token: str) -> None:
        _write_secret(self._file, _clean_token(token))

    def forget(self) -> None:
        self._file.unlink(missing_ok=True)

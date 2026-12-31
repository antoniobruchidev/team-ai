"""The Claude token that TeamAI 0.4.0 and older saved for Codespace builds: deleted at start, and the owner told once."""

import logging
import os
from pathlib import Path

from app.config import Settings

log = logging.getLogger(__name__)


def _token(settings: Settings) -> Path:
    return settings.tokens_dir / "codespace_claude_token"


def _marker(settings: Settings) -> Path:
    """Beside the token: two checkouts share that folder, and either may be the one that deletes it."""
    return settings.tokens_dir / "claude-token-removed"


def drop_old_token(settings: Settings) -> None:
    """The marker comes first: a stop between the two leaves the token, and the next start does both again."""
    if not os.path.lexists(_token(settings)):
        return
    try:
        _marker(settings).touch()
        _token(settings).unlink()
    except OSError as e:
        log.warning("old Claude token not deleted (%s)", type(e).__name__)


def notice_due(settings: Settings) -> bool:
    """Not while the token is still there: the notice says that it was deleted."""
    return _marker(settings).exists() and not os.path.lexists(_token(settings))


def close_notice(settings: Settings) -> None:
    _marker(settings).unlink(missing_ok=True)

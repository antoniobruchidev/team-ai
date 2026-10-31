"""Folders a Storage node may never point at, and where a managed one lives."""
from __future__ import annotations

import os
import pwd
from pathlib import Path
from typing import TYPE_CHECKING

from app.config import REPO

if TYPE_CHECKING:
    from app.config import Settings

SYSTEM_DIRS = ["/etc", "/usr", "/bin", "/boot", "/dev", "/proc", "/sys", "/var", "/root", "/run"]


def managed_dir(settings: Settings, slug: str, node_id: str) -> Path:
    return settings.data_dir / "storage" / slug / node_id


def _inside(p: Path, root: Path) -> bool:
    return p == root or root in p.parents


def refused_reason(path: Path, settings: Settings) -> str | None:
    """Why this folder may not be given to a node, or None. Works on the real path."""
    if not Path(path).is_absolute():
        return "the path must be absolute"
    p = Path(os.path.realpath(path))
    real = lambda x: Path(os.path.realpath(x))  # noqa: E731
    home = real(Path.home())
    if _inside(home, p):  # the home folder itself, or a folder holding it (this covers "/")
        return "this folder is, or contains, the home folder"
    for d in SYSTEM_DIRS:
        if _inside(p, real(d)):
            return f"{d} is a system folder"
    if _inside(p, real("/var/lib/harness")):
        return "this folder belongs to the Operator"
    tokens = real(settings.tokens_dir)
    if _inside(p, tokens) or _inside(tokens, p):
        return "this folder holds the harness tokens"
    secret = [("operator_dir", "this folder holds the Operator's files"),
              ("env_file", "this folder holds the harness settings file"),
              ("user_workflows_dir", "this folder holds the saved workflows"),
              ("tickets_dir", "this folder holds the operator tickets")]
    for field, why in secret:
        where = getattr(settings, field, None)
        if where is not None and (_inside(p, real(where)) or _inside(real(where), p)):
            return why
    data = real(settings.data_dir)
    if _inside(p, data) or _inside(data, p):
        return "this folder is the harness data folder"
    repo = real(REPO)
    if _inside(p, repo) or _inside(repo, p):
        return "this folder is, or is inside or around, the harness code"
    if settings.operator_os_user:
        try:
            op_home = real(pwd.getpwnam(settings.operator_os_user).pw_dir)
        except KeyError:
            op_home = None
        if op_home and (_inside(p, op_home) or _inside(op_home, p)):
            return "this folder belongs to the Operator"
    return None

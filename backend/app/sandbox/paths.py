"""Folders a Storage node may never point at, and where a managed one lives."""
from __future__ import annotations

import errno
import itertools
import os
import pwd
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from app.config import REPO
from app.nolinks import Folder, PathChanged, StoragePath, open_unlinked, real_path

if TYPE_CHECKING:
    from app.config import Settings

SYSTEM_DIRS = ["/etc", "/usr", "/bin", "/boot", "/dev", "/proc", "/sys", "/var", "/root", "/run"]
# On a Mac also: what the system, and programs the owner starts, are read from. /opt is Homebrew.
MAC_SYSTEM_DIRS = ["/System", "/Library", "/private", "/sbin", "/cores", "/opt", "/Applications"]
MAC_HOME_DIRS = ["Library", "Applications"]  # keychains, app data, programs that start at login
MOUNT = getattr(os, "O_PATH", os.O_RDONLY | os.O_NONBLOCK)  # a Mac has no O_PATH: there it needs the right to read


def open_mount(path: Path | str) -> int:
    """A descriptor of a real path to mount, a folder or a file, opened so that no link on the way is followed, whenever
    it was put there; only to mount it or to know it by, not to read. OSError when there is one (ELOOP), or nothing."""
    try:
        return open_unlinked(path, MOUNT | os.O_DIRECTORY)  # as a folder: this also mounts an automount
    except NotADirectoryError:
        fd = open_unlinked(path, MOUNT)  # a file, or a link itself
    if stat.S_ISLNK(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(errno.ELOOP, "there is a link on the way", str(path))
    return fd


def socket_in(folder: Folder, most: int = 20_000) -> str | None:
    """A unix socket or a named pipe in this open folder, at any depth, as a path in it, or None. A run that is given
    the folder could speak through it with the program behind it, also read-only and with no network. Looks at `most`
    files at most."""
    for path, st in itertools.islice(folder.walk(others=True), most):
        if speaks(st):
            return path
    return None


def speaks(st: os.stat_result) -> bool:
    """Whether a program may be listening behind this file."""
    return stat.S_ISSOCK(st.st_mode) or stat.S_ISFIFO(st.st_mode)


SOCKET = "it holds a socket or a pipe, {}, through which a run could reach the program behind it; use a folder without it"


def managed_dir(settings: Settings, slug: str, node_id: str) -> Path:
    return settings.data_dir / "storage" / slug / node_id


def managed_storage(settings: Settings, slug: str, node_id: str) -> StoragePath | None:
    """The managed folder of a Storage node, links of the owner resolved (it need not exist yet); None when it leads
    outside data/storage. No run can write in the folders above it. PathChanged when it cannot be told."""
    root = real_path(managed_dir(settings, slug, node_id))
    base = real_path(settings.data_dir / "storage")
    return StoragePath(root) if base in root.parents else None


def _inside(p: Path, root: Path) -> bool:
    return p == root or root in p.parents


def _install_root(exe: Path) -> Path:
    """The folder an executable is installed in: the prefix (parent of bin/) for a python in a
    pyenv, venv or system layout, else the folder holding it."""
    return exe.parent.parent if exe.parent.name == "bin" and exe.name.startswith("python") else exe.parent


def _run_or_served(settings: Settings) -> list[tuple[Path, str]]:
    """Folders the host executes from or serves: code written there would run unsandboxed or
    reach the owner's browser. Each with its own real path too, for a link."""
    found: list[tuple[Path, str]] = [(Path(sys.prefix), "this folder holds the backend's interpreter"),
                                     (Path(sys.base_prefix), "this folder holds the backend's interpreter"),
                                     (Path.home() / ".claude", "this folder holds Claude Code's files")]
    for field in ("voice_python", "operator_python", "operator_claude"):
        exe = getattr(settings, field, None)
        if exe is not None:
            why = f"this folder holds a program the harness runs ({field})"
            found += [(_install_root(Path(exe)), why), (_install_root(real_path(exe)), why)]
    for field, folder in (("frontend_dist", settings.frontend_dist), ("models_yaml", Path(settings.models_yaml).parent),
                          ("workflows_dir", settings.workflows_dir)):
        if folder is not None:
            found.append((Path(folder), f"this folder is served or read by the harness ({field})"))
    return found


def _hidden_under(p: Path, home: Path) -> bool:
    """True for a folder under `home` whose first component starts with a dot (~/.ssh, ~/.local,
    ~/.config: keys, and programs and settings the desktop runs)."""
    return home in p.parents and p.relative_to(home).parts[0].startswith(".")


def refused_reason(path: Path, settings: Settings) -> str | None:
    """Why this folder may not be given to a node, or None. Works on the real path."""
    if not Path(path).is_absolute():
        return "the path must be absolute"
    try:
        return _refused(real_path(path), settings)
    except PathChanged as exc:
        return str(exc)


def _refused(p: Path, settings: Settings) -> str | None:
    """refused_reason() of the real path `p`."""
    real = real_path
    home = real(Path.home())
    if _inside(home, p):  # the home folder itself, or a folder holding it (this covers "/")
        return "this folder is, or contains, the home folder"
    if _hidden_under(p, home):
        return "this folder is inside a hidden folder of the home folder"
    mac = sys.platform == "darwin"
    if mac and any(_inside(p, home / d) for d in MAC_HOME_DIRS):
        return "this folder holds the owner's apps or their data"
    if _inside(p, real("/tmp")):  # also read-only: a program there is spoken to, not written to
        return "/tmp is where the programs you run keep their sockets; use another folder"
    for d in [*SYSTEM_DIRS, *(MAC_SYSTEM_DIRS if mac else [])]:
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
    for where, why in _run_or_served(settings):
        if _inside(p, real(where)) or _inside(real(where), p):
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
        if op_home and _inside(p, op_home / ".claude"):  # covered by its home; named for clarity
            return "this folder holds the Operator's Claude Code files"
    return None

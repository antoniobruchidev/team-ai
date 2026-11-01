"""Content-addressed hosting of frames and clips in a public folder."""

import hashlib
import os
import re
import stat
import tempfile
from pathlib import Path

import httpx

HOSTED_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".mp4"}
MAX_AGE_S = 86400

_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*\.(?:png|jpg|jpeg|webp|mp4)")


def hosted_name(src: Path) -> str:
    suffix = src.suffix.lower()
    if suffix not in HOSTED_TYPES:
        raise ValueError(f"{src.name}: not a hostable type ({suffix or 'no suffix'})")
    return hashlib.sha256(src.read_bytes()).hexdigest() + suffix


def host(src: Path, hosted: Path, base_url: str) -> str:
    """Copy src into hosted under its content name; return its public URL.

    The source must be a regular file and not a symlink (a link could point
    at a file that should never be published); anything else raises ValueError.
    """
    try:
        mode = os.lstat(src).st_mode
    except OSError as e:
        raise ValueError(f"{src}: cannot host ({e.strerror})") from e
    if not stat.S_ISREG(mode):
        raise ValueError(f"{src}: not a regular file (symlinks are refused)")
    name = hosted_name(src)
    dest = hosted / name
    if dest.is_symlink():
        raise ValueError(f"{dest}: hosted name is a symlink")
    if dest.exists():
        os.utime(dest)
    else:
        fd, tmp = tempfile.mkstemp(dir=hosted, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(src.read_bytes())
            os.replace(tmp, dest)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    return base_url.rstrip("/") + "/" + name


def sweep(hosted: Path, now: float, max_age: float = MAX_AGE_S) -> list[str]:
    """Delete regular hosted-type files older than max_age; never follows links."""
    deleted: list[str] = []
    try:
        entries = list(os.scandir(hosted))
    except FileNotFoundError:
        return deleted
    for e in entries:
        if Path(e.name).suffix.lower() not in HOSTED_TYPES:
            continue
        try:
            st = e.stat(follow_symlinks=False)
            if not stat.S_ISREG(st.st_mode) or now - st.st_mtime <= max_age:
                continue
            os.unlink(e.path)
        except FileNotFoundError:
            continue
        deleted.append(e.name)
    return sorted(deleted)


def unhost(hosted: Path, name: str) -> bool:
    """Delete hosted/<name> if name is a plain hosted name; False otherwise."""
    if ".." in name or not _NAME.fullmatch(name):
        return False
    path = hosted / name
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return False
        os.unlink(path)
    except FileNotFoundError:
        return False
    return True


async def check_served(url: str, client: httpx.AsyncClient) -> None:
    r = await client.get(url, headers={"Range": "bytes=0-0"}, follow_redirects=False)
    if r.status_code not in (200, 206):
        raise ValueError(f"{url} did not serve: HTTP {r.status_code}")

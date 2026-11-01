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
TMP_PREFIX = ".tmp-"

_HASH_NAME = re.compile(r"[0-9a-f]{64}\.(?:png|jpg|jpeg|webp|mp4)")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*\.(?:png|jpg|jpeg|webp|mp4)")


def _suffix(src: Path) -> str:
    suffix = src.suffix.lower()
    if suffix not in HOSTED_TYPES:
        raise ValueError(f"{src.name}: not a hostable type ({suffix or 'no suffix'})")
    return suffix


def hosted_name(src: Path) -> str:
    suffix = _suffix(src)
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
    suffix = _suffix(src)
    data = src.read_bytes()
    name = hashlib.sha256(data).hexdigest() + suffix
    dest = hosted / name
    try:
        dmode = os.lstat(dest).st_mode
    except FileNotFoundError:
        dmode = None
    if dmode is None:
        fd, tmp = tempfile.mkstemp(dir=hosted, prefix=TMP_PREFIX)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.chmod(tmp, 0o644)
            os.replace(tmp, dest)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    elif stat.S_ISREG(dmode):
        os.utime(dest)
    else:
        raise ValueError(f"{dest}: hosted name is not a regular file")
    return base_url.rstrip("/") + "/" + name


def sweep(hosted: Path, now: float, max_age: float = MAX_AGE_S) -> list[str]:
    """Delete content-named files (sha256 hex + hosted type) and orphan temp files older than
    max_age; anything else in the folder is left alone. Never follows links."""
    deleted: list[str] = []
    try:
        entries = list(os.scandir(hosted))
    except FileNotFoundError:
        return deleted
    for e in entries:
        if not (_HASH_NAME.fullmatch(e.name) or e.name.startswith(TMP_PREFIX)):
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

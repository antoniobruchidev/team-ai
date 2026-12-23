"""Content-addressed hosting of frames and clips in a public folder."""

import hashlib
import os
import re
import stat
from pathlib import Path

import httpx

from app import nolinks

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
    with nolinks.open_file(src) as f:
        return hashlib.sha256(f.read()).hexdigest() + suffix


def host(src: Path, hosted: Path, base_url: str) -> str:
    """Copy src into hosted under its content name; return its public URL.

    The source must be a regular file with no symlink on the way (a link could point
    at a file that should never be published); anything else raises ValueError.
    """
    suffix = _suffix(src)
    try:
        with nolinks.open_file(src) as f:
            data = f.read()
    except OSError as e:
        raise ValueError(f"{src}: cannot host ({e.strerror}; symlinks are refused)") from e
    name = hashlib.sha256(data).hexdigest() + suffix
    with nolinks.folder(hosted) as fd:
        there = nolinks.look(name, fd)
        if there is None:
            nolinks.write_file(fd, name, data, TMP_PREFIX)
        elif stat.S_ISREG(there.st_mode):
            os.utime(name, dir_fd=fd, follow_symlinks=False)
        else:
            raise ValueError(f"{hosted / name}: hosted name is not a regular file")
    return base_url.rstrip("/") + "/" + name


def sweep(hosted: Path, now: float, max_age: float = MAX_AGE_S) -> list[str]:
    """Delete content-named files (sha256 hex + hosted type) and orphan temp files older than
    max_age; anything else in the folder is left alone. Never follows links."""
    deleted: list[str] = []
    try:
        with nolinks.folder(hosted) as fd:
            for name in os.listdir(fd):
                if not (_HASH_NAME.fullmatch(name) or name.startswith(TMP_PREFIX)):
                    continue
                st = nolinks.look(name, fd)
                if st is None or not stat.S_ISREG(st.st_mode) or now - st.st_mtime <= max_age:
                    continue
                nolinks.drop(name, fd)
                deleted.append(name)
    except FileNotFoundError:
        pass
    return sorted(deleted)


def unhost(hosted: Path, name: str) -> bool:
    """Delete hosted/<name> if name is a plain hosted name; False otherwise."""
    if ".." in name or not _NAME.fullmatch(name):
        return False
    try:
        with nolinks.folder(hosted) as fd:
            st = nolinks.look(name, fd)
            if st is None or not stat.S_ISREG(st.st_mode):
                return False
            os.unlink(name, dir_fd=fd)
    except FileNotFoundError:
        return False
    return True


async def check_served(url: str, client: httpx.AsyncClient) -> None:
    r = await client.get(url, headers={"Range": "bytes=0-0"}, follow_redirects=False)
    if r.status_code not in (200, 206):
        raise ValueError(f"{url} did not serve: HTTP {r.status_code}")

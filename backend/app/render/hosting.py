"""Content-addressed hosting of frames and clips in a public folder."""

import hashlib
import os
import re
import stat

import httpx

from app.nolinks import Folder

HOSTED_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".mp4"}
MAX_AGE_S = 86400
TMP_PREFIX = ".tmp-"

_HASH_NAME = re.compile(r"[0-9a-f]{64}\.(?:png|jpg|jpeg|webp|mp4)")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*\.(?:png|jpg|jpeg|webp|mp4)")


def _suffix(name: str) -> str:
    suffix = os.path.splitext(name)[1].lower()
    if suffix not in HOSTED_TYPES:
        raise ValueError(f"{os.path.basename(name)}: not a hostable type ({suffix or 'no suffix'})")
    return suffix


def host(folder: Folder, rel: str, hosted: Folder, base_url: str) -> str:
    """Copy the file `rel` of an open folder into the open folder `hosted` under its content name; return its
    public URL.

    The source must be a regular file with no symlink on the way (a link could point
    at a file that should never be published); anything else raises ValueError.
    """
    suffix = _suffix(rel)
    try:
        with folder.open_file(rel) as f:
            data = f.read()
    except OSError as e:
        raise ValueError(f"{rel}: cannot host ({e.strerror}; symlinks are refused)") from e
    name = hashlib.sha256(data).hexdigest() + suffix
    there = hosted.look(name)
    if there is None:
        hosted.write_file(name, data, TMP_PREFIX)
    elif stat.S_ISREG(there.st_mode):
        hosted.touch(name)
    else:
        raise ValueError(f"{name}: hosted name is not a regular file")
    return base_url.rstrip("/") + "/" + name


def sweep(hosted: Folder, now: float, max_age: float = MAX_AGE_S) -> list[str]:
    """Delete content-named files (sha256 hex + hosted type) and orphan temp files older than
    max_age; anything else in the folder is left alone. Never follows links."""
    deleted: list[str] = []
    for name in hosted.names():
        if not (_HASH_NAME.fullmatch(name) or name.startswith(TMP_PREFIX)):
            continue
        st = hosted.look(name)
        if st is None or not stat.S_ISREG(st.st_mode) or now - st.st_mtime <= max_age:
            continue
        if hosted.drop(name):
            deleted.append(name)
    return sorted(deleted)


def unhost(hosted: Folder, name: str) -> bool:
    """Delete `name` from the open folder if it is a plain hosted name; False otherwise."""
    if ".." in name or not _NAME.fullmatch(name):
        return False
    st = hosted.look(name)
    return st is not None and stat.S_ISREG(st.st_mode) and hosted.drop(name)


async def check_served(url: str, client: httpx.AsyncClient) -> None:
    r = await client.get(url, headers={"Range": "bytes=0-0"}, follow_redirects=False)
    if r.status_code not in (200, 206):
        raise ValueError(f"{url} did not serve: HTTP {r.status_code}")

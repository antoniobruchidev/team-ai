import argparse
import hmac
import os
import re
import secrets
import tempfile
from pathlib import Path
from urllib.parse import quote

from app.api.identity import Principal
from app.browser_sessions import FILE as SESSIONS_FILE, BrowserSessions
from app.config import Settings, get_settings
from app.engine.boxes import SEP as BOX_SEP

_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
BOX_PATH_MAX = 200  # a token file's name: well under the filesystem's 255


def _write_secret(path: Path, value: str) -> None:
    """A whole new file, private from its first byte, whoever could read or write one that was there."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(value)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def keep_private(tokens_dir: Path) -> None:
    """Only the owner may look in the token folder, whatever the umask was when it was made."""
    tokens_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if tokens_dir.stat().st_mode & 0o077:
        tokens_dir.chmod(0o700)


class TokenStore:
    def __init__(self, tokens_dir: Path):
        self.dir = tokens_dir
        keep_private(tokens_dir)
        self._owner_file = tokens_dir / "owner_token"
        self._remote_file = tokens_dir / "remote_token"
        self._operators = tokens_dir / "operators"
        self._boxes = tokens_dir / "boxes"
        self._super_file = tokens_dir / "super" / "token"

    def owner_token(self) -> str:
        if self._owner_file.is_file():
            token = self._owner_file.read_text().strip()
            if token:
                return token
        token = self.rotate_owner()
        self._mark_sessions()  # a new token: nothing to replace at the first start
        return token

    def _mark_sessions(self) -> None:
        if not (self.dir / SESSIONS_FILE).exists():
            _write_secret(self.dir / SESSIONS_FILE, "[]")

    def rotate_owner(self) -> str:
        token = secrets.token_hex(32)
        _write_secret(self._owner_file, token)
        return token

    def replace_old_owner_token(self) -> bool:
        """Once, at the first start after 0.5.0: until then the owner's cookie held the token, and a browser sends a
        cookie to every port of a host. The file of browser sessions, which 0.5.0 did not have, says it was done.
        Whoever makes an owner token before the first start makes that file too."""
        if (self.dir / SESSIONS_FILE).exists():
            return False
        old = self._owner_file.is_file()
        if old:
            self.rotate_owner()
        self._mark_sessions()
        return old

    def remote_token(self) -> str:
        """The owner's token for the phone; separate so it can be rotated alone."""
        if self._remote_file.is_file():
            token = self._remote_file.read_text().strip()
            if token:
                return token
        return self.rotate_remote()

    def rotate_remote(self) -> str:
        token = secrets.token_hex(32)
        _write_secret(self._remote_file, token)
        return token

    def _operator_file(self, slug: str) -> Path:
        if not _SLUG.match(slug):
            raise ValueError(f"invalid workflow slug: {slug!r}")
        return self._operators / slug

    def issue_operator(self, slug: str) -> str:
        token = secrets.token_hex(32)
        _write_secret(self._operator_file(slug), token)
        return token

    def revoke_operator(self, slug: str) -> None:
        self._operator_file(slug).unlink(missing_ok=True)

    def revoke_all_operators(self) -> None:
        """At boot: no operator session outlives the backend, so neither does its token."""
        if self._operators.is_dir():
            for f in self._operators.iterdir():
                if f.is_file():
                    f.unlink(missing_ok=True)

    def issue_super(self) -> str:
        """The super-operator's token: it opens only the super-operator's own routes."""
        token = secrets.token_hex(32)
        _write_secret(self._super_file, token)
        return token

    def revoke_super(self) -> None:
        self._super_file.unlink(missing_ok=True)

    def is_super(self, token: str | None) -> bool:
        """True for the live super-operator's token. Never a Principal: no other route knows it."""
        if not token or not self._super_file.is_file():
            return False
        return hmac.compare_digest(token.encode(), self._super_file.read_text().strip().encode())

    def _box_file(self, slug: str, box: str) -> Path:
        """`boxes/<slug>/<box>`: a box path is node ids joined by dots, so a name with a slash, a
        backslash, a NUL or an empty segment (which also rules out `..`) is refused."""
        if not _SLUG.match(slug):
            raise ValueError(f"invalid workflow slug: {slug!r}")
        if len(box) > BOX_PATH_MAX or any(c in box for c in "/\\\0") or "" in box.split(BOX_SEP):
            raise ValueError(f"invalid box path: {box!r}")
        path = self._boxes / slug / box
        if path.parent != self._boxes / slug:
            raise ValueError(f"invalid box path: {box!r}")
        return path

    def issue_box(self, slug: str, box: str) -> str:
        token = secrets.token_hex(32)
        _write_secret(self._box_file(slug, box), token)
        return token

    def revoke_box(self, slug: str, box: str) -> None:
        self._box_file(slug, box).unlink(missing_ok=True)

    def box_paths(self, slug: str) -> list[str]:
        """The boxes of this workflow that hold a token now."""
        if not _SLUG.match(slug):
            raise ValueError(f"invalid workflow slug: {slug!r}")
        folder = self._boxes / slug
        return sorted(f.name for f in folder.iterdir() if f.is_file()) if folder.is_dir() else []

    def revoke_boxes(self, slug: str) -> None:
        for box in self.box_paths(slug):
            self.revoke_box(slug, box)

    def revoke_all_boxes(self) -> None:
        """At boot, as for operators: no box agent outlives the backend."""
        if self._boxes.is_dir():
            for folder in self._boxes.iterdir():
                if folder.is_dir():
                    for f in folder.iterdir():
                        if f.is_file():
                            f.unlink(missing_ok=True)

    def resolve(self, token: str) -> Principal | None:
        if not token:
            return None
        if hmac.compare_digest(token.encode(), self.owner_token().encode()):
            return Principal(kind="owner")
        if hmac.compare_digest(token.encode(), self.remote_token().encode()):
            return Principal(kind="owner", via="remote")
        if self._operators.is_dir():
            for f in self._operators.iterdir():
                if f.is_file() and hmac.compare_digest(token.encode(), f.read_text().strip().encode()):
                    return Principal(kind="operator", slug=f.name)
        if self._boxes.is_dir():
            for folder in self._boxes.iterdir():
                if not folder.is_dir():
                    continue
                for f in folder.iterdir():
                    if f.is_file() and hmac.compare_digest(token.encode(), f.read_text().strip().encode()):
                        return Principal(kind="operator", slug=folder.name, box=f.name)
        return None


NO_BACKEND = "The backend is not running: this link will need Allow in Settings → Devices."


def _ask_backend(url: str, token: str, body: dict) -> dict:
    import httpx

    r = httpx.post(url, json=body, headers={"Authorization": f"Bearer {token}"}, timeout=5,
                   trust_env=False)  # loopback: never through a proxy from the environment
    r.raise_for_status()
    return r.json() if r.content else {}


def main(argv: list[str], settings: Settings | None = None, ask=_ask_backend) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.tokens")
    sub = parser.add_subparsers(dest="cmd", required=True)
    url = sub.add_parser("url", help="print the owner login URL")
    url.add_argument("--port", type=int, default=None)
    url.add_argument("--remote", action="store_true", help="use the phone's remote token")
    url.add_argument("--base", default=None, help="replaces http://localhost:<port>")
    url.add_argument("--workflow", default=None, help="the workflow that the owner's link opens")
    sub.add_parser("rotate-remote", help="replace the remote token; the old one stops working")
    sub.add_parser("rotate-owner", help="replace the owner token and sign out every browser")
    args = parser.parse_args(argv)
    settings = settings or get_settings()
    if args.cmd == "url":
        store = TokenStore(settings.tokens_dir)
        token = store.remote_token() if args.remote else store.owner_token()
        base = (args.base or f"http://localhost:{args.port or settings.port}").rstrip("/")
        if not args.remote:
            print(f"{base}/login?token={token}" + (f"&workflow={quote(args.workflow)}" if args.workflow else ""))
            return
        # The phone's link carries a one-time pair code from the running backend, which allows the
        # phone with no Allow step (spec Part 4). Asked over loopback, as this machine.
        try:
            link = ask(f"http://127.0.0.1:{settings.port}/api/devices/pair-code", store.owner_token(),
                       {"base": base, "typed": bool(args.base)})["url"]
        except Exception:  # noqa: BLE001 - not running, refused, or an old backend: no code
            link = None
        if link:
            print(link)
        else:
            print(f"{base}/login?token={token}")
            print(NO_BACKEND)
    elif args.cmd == "rotate-remote":
        TokenStore(settings.tokens_dir).rotate_remote()
        print("remote token rotated; sign the phone in again with: scripts/login.sh --remote --base <url>")
    elif args.cmd == "rotate-owner":
        store = TokenStore(settings.tokens_dir)
        try:  # the running backend also closes what the browsers have open
            ask(f"http://127.0.0.1:{settings.port}/api/devices/sign-out-browsers", store.owner_token(), {})
        except Exception:  # noqa: BLE001 - not running, or an old backend: it reads the files again
            store.rotate_owner()
            BrowserSessions(settings.tokens_dir).end_all()
        print("owner token replaced and every browser signed out; sign in again with: scripts/login.sh")


if __name__ == "__main__":
    import sys

    main(sys.argv[1:])

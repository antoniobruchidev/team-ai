import argparse
import hmac
import os
import re
import secrets
from pathlib import Path

from app.api.identity import Principal
from app.config import Settings, get_settings

_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _write_secret(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value)
    path.chmod(0o600)


class TokenStore:
    def __init__(self, tokens_dir: Path):
        self.dir = tokens_dir
        self._owner_file = tokens_dir / "owner_token"
        self._remote_file = tokens_dir / "remote_token"
        self._operators = tokens_dir / "operators"

    def owner_token(self) -> str:
        if self._owner_file.is_file():
            token = self._owner_file.read_text().strip()
            if token:
                return token
        token = secrets.token_hex(32)
        _write_secret(self._owner_file, token)
        return token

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
        return None


def main(argv: list[str], settings: Settings | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.tokens")
    sub = parser.add_subparsers(dest="cmd", required=True)
    url = sub.add_parser("url", help="print the owner login URL")
    url.add_argument("--port", type=int, default=None)
    url.add_argument("--remote", action="store_true", help="use the phone's remote token")
    url.add_argument("--base", default=None, help="replaces http://localhost:<port>")
    sub.add_parser("rotate-remote", help="replace the remote token; the old one stops working")
    args = parser.parse_args(argv)
    settings = settings or get_settings()
    if args.cmd == "url":
        store = TokenStore(settings.tokens_dir)
        token = store.remote_token() if args.remote else store.owner_token()
        base = (args.base or f"http://localhost:{args.port or settings.port}").rstrip("/")
        print(f"{base}/login?token={token}")
    elif args.cmd == "rotate-remote":
        TokenStore(settings.tokens_dir).rotate_remote()
        print("remote token rotated; sign the phone in again with: scripts/login.sh --remote --base <url>")


if __name__ == "__main__":
    import sys

    main(sys.argv[1:])

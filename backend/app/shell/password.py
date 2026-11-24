"""Set or clear the shell password: `python -m app.shell.password [--clear]` (or
scripts/shell-password.sh). Only the command line sets it: nothing on the web does."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from app.shell.lock import MIN_LENGTH, ShellLock


def main(argv: list[str], tokens_dir: Path | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="scripts/shell-password.sh",
        description="Set the shell password remote devices unlock Operator shell handoffs with.")
    parser.add_argument("--clear", action="store_true",
                        help="remove the password: remote devices are then refused")
    args = parser.parse_args(argv)
    if tokens_dir is None:
        from app.config import get_settings

        tokens_dir = get_settings().tokens_dir
    lock = ShellLock(tokens_dir)
    if args.clear:
        lock.clear_password()
        print("Shell password removed. Remote devices are refused shell handoffs; this machine is not.")
        return 0
    pw = getpass.getpass("New shell password: ")
    if len(pw) < MIN_LENGTH:
        print(f"Refused: the shell password must be at least {MIN_LENGTH} characters.", file=sys.stderr)
        return 1
    if getpass.getpass("Again: ") != pw:
        print("Refused: the two passwords differ.", file=sys.stderr)
        return 1
    lock.set_password(pw)
    print("Shell password set. Every unlock has ended; remote devices unlock again with the new one.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

"""Filesystem-only it2v run ledger: specs, results and attempt archives."""
import json
import math
import os
import re
import stat
import tempfile
from pathlib import Path

ID = re.compile(r"^([0-9]{3})-[a-z0-9][a-z0-9-]*$")


class LedgerError(ValueError):
    pass


def _dump(data: dict) -> str:
    return json.dumps(data, indent=2) + "\n"


def _valid(run_id) -> str:
    if not isinstance(run_id, str) or not ID.fullmatch(run_id):
        raise LedgerError(
            f"run id {run_id!r} must look like NNN-name (three digits, then lowercase letters, digits, hyphens)"
        )
    return run_id


def _spec_path(runs: Path, run_id: str) -> Path:
    return Path(runs) / f"{_valid(run_id)}.json"


def _result_path(runs: Path, run_id: str) -> Path:
    return Path(runs) / f"{_valid(run_id)}.result.json"


def _attempts_path(runs: Path, run_id: str) -> Path:
    return Path(runs) / f"{_valid(run_id)}.attempts.jsonl"


def _guard(path: Path) -> bool:
    """True when path is a regular file, False when absent; LedgerError for anything else
    (a symlink, a folder, a fifo): the ledger never reads or writes through a link."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(mode):
        raise LedgerError(f"{path.name} is not a regular file (symlinks are refused)")
    return True


def _read(path: Path) -> dict | None:
    if not _guard(path):
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError as e:
        raise LedgerError(f"{path.name} cannot be read ({e.strerror})") from e
    with os.fdopen(fd) as f:
        text = f.read()
    try:
        data = json.loads(text)
    except ValueError as e:
        raise LedgerError(f"{path.name} is not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise LedgerError(f"{path.name} does not hold a JSON object")
    return data


def _write(path: Path, text: str) -> None:
    """Write via a temp file and os.replace: a planted link is replaced, never written through."""
    _guard(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _append(path: Path, line: str) -> None:
    _guard(path)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    except OSError as e:
        raise LedgerError(f"{path.name} cannot be appended to ({e.strerror})") from e
    with os.fdopen(fd, "a") as f:
        f.write(line)


def check_id(runs: Path, run_id: str) -> None:
    m = ID.match(_valid(run_id))
    for other in sorted(Path(runs).glob(f"{m.group(1)}-*.json")):
        name = other.name[: -len(".json")]
        if name.endswith(".result") or name.endswith(".attempts"):
            continue
        if name != run_id:
            raise LedgerError(f"run number {m.group(1)} is already taken by {name!r}; {run_id!r} would clash")


def read_spec(runs: Path, run_id: str) -> dict | None:
    return _read(_spec_path(runs, run_id))


def read_result(runs: Path, run_id: str) -> dict | None:
    return _read(_result_path(runs, run_id))


def write_spec(runs: Path, spec: dict) -> Path:
    path = _spec_path(runs, spec.get("id"))
    _write(path, _dump(spec))
    return path


def write_result(runs: Path, run_id: str, fields: dict) -> Path:
    path = _result_path(runs, run_id)
    attempts = _attempts_path(runs, run_id)
    previous = _read(path)
    _guard(attempts)
    if previous is not None:
        _append(attempts, json.dumps(previous) + "\n")
    _write(path, _dump(fields))
    return path


def update_result(runs: Path, run_id: str, fields: dict) -> Path:
    path = _result_path(runs, run_id)
    merged = {**(_read(path) or {}), **fields}
    _write(path, _dump(merged))
    return path


def predecessor(runs: Path, chain_from: str, duration: int) -> dict:
    result = read_result(runs, chain_from)
    if result is None:
        raise LedgerError(f"predecessor {chain_from!r} has no result; run it first")
    if result.get("ok") is not True:
        raise LedgerError(f"predecessor {chain_from!r} is not ok (its result lacks ok: true)")
    prev = result.get("duration")
    if isinstance(prev, bool) or not isinstance(prev, (int, float)) or not math.isfinite(prev) or not 2 <= prev <= 10:
        raise LedgerError(f"predecessor {chain_from!r} duration {prev!r} is outside 2-10 seconds")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not math.isfinite(duration):
        raise LedgerError(f"duration {duration!r} must be a number of seconds")
    if duration <= prev:
        raise LedgerError(
            f"duration {duration} must be longer than predecessor {chain_from!r} ({prev} s)"
        )
    return result

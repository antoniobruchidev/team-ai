"""Filesystem-only it2v run ledger: specs, results and attempt archives, in the open folder `runs`."""
import json
import math
import re
import stat

from app.nolinks import Folder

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


def _spec_name(run_id: str) -> str:
    return f"{_valid(run_id)}.json"


def _result_name(run_id: str) -> str:
    return f"{_valid(run_id)}.result.json"


def _attempts_name(run_id: str) -> str:
    return f"{_valid(run_id)}.attempts.jsonl"


def _guard(runs: Folder, name: str) -> bool:
    """True when `name` is a regular file, False when absent; LedgerError for anything else
    (a symlink, a folder, a fifo): the ledger never reads or writes through a link."""
    there = runs.look(name)
    if there is not None and not stat.S_ISREG(there.st_mode):
        raise LedgerError(f"{name} is not a regular file (symlinks are refused)")
    return there is not None


def _read(runs: Folder, name: str) -> dict | None:
    try:
        if not _guard(runs, name):
            return None
        with runs.open_file(name) as f:
            text = f.read()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise LedgerError(f"{name} cannot be read ({e.strerror})") from e
    try:
        data = json.loads(text)
    except ValueError as e:
        raise LedgerError(f"{name} is not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise LedgerError(f"{name} does not hold a JSON object")
    return data


def _write(runs: Folder, name: str, text: str) -> None:
    """Write via a temp file and a rename: a planted link is replaced, never written through."""
    _guard(runs, name)
    runs.write_file(name, text.encode(), ".tmp-")


def _append(runs: Folder, name: str, line: str) -> None:
    _guard(runs, name)
    try:
        runs.append(name, line.encode())
    except OSError as e:
        raise LedgerError(f"{name} cannot be appended to ({e.strerror})") from e


def check_id(runs: Folder, run_id: str) -> None:
    m = ID.match(_valid(run_id))
    for other in sorted(runs.names()):
        if not (other.startswith(f"{m.group(1)}-") and other.endswith(".json")):
            continue
        name = other[: -len(".json")]
        if name.endswith(".result") or name.endswith(".attempts"):
            continue
        if name != run_id:
            raise LedgerError(f"run number {m.group(1)} is already taken by {name!r}; {run_id!r} would clash")


def read_spec(runs: Folder, run_id: str) -> dict | None:
    return _read(runs, _spec_name(run_id))


def read_result(runs: Folder, run_id: str) -> dict | None:
    return _read(runs, _result_name(run_id))


def write_spec(runs: Folder, spec: dict) -> None:
    _write(runs, _spec_name(spec.get("id")), _dump(spec))


def write_result(runs: Folder, run_id: str, fields: dict) -> None:
    name, attempts = _result_name(run_id), _attempts_name(run_id)
    previous = _read(runs, name)
    _guard(runs, attempts)
    if previous is not None:
        _append(runs, attempts, json.dumps(previous) + "\n")
    _write(runs, name, _dump(fields))


def update_result(runs: Folder, run_id: str, fields: dict) -> None:
    name = _result_name(run_id)
    _write(runs, name, _dump({**(_read(runs, name) or {}), **fields}))


def predecessor(runs: Folder, chain_from: str, duration: int) -> dict:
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

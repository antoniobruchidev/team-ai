"""Filesystem-only it2v run ledger: specs, results and attempt archives."""
import json
import re
from pathlib import Path

ID = re.compile(r"^(\d{3})-[a-z0-9][a-z0-9-]*$")


class LedgerError(ValueError):
    pass


def _dump(data: dict) -> str:
    return json.dumps(data, indent=2) + "\n"


def _spec_path(runs: Path, run_id: str) -> Path:
    return Path(runs) / f"{run_id}.json"


def _result_path(runs: Path, run_id: str) -> Path:
    return Path(runs) / f"{run_id}.result.json"


def _read(path: Path) -> dict | None:
    if not path.is_file():
        return None
    return json.loads(path.read_text())


def check_id(runs: Path, run_id: str) -> None:
    m = ID.match(run_id) if isinstance(run_id, str) else None
    if not m:
        raise LedgerError(
            f"run id {run_id!r} must look like NNN-name (three digits, then lowercase letters, digits, hyphens)"
        )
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
    path = _spec_path(runs, spec["id"])
    path.write_text(_dump(spec))
    return path


def write_result(runs: Path, run_id: str, fields: dict) -> Path:
    path = _result_path(runs, run_id)
    if path.is_file():
        previous = json.loads(path.read_text())
        with (Path(runs) / f"{run_id}.attempts.jsonl").open("a") as f:
            f.write(json.dumps(previous) + "\n")
    path.write_text(_dump(fields))
    return path


def update_result(runs: Path, run_id: str, fields: dict) -> Path:
    path = _result_path(runs, run_id)
    merged = {**(_read(path) or {}), **fields}
    path.write_text(_dump(merged))
    return path


def predecessor(runs: Path, chain_from: str, duration: int) -> dict:
    result = read_result(runs, chain_from)
    if result is None:
        raise LedgerError(f"predecessor {chain_from!r} has no result; run it first")
    if result.get("status") != "ok":
        raise LedgerError(f"predecessor {chain_from!r} is not ok (status {result.get('status')!r})")
    prev = result.get("duration")
    if not isinstance(prev, (int, float)) or not 2 <= prev <= 10:
        raise LedgerError(f"predecessor {chain_from!r} duration {prev!r} is outside 2-10 seconds")
    if duration <= prev:
        raise LedgerError(
            f"duration {duration} must be longer than predecessor {chain_from!r} ({prev} s)"
        )
    return result

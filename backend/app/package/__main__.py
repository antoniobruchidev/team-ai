"""`python -m app.package serve|runs|run`: serve a package, or read its runs."""

from __future__ import annotations

import sys

# Checked before any other import: on an older Python the engine's modules may not even import.
MIN_PYTHON = (3, 12)
PYTHON_REFUSAL = "a package needs Python 3.12 or newer"


def python_refusal(version: tuple | None = None) -> str | None:
    """Why this Python cannot run a package, or None. Standard library only."""
    version = sys.version_info if version is None else version
    return PYTHON_REFUSAL if tuple(version[:2]) < MIN_PYTHON else None


if (_why := python_refusal()) is not None:
    print(f"teamai-package: {_why} (this is {sys.version.split()[0]})", file=sys.stderr)
    sys.exit(2)

import argparse  # noqa: E402 - every import below comes after the version check
import asyncio  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import signal  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
from pathlib import Path  # noqa: E402

from app.package.engine import EngineError, missing_setup, open_engine  # noqa: E402
from app.package.home import PackageHome  # noqa: E402
from app.package.jobs import JobQueue  # noqa: E402
from app.package.outbox import heartbeat_forever  # noqa: E402
from app.package.server import _bind_all, parse_listen, serve  # noqa: E402
from app.store.runs import RunStore  # noqa: E402

RUNS_SHOWN = 50
log = logging.getLogger(__name__)


async def _serve(archive: Path, home: Path) -> int:
    try:
        engine = await open_engine(archive, home)
    except EngineError as exc:
        print(f"teamai-package: {exc}", file=sys.stderr)
        return 2
    try:
        if lines := missing_setup(engine):
            print("teamai-package: this home is missing what the package needs:", file=sys.stderr)
            for line in lines:
                print(line, file=sys.stderr)
            return 2
        try:
            for entry in engine.package.listen:
                parse_listen(entry)
        except ValueError as exc:
            print(f"teamai-package: {exc}", file=sys.stderr)
            return 2
        try:  # bound before any worker starts: a webhook that cannot listen starts no run
            sockets = _bind_all(engine.package.listen)
        except (OSError, ValueError, OverflowError) as exc:  # a port in use
            print(f"teamai-package: the webhook could not listen: {exc}", file=sys.stderr)
            return 2
        background = [asyncio.create_task(engine.outbox.run_forever(), name="package-outbox"),
                      asyncio.create_task(heartbeat_forever(engine), name="package-heartbeat")]
        jobs = JobQueue(engine, engine.package.max_runs, engine.package.max_queued)
        await jobs.start()
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        server = asyncio.create_task(serve(engine, jobs, engine.package.listen, sockets), name="package-server")
        try:
            await asyncio.wait({server, asyncio.create_task(stop.wait())}, return_when=asyncio.FIRST_COMPLETED)
            if server.done() and not stop.is_set():
                try:
                    server.result()
                except (OSError, ValueError, OverflowError) as exc:  # a port in use
                    print(f"teamai-package: the webhook could not listen: {exc}", file=sys.stderr)
                    return 2
        finally:
            server.cancel()
            await asyncio.gather(server, return_exceptions=True)
            await jobs.close()
            for task in background:
                task.cancel()
            await asyncio.gather(*background, return_exceptions=True)
        return 0
    finally:
        await engine.close()


def _error(events) -> str | None:
    """Why the run did not complete: the run's own error, else its first failed node's."""
    for e in reversed(events):
        if e.type == "run_finished" and e.payload.get("error"):
            return str(e.payload["error"])
    for e in events:
        if e.type == "node_failed":
            return f"{e.node_id}: {e.payload.get('error')}"
    return None


def _when(ts: float | None) -> str:
    return "-" if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


async def _open_store(home: Path) -> RunStore:
    db = PackageHome(home).runs_db
    if not db.is_file():
        raise EngineError(f"no runs yet: {db} does not exist")
    store = RunStore(db)
    await store.open()
    return store


async def _runs(home: Path, as_json: bool) -> int:
    store = await _open_store(home)
    try:
        rows = []
        for r in await store.list_runs(limit=RUNS_SHOWN):
            error = _error(await store.events(r.id)) or (r.stop_reason if r.status == "stopped" else None)
            rows.append({"id": r.id, "start": r.started_at, "end": r.finished_at, "status": r.status,
                         "error": error})
    finally:
        await store.close()
    if as_json:
        print(json.dumps(rows, indent=2))
    else:
        for row in rows:
            print(f"{row['id']}  {_when(row['start'])}  {_when(row['end'])}  {row['status']:<11}  {row['error'] or ''}")
    return 0


async def _run(home: Path, run_id: str) -> int:
    store = await _open_store(home)
    try:
        try:
            await store.get_run(run_id)
        except KeyError:
            print(f"teamai-package: no run {run_id}", file=sys.stderr)
            return 1
        for e in await store.events(run_id):
            print(e.model_dump_json())
    finally:
        await store.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.package")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the package")
    serve.add_argument("--archive", type=Path, required=True, help="the extracted teamai-package folder")
    serve.add_argument("--home", type=Path, required=True)
    runs = sub.add_parser("runs", help=f"the newest {RUNS_SHOWN} runs")
    runs.add_argument("--home", type=Path, required=True)
    runs.add_argument("--json", action="store_true")
    run = sub.add_parser("run", help="one run's events")
    run.add_argument("--home", type=Path, required=True)
    run.add_argument("run_id")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        if args.command == "serve":
            return asyncio.run(_serve(args.archive, args.home))
        if args.command == "runs":
            return asyncio.run(_runs(args.home, args.json))
        return asyncio.run(_run(args.home, args.run_id))
    except EngineError as exc:
        print(f"teamai-package: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

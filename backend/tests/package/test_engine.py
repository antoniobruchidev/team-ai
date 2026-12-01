import asyncio
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tarfile
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from app.engine.codegate import node_texts
from app.engine.runner import CODE_WAITS
from app.library.node import library_node_type
from app.library.spec import LibrarySpec
from app.package import jobs as jobs_mod
from app.package.__main__ import _serve as serve_command
from app.package.engine import missing_setup, open_engine
from app.package.home import PackageHome
from app.package.jobs import JobQueue, QueueFull
from app.packager.build import build_package
from app.store.secrets import SecretStore

BACKEND = Path(__file__).resolve().parents[2]
TESTS = BACKEND / "tests"
GOAL = {"id": "goal", "type": "goal", "config": {"objective": "x", "criteria": ["y"]}}
OPERATOR = {"id": "operator", "type": "operator"}
HOOK = {"id": "hook", "type": "webhook_input", "config": {}}


def _edge(i, s, sp, t, tp):
    return {"id": f"e{i}", "source": s, "source_port": sp, "target": t, "target_port": tp}


def _code(code, **config):
    return {"id": "code", "type": "python_code", "config": {"code": code, **config}}


HOOK_TO_CODE = [_edge(1, "hook", "body", "code", "input")]


@asynccontextmanager
async def engine_and_jobs(archive, home, *, max_runs=2, max_queued=20, on_failure=None):
    engine = await open_engine(archive, home)
    if on_failure is not None:
        engine.on_failure = on_failure
    jobs = JobQueue(engine, max_runs, max_queued)
    await jobs.start()
    try:
        yield engine, jobs
    finally:
        await jobs.close()
        await engine.close()


async def _until(check, timeout=30.0):
    deadline = time.monotonic() + timeout
    while True:
        value = await check()
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError("timed out")
        await asyncio.sleep(0.02)


async def _done(engine, job_id, timeout=30.0):
    async def check():
        job = await engine.run_store.package_job_get(job_id)
        return job if job["state"] == "done" else None

    return await _until(check, timeout)


def _finished_outputs(events, node_id):
    return next(e.payload["outputs"] for e in events if e.type == "node_finished" and e.node_id == node_id)


def _set_up(home, *, webhook):
    """Everything a package can miss, given."""
    h = PackageHome(home)
    h.secrets.set("LIB_SECRET", "lib-value")
    h.secrets.set("TEAMAI_HEALTH", "health-value")
    h.destinations.put("crm", "https://hooks.example.com/in", "dest-secret")
    h.hook_secrets.set(webhook, "hook-secret")
    h.provider_keys.mkdir(parents=True, exist_ok=True)
    (h.provider_keys / "anthropic").write_text("prov-key")
    h.settings_path.write_text(json.dumps({
        "teamai": {"url": "https://teamai.example.com", "instance": "box-one"},
        "agents": {"provider": "anthropic", "model": "claude-opus-5-5"},
    }))


async def test_start_refuses_and_names_every_missing_secret(client, make_package, home, monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    state = client.app.state
    version = state.library.add(
        LibrarySpec(name="pdf-tool", title="T", description="d", inputs=[{"name": "inp", "description": "i"}],
                    outputs=[{"name": "out"}], effect="read", code="out = 1", secrets=["LIB_SECRET"]),
        proposal=None, proposed_by="o", proposed_at=1, approved_by="o")
    state.registry.register_library(library_node_type(
        version, state.library_envs, state.registry, state.secrets, state.service_catalog))
    state.destinations.put("crm", "https://hooks.example.com/in", "s")
    assert client.put("/api/agent-profiles/watch", json={"actions": []}).status_code == 200
    archive = make_package("Needs All", [
        HOOK,
        {"id": "lib", "type": "lib:pdf-tool@1", "config": {}},
        {"id": "post", "type": "webhook_post", "config": {"destination": "crm"}},
        {"id": "step", "type": "agent_step", "config": {"profile": "watch", "instructions": "do"}},
        {"id": "llm", "type": "llm_call", "config": {"provider": "anthropic", "model": "claude-opus-5-5"}},
    ], [_edge(1, "hook", "body", "lib", "inp"), _edge(2, "hook", "body", "post", "body"),
        _edge(3, "hook", "body", "step", "input"), _edge(4, "hook", "body", "llm", "input")], webhook="intake")

    engine = await open_engine(archive, home)
    try:
        lines = missing_setup(engine)
    finally:
        await engine.close()
    assert len(lines) == 7, lines
    for needle in ("LIB_SECRET", "anthropic", "crm", "intake", "agents", "teamai", "TEAMAI_HEALTH"):
        assert sum(needle in line for line in lines) >= 1, (needle, lines)

    assert await serve_command(archive, home) == 2  # the sandbox is the tests' passthrough
    err = capsys.readouterr().err
    for line in lines:
        assert line in err

    _set_up(home, webhook="intake")
    engine = await open_engine(archive, home)
    try:
        assert missing_setup(engine) == []
    finally:
        await engine.close()


async def test_missing_setup_checks_the_agents_provider(client, make_package, home, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert client.put("/api/agent-profiles/watch", json={"actions": []}).status_code == 200
    archive = make_package("Agent Provider", [
        HOOK, {"id": "step", "type": "agent_step", "config": {"profile": "watch", "instructions": "do"}},
    ], [_edge(1, "hook", "body", "step", "input")], webhook="agentp")
    _set_up(home, webhook="agentp")
    h = PackageHome(home)

    async def lines_for(provider):
        settings = json.loads(h.settings_path.read_text())
        settings["agents"]["provider"] = provider
        h.settings_path.write_text(json.dumps(settings))
        engine = await open_engine(archive, home)
        try:
            return missing_setup(engine)
        finally:
            await engine.close()

    assert await lines_for("anthropic") == []  # _set_up saved its key
    assert await lines_for("nosuch") == [
        f"agents provider nosuch: not in the package's config/models.yaml, pick one that is in {h.settings_path}"]
    assert await lines_for("openai") == [f"provider key openai: write it to {h.provider_keys / 'openai'}"]


@pytest.mark.parametrize("field, value", [
    ("heartbeat_s", 29), ("heartbeat_s", 7 * 86400 + 1), ("max_runs", 0), ("max_queued", 0)])
async def test_a_setting_out_of_bounds_stops_serve(make_package, home, capsys, field, value):
    archive = make_package("Bounds", [HOOK, _code("result = 1")], HOOK_TO_CODE, webhook="bounds")
    _set_up(home, webhook="bounds")
    h = PackageHome(home)
    settings = json.loads(h.settings_path.read_text())
    h.settings_path.write_text(json.dumps({**settings, field: value}))
    assert await serve_command(archive, home) == 2
    err = capsys.readouterr().err
    assert "settings.json does not parse" in err and field in err and "Traceback" not in err


@pytest.mark.parametrize("name", ["settings.json", "secrets/secrets.json", "secrets/hook-secrets.json",
                                  "secrets/destinations.json"])
async def test_a_malformed_home_file_stops_serve_with_its_name(make_package, home, capsys, name):
    archive = make_package("Malformed", [HOOK, _code("result = 1")], HOOK_TO_CODE, webhook="malformed")
    _set_up(home, webhook="malformed")
    (home / name).write_text("{not json")
    assert await serve_command(archive, home) == 2
    err = capsys.readouterr().err
    assert f"{Path(name).name} is not valid JSON" in err and "Traceback" not in err
    (home / name).write_text("[1]" if name != "settings.json" else "{}")
    if name != "settings.json":
        assert await serve_command(archive, home) == 2
        assert f"{Path(name).name} is not a JSON object of names to" in capsys.readouterr().err


async def test_a_destination_without_url_or_secret_is_missing_setup(client, make_package, home):
    client.app.state.destinations.put("crm", "https://hooks.example.com/in", "s")
    archive = make_package("Dest", [HOOK, {"id": "post", "type": "webhook_post", "config": {"destination": "crm"}}],
                           [_edge(1, "hook", "body", "post", "body")], webhook="dest")
    _set_up(home, webhook="dest")
    h = PackageHome(home)
    for entry in ({"url": "https://hooks.example.com/in"}, {"secret": "s"}, {"url": "", "secret": "s"}):
        h.destinations.path.write_text(json.dumps({"crm": entry}))
        engine = await open_engine(archive, home)
        try:
            assert missing_setup(engine) == [f"destination crm: add its url and secret to {h.destinations.path}"]
        finally:
            await engine.close()


async def test_a_job_runs_the_frozen_workflow_with_the_body(make_package, home):
    archive = make_package("Echo", [HOOK, _code("result = inputs['input']")], HOOK_TO_CODE)
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job_id = await jobs.submit({"order": 7})
        assert job_id.startswith("j-") and len(job_id) == 14
        job = await _done(engine, job_id)
        run = await engine.run_store.get_run(job["run_id"])
        assert run.status == "completed"
        events = await engine.run_store.events(run.id)
        assert _finished_outputs(events, "code") == {"result": {"order": 7}}


async def test_unapproved_code_is_refused_even_if_edited(make_package, home):
    archive = make_package("Edited", [HOOK, _code("result = inputs['input']")], HOOK_TO_CODE)
    wf = json.loads((archive / "workflow.json").read_text())
    node = next(n for n in wf["nodes"] if n["id"] == "code")
    node["config"]["code"] = "result = 'not what was approved'"
    (archive / "workflow.json").write_text(json.dumps(wf))
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job = await _done(engine, await jobs.submit({"a": 1}))
        run = await engine.run_store.get_run(job["run_id"])
        assert run.status == "failed"
        events = await engine.run_store.events(run.id)
        failed = [e for e in events if e.type == "node_failed" and e.node_id == "code"]
        assert failed and CODE_WAITS in failed[0].payload["error"]
        assert not any(e.type == "node_finished" and e.node_id == "code" for e in events)


async def test_writes_are_approved_by_the_package(make_package, home):
    archive = make_package("Writer", [HOOK, _code("result = inputs['input']", effect="write")], HOOK_TO_CODE)
    assert json.loads((archive / "manifest.json").read_text())["writes"] == ["code"]
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job = await _done(engine, await jobs.submit({"w": 1}))
        run = await engine.run_store.get_run(job["run_id"])
        assert run.status == "completed"
        events = await engine.run_store.events(run.id)
        decided = [e for e in events if e.type == "write_approval_decided"]
        assert len(decided) == 1 and decided[0].node_id == "code"
        assert decided[0].payload["approved"] is True and decided[0].payload["via"] == "package"
        row = await engine.run_store.write_approval_get(decided[0].payload["approval_id"])
        assert row["status"] == "approved" and row["via"] == "package"
        assert row["reason"] == "approved with the package"
        assert _finished_outputs(events, "code") == {"result": {"w": 1}}


def _slow_code(flag: Path) -> str:
    return (f"import os, time\nwhile not os.path.exists({str(flag)!r}):\n    time.sleep(0.02)\n"
            "result = inputs['input']")


async def test_at_most_max_runs_at_once_and_queue_full(make_package, home, tmp_path):
    flag = tmp_path / "go"
    archive = make_package("Slow", [HOOK, _code(_slow_code(flag))], HOOK_TO_CODE)
    async with engine_and_jobs(archive, home, max_runs=2, max_queued=20) as (engine, jobs):
        store = engine.run_store
        first = [await jobs.submit({"n": i}) for i in range(2)]

        async def two_running():
            return await store.package_jobs_count("running") == 2

        await _until(two_running)
        rest = [await jobs.submit({"n": i}) for i in range(2, 22)]
        await asyncio.sleep(0.2)
        assert await store.package_jobs_count("running") == 2
        assert await store.package_jobs_count("queued") == 20
        assert len(engine.manager._live) == 2
        with pytest.raises(QueueFull):
            await jobs.submit({"n": 22})

        flag.touch()
        most = 0

        async def all_done():
            nonlocal most
            most = max(most, len(engine.manager._live))
            return await store.package_jobs_count("done") == 22

        await _until(all_done, timeout=90)
        assert most <= 2
        for job_id in first + rest:
            job = await store.package_job_get(job_id)
            assert (await store.get_run(job["run_id"])).status == "completed"


CRASH = """
import asyncio, sys
from pathlib import Path
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from sandbox_fake import PassthroughSandbox
from app.package.engine import open_engine
from app.package.jobs import JobQueue

async def main():
    engine = await open_engine(Path(sys.argv[3]), Path(sys.argv[4]), sandbox=PassthroughSandbox())
    jobs = JobQueue(engine, 1, 20)
    await jobs.start()
    first = await jobs.submit({"n": 1})
    second = await jobs.submit({"n": 2})
    while True:
        job = await engine.run_store.package_job_get(first)
        if job["state"] == "running" and job["run_id"] and engine.manager._live:
            break
        await asyncio.sleep(0.02)
    print(first, second, job["run_id"], flush=True)
    await asyncio.Event().wait()

asyncio.run(main())
"""


async def test_queued_jobs_survive_a_restart_and_running_ones_report(make_package, home, tmp_path):
    flag = tmp_path / "go"
    archive = make_package("Crash", [HOOK, _code(_slow_code(flag))], HOOK_TO_CODE)
    script = tmp_path / "scripts" / "crash.py"
    script.parent.mkdir()
    script.write_text(CRASH)
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", str(script), str(BACKEND), str(TESTS), str(archive), str(home),
        stdout=asyncio.subprocess.PIPE, start_new_session=True)
    try:
        line = await asyncio.wait_for(proc.stdout.readline(), 120)
    finally:
        os.killpg(proc.pid, signal.SIGKILL)  # the package dies mid-run, its code's process with it
        await proc.wait()
    first, second, run_id = line.decode().split()

    flag.touch()
    reported = []

    async def record(failure):
        reported.append(failure)

    async with engine_and_jobs(archive, home, on_failure=record) as (engine, jobs):
        job = await _done(engine, second)
        assert (await engine.run_store.get_run(job["run_id"])).status == "completed"
        assert (await engine.run_store.package_job_get(first))["state"] == "done"
        assert (await engine.run_store.get_run(run_id)).status == "interrupted"
        assert len(reported) == 1
        assert reported[0]["run_id"] == run_id and set(reported[0]) == {"run_id", "node", "error"}
        assert reported[0]["error"]


def _rows_for(db: Path, run_ids: set[str]) -> dict[str, int]:
    con = sqlite3.connect(db)
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        out = {}
        marks = ",".join("?" * len(run_ids))
        for table in tables:
            if table == "webhook_post_ids":
                # Not pruned with runs: it keeps its own newest ids, so a post id outlives its run and a
                # repeat of an old post is still known as one.
                continue
            cols = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            col = "run_id" if "run_id" in cols else ("id" if table == "runs" else None)
            if col is not None:
                out[table] = con.execute(f"SELECT COUNT(*) FROM {table} WHERE {col} IN ({marks})",
                                         tuple(run_ids)).fetchone()[0]
        return out
    finally:
        con.close()


async def test_runs_are_pruned_to_keep(make_package, home, monkeypatch):
    monkeypatch.setattr(jobs_mod, "RUNS_KEEP", 3)
    archive = make_package("Pruned", [HOOK, _code("result = inputs['input']", effect="write")], HOOK_TO_CODE)
    big = "x" * 6000  # over the blob threshold: the body and the result are stored as blobs
    async with engine_and_jobs(archive, home, max_runs=1) as (engine, jobs):
        store = engine.run_store
        for i in range(4):  # ended jobs that never got a run (theirs could not start), older than every run
            await store.package_job_add(f"j-norun{i:06d}", {"i": i}, time.time() - 100 + i)
            await store.package_job_set(f"j-norun{i:06d}", "done")
        run_ids = []
        for i in range(5):
            job = await _done(engine, await jobs.submit({"i": i, "big": big}))
            run_ids.append(job["run_id"])
        kept = [r.id for r in await engine.run_store.list_runs()]
        assert kept == run_ids[:1:-1]
        assert [j["run_id"] for j in await store.package_jobs("done")] == run_ids[2:]  # no job without a run is left
        db = engine.settings.data_dir / "runs.sqlite"
    gone = _rows_for(db, set(run_ids[:2]))
    assert gone and all(n == 0 for n in gone.values()), gone
    left = _rows_for(db, set(run_ids[2:]))
    for table in ("runs", "events", "blobs", "node_io", "write_approvals", "package_jobs"):
        assert left[table] > 0, table


async def test_runs_cli_lists_runs(make_package, home):
    archive = make_package("Listed", [HOOK, _code("result = inputs['input']")], HOOK_TO_CODE)
    async with engine_and_jobs(archive, home) as (engine, jobs):
        ids = []
        for i in range(2):
            ids.append((await _done(engine, await jobs.submit({"i": i})))["run_id"])

    def cli(*args):
        out = subprocess.run([sys.executable, "-m", "app.package", *args], cwd=BACKEND, capture_output=True,
                             text=True, timeout=120)
        assert out.returncode == 0, out.stderr
        return out.stdout

    rows = json.loads(cli("runs", "--home", str(home), "--json"))
    assert [r["id"] for r in rows] == ids[::-1]
    assert all(r["status"] == "completed" and r["error"] is None and r["end"] >= r["start"] for r in rows)
    text = cli("runs", "--home", str(home))
    assert ids[0] in text and "completed" in text
    events = [json.loads(line) for line in cli("run", "--home", str(home), ids[0]).splitlines()]
    assert [e["seq"] for e in events] == list(range(len(events)))
    assert events[0]["type"] == "run_started" and events[0]["run_id"] == ids[0]
    assert events[-1]["type"] == "run_finished"


NO_MAIN = """
import asyncio, sys
from pathlib import Path
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from sandbox_fake import PassthroughSandbox
from app.package.engine import open_engine

async def main():
    engine = await open_engine(Path(sys.argv[3]), Path(sys.argv[4]), sandbox=PassthroughSandbox())
    await engine.close()

asyncio.run(main())
print("app.main" in sys.modules, "app.operator.service" in sys.modules)
"""


def test_engine_never_imports_app_main(make_package, home):
    archive = make_package("Lean", [HOOK, _code("result = inputs['input']")], HOOK_TO_CODE)
    out = subprocess.run([sys.executable, "-I", "-c", NO_MAIN, str(BACKEND), str(TESTS), str(archive), str(home)],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["False", "False"]


class _Crash(BaseException):
    """The process dying: nothing in the engine catches it."""


async def test_a_crash_right_after_the_run_is_made_still_reports_it(make_package, home, monkeypatch):
    archive = make_package("Made", [HOOK, _code("result = inputs['input']")], HOOK_TO_CODE)
    made = []
    async with engine_and_jobs(archive, home) as (engine, jobs):
        create = engine.run_store.create_run

        async def create_then_crash(*a, **kw):
            record = await create(*a, **kw)
            made.append(record.id)
            raise _Crash()

        monkeypatch.setattr(engine.run_store, "create_run", create_then_crash)
        job_id = await jobs.submit({"a": 1})

        async def crashed():
            return made and (await engine.run_store.package_job_get(job_id))["run_id"] == made[0]

        await _until(crashed)
        assert (await engine.run_store.package_job_get(job_id))["state"] == "running"
    reported = []

    async def record(failure):
        reported.append(failure)

    async with engine_and_jobs(archive, home, on_failure=record) as (engine, jobs):
        assert (await engine.run_store.package_job_get(job_id))["state"] == "done"
        assert (await engine.run_store.get_run(made[0])).status == "interrupted"
    assert [f["run_id"] for f in reported] == made


async def test_a_restart_requeues_a_job_with_no_run_and_spares_ended_runs(make_package, home):
    archive = make_package("Restart", [HOOK, _code("result = inputs['input']")], HOOK_TO_CODE)
    async with engine_and_jobs(archive, home) as (engine, jobs):
        store = engine.run_store
        ended = await _done(engine, await jobs.submit({"n": 1}))
        await store.package_job_set(ended["id"], "running")  # stopped after its run ended, before "done"
        await store.package_job_add("j-000000000001", {"n": 2}, time.time())
        await store.package_job_set("j-000000000001", "running")  # stopped before its run was made
    reported = []

    async def record(failure):
        reported.append(failure)

    async with engine_and_jobs(archive, home, on_failure=record) as (engine, jobs):
        again = await _done(engine, "j-000000000001")
        run = await engine.run_store.get_run(again["run_id"])
        assert run.status == "completed"
        events = await engine.run_store.events(run.id)
        assert _finished_outputs(events, "code") == {"result": {"n": 2}}
        assert (await engine.run_store.package_job_get(ended["id"]))["state"] == "done"
        assert (await engine.run_store.get_run(ended["run_id"])).status == "completed"
    assert reported == []


async def test_shutdown_stops_runs_as_the_package(make_package, home, tmp_path):
    archive = make_package("Stopped", [HOOK, _code(_slow_code(tmp_path / "never"))], HOOK_TO_CODE)
    async with engine_and_jobs(archive, home) as (engine, jobs):
        job_id = await jobs.submit({"n": 1})

        async def live():
            return engine.manager._live

        await _until(live)
        await engine.manager.shutdown()
        run = await engine.run_store.get_run((await engine.run_store.package_job_get(job_id))["run_id"])
        assert run.status == "stopped" and run.stop_reason == "the package shut down"


SERVE = """
import sys
from pathlib import Path
sys.path[:0] = [sys.argv[1], sys.argv[2]]
import app.sandbox
from sandbox_fake import PassthroughSandbox

async def start(settings):
    return PassthroughSandbox()

app.sandbox.start_sandbox = start
from app.package.__main__ import main
sys.exit(main(["serve", "--archive", sys.argv[3], "--home", sys.argv[4]]))
"""


def _job_row(db: Path, job_id: str):
    con = sqlite3.connect(db)
    try:
        row = con.execute("SELECT j.state, j.run_id, r.status FROM package_jobs j LEFT JOIN runs r ON r.id = j.run_id"
                          " WHERE j.id = ?", (job_id,)).fetchone()
        return row
    finally:
        con.close()


async def test_a_graceful_stop_requeues_the_running_job(make_package, home, tmp_path):
    flag = tmp_path / "go"
    archive = make_package("Graceful", [HOOK, _code(_slow_code(flag))], HOOK_TO_CODE, webhook="graceful")
    _set_up(home, webhook="graceful")
    h = PackageHome(home)
    settings = json.loads(h.settings_path.read_text())
    settings["listen"] = ["127.0.0.1:0"]
    settings["teamai"]["url"] = "http://127.0.0.1:9"  # nothing listens: heartbeats wait in the outbox
    h.settings_path.write_text(json.dumps(settings))
    engine = await open_engine(archive, home)  # the job was accepted before the stop: its 202 was sent
    try:
        await engine.run_store.package_job_add("j-000000000042", {"n": 42}, time.time(), "p-graceful")
    finally:
        await engine.close()
    script = tmp_path / "scripts" / "serve.py"
    script.parent.mkdir()
    script.write_text(SERVE)
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", str(script), str(BACKEND), str(TESTS), str(archive), str(home),
        stderr=asyncio.subprocess.PIPE, start_new_session=True)
    try:
        deadline = time.monotonic() + 120
        while (row := _job_row(h.runs_db, "j-000000000042"))[2] != "running":
            assert time.monotonic() < deadline and proc.returncode is None, row
            await asyncio.sleep(0.05)
        old_run = row[1]
        await asyncio.sleep(0.3)  # the code is under way
        proc.send_signal(signal.SIGTERM)
        _, err = await asyncio.wait_for(proc.communicate(), 60)
    finally:
        if proc.returncode is None:
            os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
    assert proc.returncode == 0, err.decode()
    assert _job_row(h.runs_db, "j-000000000042") == ("running", old_run, "stopped")

    flag.touch()
    reported = []

    async def record(failure):
        reported.append(failure)

    async with engine_and_jobs(archive, home, on_failure=record) as (engine, jobs):
        job = await _done(engine, "j-000000000042")
        assert job["run_id"] != old_run
        run = await engine.run_store.get_run(job["run_id"])
        assert run.status == "completed"
        assert _finished_outputs(await engine.run_store.events(run.id), "code") == {"result": {"n": 42}}
        assert await engine.run_store.package_post_id_get("p-graceful") == "j-000000000042"
        old = await engine.run_store.get_run(old_run)
        assert old.status == "stopped" and old.stop_reason == "the package shut down"
    assert reported == []


async def test_a_bind_failure_starts_no_run(make_package, home, capsys):
    import socket
    archive = make_package("Busy", [HOOK, _code("result = inputs['input']")], HOOK_TO_CODE, webhook="busy")
    _set_up(home, webhook="busy")
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen()
    try:
        h = PackageHome(home)
        settings = json.loads(h.settings_path.read_text())
        settings["listen"] = [f"127.0.0.1:{busy.getsockname()[1]}"]
        h.settings_path.write_text(json.dumps(settings))
        engine = await open_engine(archive, home)
        try:
            await engine.run_store.package_job_add("j-000000000007", {"n": 7}, time.time())
        finally:
            await engine.close()
        assert await serve_command(archive, home) == 2
    finally:
        busy.close()
    assert "the webhook could not listen" in capsys.readouterr().err
    engine = await open_engine(archive, home)
    try:
        job = await engine.run_store.package_job_get("j-000000000007")
        assert job["state"] == "queued" and job["run_id"] is None
        assert await engine.run_store.list_runs() == []
    finally:
        await engine.close()


async def test_the_third_graceful_stop_reports_instead_of_requeueing(make_package, home, tmp_path):
    archive = make_package("Thrice", [HOOK, _code(_slow_code(tmp_path / "never"))], HOOK_TO_CODE)
    reported = []

    async def record(failure):
        reported.append(failure)

    runs = []
    for stop in range(3):
        async with engine_and_jobs(archive, home, on_failure=record) as (engine, jobs):
            if stop == 0:
                await jobs.submit({"n": 1})
            [job] = await engine.run_store.package_jobs("queued") or await engine.run_store.package_jobs("running")

            async def has_run():
                row = await engine.run_store.package_job_get(job["id"])
                return row["run_id"] and engine.manager._live and row

            row = await _until(has_run)
            assert row["requeues"] == stop
            runs.append(row["run_id"])
            await jobs.close()  # as _serve does on SIGTERM: workers first, then the runs
            await engine.manager.shutdown()
    assert len(set(runs)) == 3 and reported == []
    async with engine_and_jobs(archive, home, on_failure=record) as (engine, jobs):
        row = await engine.run_store.package_job_get(job["id"])
        assert row["state"] == "done" and row["run_id"] == runs[-1] and row["requeues"] == 2
        assert await engine.run_store.package_jobs("queued") == []
    assert reported == [{"run_id": runs[-1], "node": None,
                         "error": "the package was stopped 3 times while this job ran"}]


def test_an_old_jobs_table_gains_requeues(tmp_path):
    db = tmp_path / "runs.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE package_jobs (id TEXT PRIMARY KEY, body TEXT NOT NULL, received_at REAL NOT NULL,"
                " state TEXT NOT NULL DEFAULT 'queued', run_id TEXT)")
    con.execute("INSERT INTO package_jobs (id, body, received_at) VALUES ('j-1', '{}', 1)")
    con.commit()
    con.close()

    async def check():
        store = jobs_mod.PackageRunStore(db)
        await store.open()
        try:
            return await store.package_job_get("j-1")
        finally:
            await store.close()

    assert asyncio.run(check())["requeues"] == 0


def test_two_homes_get_their_own_sandbox_names(tmp_path):
    from app.package.engine import package_settings, sandbox_names
    from app.package.home import PackageSettings

    a, b = PackageHome(tmp_path / "a"), PackageHome(tmp_path / "b")
    names = {sandbox_names("intake-flow", a), sandbox_names("intake-flow", b), sandbox_names("other", a)}
    assert len(names) == 3
    slices, prefixes = {n[0] for n in names}, {n[1] for n in names}
    assert len(slices) == 3 and len(prefixes) == 3
    for slice_name, prefix in names:
        assert prefix.startswith("teamai-pkg-sbx-") and not prefix.startswith("teamai-sbx-")
        assert slice_name.endswith(".slice") and slice_name.count("-") == 2  # the slug adds no parent slice
        assert not any(p != prefix and p.startswith(prefix) for p in prefixes)
    assert sandbox_names("intake-flow", a) == sandbox_names("intake-flow", PackageHome(tmp_path / "a"))
    settings = package_settings(tmp_path / "archive", a, PackageSettings(), "intake-flow")
    assert (settings.sandbox_slice, settings.sandbox_unit_prefix) == sandbox_names("intake-flow", a)


def test_the_python_check_comes_before_any_engine_import(tmp_path):
    from app.package.__main__ import PYTHON_REFUSAL, python_refusal

    assert python_refusal((3, 11, 9)) == PYTHON_REFUSAL
    assert python_refusal((3, 12, 0)) is None and python_refusal((4, 0)) is None
    script = (
        "import runpy, sys\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "sys.version_info = (3, 11, 9, 'final', 0)\n"
        "sys.argv = ['app.package', 'runs', '--home', sys.argv[2]]\n"
        "try:\n"
        "    runpy.run_module('app.package', run_name='__main__', alter_sys=True)\n"
        "except SystemExit as exc:\n"
        "    print(exc.code, 'app.engine' in sys.modules, 'app.package.engine' in sys.modules)\n"
    )
    out = subprocess.run([sys.executable, "-I", "-c", script, str(BACKEND), str(tmp_path / "home")],
                         capture_output=True, text=True, timeout=60)
    assert out.stdout.split() == ["2", "False", "False"], out.stderr
    assert PYTHON_REFUSAL in out.stderr

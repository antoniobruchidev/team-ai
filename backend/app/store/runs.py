import asyncio
import contextlib
import functools
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Iterable, Literal

import aiosqlite
from pydantic import BaseModel

from app.agents.profiles import Profile
from app.engine.events import RunEvent
from app.engine.graph import Workflow
from app.webhooks import WEBHOOK_LOG_KEEP, WEBHOOK_POST_IDS_KEEP

RunStatus = Literal["running", "waiting", "paused", "serving", "completed", "failed", "stopped", "interrupted"]

REVIEW_STATES = ("waiting", "reviewing", "approved", "rejected", "passed", "returned", "owner")
PACKAGE_POST_IDS_KEEP = 1000  # post ids a package remembers
PACKAGE_HEALTH_IDS_KEEP = 1000  # health post ids TeamAI remembers per package instance
BLOB_THRESHOLD = 4096
PREVIEW_CHARS = 200
LAST_RUN_LOGS = 500
AGENTS = ("claude_code", "opencode", "codex")
_TERMINAL = ("completed", "failed", "stopped", "interrupted")
_LIVE = ("running", "waiting", "paused", "serving")
SUPER_KEEP = 500  # messages from Operators to the super-operator kept, newest first out last
# Every table with a run_id column: what pruning a run deletes with it (`runs` itself goes last).
_RUN_TABLES = ("events", "blobs", "node_io", "wake_queue", "telegram_messages", "escalations",
               "write_approvals", "budget_pings", "pods", "node_tests", "webhook_posts", "package_jobs")
# Not webhook_post_ids: it keeps its own newest WEBHOOK_POST_IDS_KEEP, so a post id outlives its run and a
# repeated post stays a duplicate.
# Nor package_post_ids: not run-keyed, it keeps its own newest PACKAGE_POST_IDS_KEEP.
# Nor package_health_ids: its run_id is a package's, and it keeps its own newest PACKAGE_HEALTH_IDS_KEEP.
# Every table with a workflow_slug column: what a rename moves.
_SLUG_TABLES = ("runs", "memory", "workflow_settings", "operator_sessions", "wake_queue",
                "telegram_messages", "escalations", "write_approvals", "proposals", "pods", "node_tests",
                "super_messages", "incidents", "reviews")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, workflow_slug TEXT NOT NULL, parent_run_id TEXT,
    status TEXT NOT NULL, started_at REAL NOT NULL, finished_at REAL,
    goal_result TEXT, cost REAL NOT NULL DEFAULT 0, kind TEXT NOT NULL DEFAULT 'run',
    tokens_in INTEGER NOT NULL DEFAULT 0, tokens_out INTEGER NOT NULL DEFAULT 0,
    workflow_snapshot TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_slug ON runs(workflow_slug, started_at);
CREATE TABLE IF NOT EXISTS events (
    run_id TEXT NOT NULL, seq INTEGER NOT NULL, ts REAL NOT NULL, type TEXT NOT NULL,
    node_id TEXT, iteration INTEGER, payload_json TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);
CREATE INDEX IF NOT EXISTS events_type_node ON events(run_id, type, node_id);
CREATE TABLE IF NOT EXISTS blobs (
    id TEXT PRIMARY KEY, run_id TEXT NOT NULL, node_id TEXT NOT NULL,
    iteration INTEGER NOT NULL, port TEXT NOT NULL, content TEXT NOT NULL, size INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS node_io (
    run_id TEXT NOT NULL, node_id TEXT NOT NULL, iteration INTEGER NOT NULL,
    inputs_json TEXT, outputs_json TEXT, status TEXT, error TEXT,
    started_at REAL, finished_at REAL, usage_json TEXT,
    PRIMARY KEY (run_id, node_id, iteration)
);
CREATE TABLE IF NOT EXISTS memory (
    workflow_slug TEXT NOT NULL, key TEXT NOT NULL, value_json TEXT NOT NULL,
    PRIMARY KEY (workflow_slug, key)
);
CREATE TABLE IF NOT EXISTS workflow_settings (
    workflow_slug TEXT PRIMARY KEY,
    operator_mode TEXT NOT NULL DEFAULT 'edit',
    wake_on_run_end INTEGER NOT NULL DEFAULT 1,
    operator_agent TEXT NOT NULL DEFAULT 'claude_code',
    operator_model TEXT NOT NULL DEFAULT '',
    operator_cap_usd REAL DEFAULT 5.0,
    notify_phone INTEGER NOT NULL DEFAULT 0,
    updated_at REAL, updated_by TEXT
);
CREATE TABLE IF NOT EXISTS push_tokens (
    token TEXT PRIMARY KEY, device TEXT, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS operator_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL, pid INTEGER,
    session_id TEXT, mode TEXT NOT NULL, started_at REAL NOT NULL, stopped_at REAL,
    started_by TEXT, resumable INTEGER NOT NULL DEFAULT 0, os_user TEXT,
    agent TEXT NOT NULL DEFAULT 'claude_code', server_pid INTEGER, server_start INTEGER
);
CREATE TABLE IF NOT EXISTS wake_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL, run_id TEXT NOT NULL,
    port TEXT NOT NULL, iteration INTEGER, value_json TEXT, created REAL NOT NULL,
    delivered REAL, closed REAL, closed_by TEXT
);
CREATE INDEX IF NOT EXISTS wake_queue_open ON wake_queue(workflow_slug, closed);
CREATE TABLE IF NOT EXISTS super_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL, text TEXT NOT NULL,
    created REAL NOT NULL, delivered REAL, kind TEXT NOT NULL DEFAULT 'operator'
);
CREATE TABLE IF NOT EXISTS telegram_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, direction TEXT NOT NULL, text TEXT NOT NULL,
    tg_message_id INTEGER, chat_id INTEGER, reply_to_tg INTEGER,
    workflow_slug TEXT, escalation_id INTEGER, run_id TEXT, created REAL NOT NULL, relayed_at REAL
);
CREATE TABLE IF NOT EXISTS approved_code (
    hash TEXT PRIMARY KEY, approved_at REAL NOT NULL, via TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS code_seen (hash TEXT PRIMARY KEY, seen_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS workflow_folders (
    workflow_slug TEXT NOT NULL, written TEXT NOT NULL, real TEXT NOT NULL, access TEXT NOT NULL,
    PRIMARY KEY (workflow_slug, written, real, access)
);
CREATE TABLE IF NOT EXISTS telegram_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS escalations (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL, run_id TEXT,
    text TEXT NOT NULL, created REAL NOT NULL, next_send REAL NOT NULL, interval_s REAL NOT NULL,
    cap_s REAL NOT NULL, sends INTEGER NOT NULL DEFAULT 0, acked_at REAL, acked_via TEXT,
    last_error TEXT, kind TEXT NOT NULL DEFAULT 'page', ref INTEGER, held INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, ref INTEGER NOT NULL, workflow_slug TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'waiting', verdict TEXT, reasons TEXT, flags TEXT, note TEXT, model TEXT,
    cost REAL NOT NULL DEFAULT 0, created REAL NOT NULL, decided REAL, own_pass INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS library_runs (type TEXT PRIMARY KEY, last_ran REAL NOT NULL);
CREATE TABLE IF NOT EXISTS write_approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, workflow_slug TEXT NOT NULL,
    node_id TEXT NOT NULL, iteration INTEGER, inputs TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending', reason TEXT, created REAL NOT NULL,
    decided_at REAL, via TEXT
);
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL, kind TEXT NOT NULL,
    body TEXT NOT NULL, code TEXT, status TEXT NOT NULL DEFAULT 'pending', reason TEXT, error TEXT,
    created REAL NOT NULL, decided_at REAL, via TEXT, result TEXT
);
CREATE TABLE IF NOT EXISTS budget_pings (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, workflow_slug TEXT NOT NULL,
    budget_usd REAL NOT NULL, status TEXT NOT NULL DEFAULT 'open', via TEXT,
    created REAL NOT NULL, answered REAL
);
CREATE TABLE IF NOT EXISTS agent_profiles (
    name TEXT PRIMARY KEY, actions TEXT NOT NULL, updated REAL NOT NULL,
    tools TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS pods (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, workflow_slug TEXT NOT NULL,
    node_id TEXT NOT NULL, iteration INTEGER, service TEXT NOT NULL, provider TEXT NOT NULL,
    pod_id TEXT, status TEXT NOT NULL, rate REAL, started_at REAL, stopped_at REAL,
    counted REAL NOT NULL DEFAULT 0, billed REAL, settled INTEGER NOT NULL DEFAULT 0,
    stop_failing_since REAL, paged INTEGER NOT NULL DEFAULT 0, last_error TEXT,
    bill_amount REAL, bill_read_at REAL
);
CREATE INDEX IF NOT EXISTS pods_run ON pods (run_id);
CREATE TABLE IF NOT EXISTS node_tests (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL, body TEXT NOT NULL, spec_hash TEXT,
    status TEXT NOT NULL, run_id TEXT, outputs TEXT, checks TEXT, reached TEXT, log TEXT, error TEXT,
    cost REAL NOT NULL DEFAULT 0, created REAL NOT NULL, decided_at REAL, via TEXT, finished_at REAL,
    granted TEXT, written TEXT
);
CREATE INDEX IF NOT EXISTS node_tests_slug ON node_tests (workflow_slug, id);
CREATE INDEX IF NOT EXISTS node_tests_status ON node_tests (status, id);
CREATE TABLE IF NOT EXISTS webhooks (
    name TEXT PRIMARY KEY, slug TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS webhook_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, at REAL NOT NULL, status INTEGER NOT NULL,
    outcome TEXT NOT NULL, run_id TEXT, count INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS webhook_posts_name ON webhook_posts (name, id);
CREATE TABLE IF NOT EXISTS webhook_post_ids(
    name TEXT, post_id TEXT, run_id TEXT, at REAL, PRIMARY KEY(name, post_id)
);
CREATE TABLE IF NOT EXISTS signed_posts (
    name TEXT NOT NULL, signature TEXT NOT NULL, expires REAL NOT NULL, PRIMARY KEY(name, signature)
);
CREATE TABLE IF NOT EXISTS packages (
    slug TEXT NOT NULL, version INTEGER NOT NULL, revision INTEGER NOT NULL, built_at REAL NOT NULL,
    size INTEGER NOT NULL, manifest TEXT NOT NULL, PRIMARY KEY(slug, version)
);
CREATE TABLE IF NOT EXISTS package_jobs (
    id TEXT PRIMARY KEY, body TEXT NOT NULL, received_at REAL NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued', run_id TEXT, requeues INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS package_jobs_state ON package_jobs (state, received_at);
CREATE TABLE IF NOT EXISTS package_post_ids (
    post_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS package_instances (
    name TEXT PRIMARY KEY, slug TEXT NOT NULL, version INTEGER NOT NULL, interval_s REAL NOT NULL,
    created_at REAL NOT NULL, last_beat_at REAL, last_ok_at REAL, state TEXT NOT NULL DEFAULT 'ok',
    incident_at REAL, incident_event_at REAL, failures INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS package_health_ids (
    name TEXT NOT NULL, id TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY(name, id)
);
CREATE TABLE IF NOT EXISTS deploy_servers (
    name TEXT PRIMARY KEY, address TEXT NOT NULL, port INTEGER NOT NULL, state TEXT NOT NULL DEFAULT 'new',
    host_key TEXT, fingerprint TEXT, teamai_url TEXT, helper INTEGER, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS deploy_server_services (
    server TEXT NOT NULL, id TEXT NOT NULL, address TEXT, takes_key INTEGER NOT NULL DEFAULT 0,
    absent INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(server, id)
);
CREATE TABLE IF NOT EXISTS deploy_server_folders (
    server TEXT NOT NULL, name TEXT NOT NULL, path TEXT NOT NULL, PRIMARY KEY(server, name)
);
CREATE TABLE IF NOT EXISTS deployments (
    server TEXT NOT NULL, slug TEXT NOT NULL, version INTEGER NOT NULL, previous INTEGER, port INTEGER,
    listen_tailnet INTEGER NOT NULL DEFAULT 0, instance TEXT, agents TEXT, state TEXT NOT NULL,
    step TEXT, error TEXT, log TEXT NOT NULL DEFAULT '[]', updated_at REAL NOT NULL, healthy_version INTEGER,
    local_keys TEXT NOT NULL DEFAULT '[]', PRIMARY KEY(server, slug)
);
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'open',
    attempts INTEGER NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0,
    fix_pending INTEGER NOT NULL DEFAULT 0, armed INTEGER NOT NULL DEFAULT 0, opened REAL NOT NULL, closed REAL, closed_by TEXT, reason TEXT,
    run_id TEXT
);
CREATE TABLE IF NOT EXISTS incident_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, incident_id INTEGER NOT NULL, at REAL NOT NULL, kind TEXT NOT NULL,
    text TEXT NOT NULL, run_id TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS incidents_live ON incidents(workflow_slug) WHERE state IN ('open','handed');
CREATE INDEX IF NOT EXISTS incident_notes_inc ON incident_notes(incident_id);
CREATE TABLE IF NOT EXISTS outbox_state (key TEXT PRIMARY KEY, value REAL NOT NULL);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, destination TEXT NOT NULL, post_id TEXT NOT NULL,
    body TEXT NOT NULL, created_at REAL NOT NULL, next_at REAL NOT NULL, tries INTEGER NOT NULL DEFAULT 0,
    last_error TEXT
);
"""


INTERRUPTED = "TeamAI stopped during the operation"
INTERRUPTED_SERVICE = INTERRUPTED + ": stop or start it again"  # a stop or start: starting it again is safe
INTERRUPTED_PUSH = INTERRUPTED + " (a settings push): start it again"  # on the version that ran


class RunRecord(BaseModel):
    id: str
    workflow_slug: str
    parent_run_id: str | None
    status: RunStatus
    started_at: float
    finished_at: float | None
    goal_result: Any = None
    cost: float = 0
    tokens_in: int = 0
    tokens_out: int = 0
    workflow_snapshot: dict
    stop_reason: str | None = None  # why a stopped run was stopped
    kind: str = "run"  # "test" for the run of a node test
    # The boxes the run unpacked: box id -> {"inputs": {input: [[node, port], ...]},
    # "outputs": {output: [node, port]}}, in the snapshot's (unpacked) ids.
    boxes: dict[str, dict] = {}


def deref(value: Any) -> bool:
    """True when value is a blob reference dict."""
    return isinstance(value, dict) and "$blob" in value


def _loads(text: str | None) -> Any:
    return None if text is None else json.loads(text)


def _record(row: aiosqlite.Row) -> RunRecord:
    return RunRecord(
        id=row["id"],
        workflow_slug=row["workflow_slug"],
        parent_run_id=row["parent_run_id"],
        status=row["status"],
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        goal_result=_loads(row["goal_result"]),
        cost=row["cost"],
        tokens_in=row["tokens_in"],
        tokens_out=row["tokens_out"],
        workflow_snapshot=json.loads(row["workflow_snapshot"]),
        stop_reason=row["stop_reason"],
        kind=row["kind"],
        boxes=_loads(row["boxes"]) or {},
    )


def _serialized(fn):
    """One statement-plus-commit at a time: a shared aiosqlite connection cannot commit
    while another coroutine's cursor is still open."""

    @functools.wraps(fn)
    async def wrapper(self, *args, **kwargs):
        async with self._lock:
            return await fn(self, *args, **kwargs)

    return wrapper


class RunStore:
    def __init__(self, path: Path, default_agent: str = "claude_code"):
        self.path = Path(path)
        # The agent of a workflow whose Operator agent nobody chose (HARNESS_DEFAULT_OPERATOR_AGENT).
        self.default_agent = default_agent
        self._db: aiosqlite.Connection | None = None
        self._lock = asyncio.Lock()

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("RunStore is not open")
        return self._db

    async def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # The owner's messages and ids are in it. SQLite gives its -wal and -shm files the mode of this one.
        os.close(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600))
        for file in (self.path, *(self.path.with_name(self.path.name + end) for end in ("-wal", "-shm"))):
            with contextlib.suppress(FileNotFoundError):
                file.chmod(0o600)
        self._db = await aiosqlite.connect(self.path)
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA journal_mode=WAL")
        await self._db.executescript(_SCHEMA)
        await self._migrate()
        await self._db.commit()

    async def _migrate(self) -> None:
        """Columns added after the first release, for databases created before them."""
        async with self._db.execute("PRAGMA table_info(runs)") as cur:
            have = {row["name"] for row in await cur.fetchall()}
        if "stop_reason" not in have:
            await self._db.execute("ALTER TABLE runs ADD COLUMN stop_reason TEXT")
        if "kind" not in have:
            await self._db.execute("ALTER TABLE runs ADD COLUMN kind TEXT NOT NULL DEFAULT 'run'")
        if "boxes" not in have:
            await self._db.execute("ALTER TABLE runs ADD COLUMN boxes TEXT")
        async with self._db.execute("PRAGMA table_info(operator_sessions)") as cur:
            have = {row["name"] for row in await cur.fetchall()}
        for column, ddl in (("resumable", "INTEGER NOT NULL DEFAULT 0"), ("os_user", "TEXT"),
                            ("agent", "TEXT NOT NULL DEFAULT 'claude_code'"),
                            ("server_pid", "INTEGER"), ("server_start", "INTEGER")):
            if column not in have:
                await self._db.execute(f"ALTER TABLE operator_sessions ADD COLUMN {column} {ddl}")
        async with self._db.execute("PRAGMA table_info(workflow_settings)") as cur:
            have = {row["name"] for row in await cur.fetchall()}
        for column, ddl in (("operator_agent", "TEXT NOT NULL DEFAULT 'claude_code'"),
                            ("operator_model", "TEXT NOT NULL DEFAULT ''"),
                            ("operator_cap_usd", "REAL DEFAULT 5.0"),
                            ("budget_usd", "REAL"), ("ceiling_usd", "REAL"),
                            ("notify_phone", "INTEGER NOT NULL DEFAULT 0")):
            if column not in have:
                await self._db.execute(f"ALTER TABLE workflow_settings ADD COLUMN {column} {ddl}")
        async with self._db.execute("PRAGMA table_info(escalations)") as cur:
            have = {row["name"] for row in await cur.fetchall()}
        for column, ddl in (("kind", "TEXT NOT NULL DEFAULT 'page'"), ("ref", "INTEGER"),
                            ("held", "INTEGER NOT NULL DEFAULT 0")):
            if column not in have:
                await self._db.execute(f"ALTER TABLE escalations ADD COLUMN {column} {ddl}")
        async with self._db.execute("PRAGMA table_info(telegram_messages)") as cur:
            have = {row["name"] for row in await cur.fetchall()}
        if "relayed_at" not in have:  # when the message answered a Human input: it does so once
            await self._db.execute("ALTER TABLE telegram_messages ADD COLUMN relayed_at REAL")
        async with self._db.execute("PRAGMA table_info(pods)") as cur:
            have = {row["name"] for row in await cur.fetchall()}
        for column, ddl in (("bill_amount", "REAL"), ("bill_read_at", "REAL")):
            if column not in have:
                await self._db.execute(f"ALTER TABLE pods ADD COLUMN {column} {ddl}")
        async with self._db.execute("PRAGMA table_info(package_instances)") as cur:
            have = {row["name"] for row in await cur.fetchall()}
        if "incident_event_at" not in have:  # a package's own time of the failure that opened an incident
            await self._db.execute("ALTER TABLE package_instances ADD COLUMN incident_event_at REAL")
        async with self._db.execute("PRAGMA table_info(package_jobs)") as cur:
            have = {row["name"] for row in await cur.fetchall()}
        if "requeues" not in have:  # how often a graceful stop has queued the job again
            await self._db.execute("ALTER TABLE package_jobs ADD COLUMN requeues INTEGER NOT NULL DEFAULT 0")
        async with self._db.execute("PRAGMA table_info(node_tests)") as cur:
            have = {row["name"] for row in await cur.fetchall()}
        if "granted" not in have:  # a draft run with the home network or this machine's ports
            await self._db.execute("ALTER TABLE node_tests ADD COLUMN granted TEXT")
        if "written" not in have:  # what a test's node wrote into its scratch folders
            await self._db.execute("ALTER TABLE node_tests ADD COLUMN written TEXT")
        async with self._db.execute("PRAGMA table_info(agent_profiles)") as cur:
            have = {row["name"] for row in await cur.fetchall()}
        if "tools" not in have:  # the Claude Code tools a profile lists
            await self._db.execute("ALTER TABLE agent_profiles ADD COLUMN tools TEXT NOT NULL DEFAULT '[]'")
        async with self._db.execute("PRAGMA table_info(webhook_posts)") as cur:
            have = {row["name"] for row in await cur.fetchall()}
        if "count" not in have:  # repeats of the same refusal, coalesced into one row
            await self._db.execute("ALTER TABLE webhook_posts ADD COLUMN count INTEGER NOT NULL DEFAULT 1")
        async with self._db.execute("PRAGMA table_info(super_messages)") as cur:
            have = {row["name"] for row in await cur.fetchall()}
        if "kind" not in have:  # 'operator' for an Operator's message, else TeamAI's own notice
            await self._db.execute("ALTER TABLE super_messages ADD COLUMN kind TEXT NOT NULL DEFAULT 'operator'")
        async with self._db.execute("PRAGMA table_info(deployments)") as cur:
            have = {row["name"] for row in await cur.fetchall()}
        if "healthy_version" not in have:  # the last version that sent its first heartbeat
            await self._db.execute("ALTER TABLE deployments ADD COLUMN healthy_version INTEGER")
        if "local_keys" not in have:  # ids of the local services whose key was sent to the server
            await self._db.execute("ALTER TABLE deployments ADD COLUMN local_keys TEXT NOT NULL DEFAULT '[]'")
        async with self._db.execute("PRAGMA table_info(reviews)") as cur:
            have = {row["name"] for row in await cur.fetchall()}
        if "own_pass" not in have:  # a pass that was the reviewer's own verdict, not TeamAI's
            await self._db.execute("ALTER TABLE reviews ADD COLUMN own_pass INTEGER NOT NULL DEFAULT 0")

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    @_serialized
    async def create_run(self, workflow: Workflow, parent_run_id: str | None = None,
                         kind: str = "run", boxes: dict[str, dict] | None = None) -> RunRecord:
        run_id = uuid.uuid4().hex[:12]
        snapshot = workflow.model_dump()
        started = time.time()
        await self.db.execute(
            "INSERT INTO runs (id, workflow_slug, parent_run_id, status, started_at, workflow_snapshot, kind, boxes)"
            " VALUES (?, ?, ?, 'running', ?, ?, ?, ?)",
            (run_id, workflow.slug, parent_run_id, started, json.dumps(snapshot), kind, json.dumps(boxes or {})),
        )
        await self._run_created(run_id)
        await self.db.commit()
        return await self._get_run(run_id)

    async def _run_created(self, run_id: str) -> None:
        """Called inside create_run's transaction, before its commit: what a subclass writes with the
        new run is committed with it. Nothing here."""

    @_serialized
    async def update_snapshot(self, run_id: str, workflow: Workflow, boxes: dict[str, dict] | None = None) -> None:
        await self.db.execute(
            "UPDATE runs SET workflow_snapshot = ?, boxes = ? WHERE id = ?",
            (json.dumps(workflow.model_dump()), json.dumps(boxes or {}), run_id),
        )
        await self.db.commit()

    @_serialized
    async def get_workflow_settings(self, slug: str) -> dict:
        async with self.db.execute(
            "SELECT operator_mode, wake_on_run_end, operator_agent, operator_model, operator_cap_usd,"
            " budget_usd, ceiling_usd, notify_phone FROM workflow_settings WHERE workflow_slug = ?",
            (slug,),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return {"operator_mode": "edit", "wake_on_run_end": True,
                    "operator_agent": self.default_agent, "operator_model": "", "operator_cap_usd": 5.0,
                    "budget_usd": None, "ceiling_usd": None, "notify_phone": False}
        return {"operator_mode": row["operator_mode"], "wake_on_run_end": bool(row["wake_on_run_end"]),
                "operator_agent": row["operator_agent"], "operator_model": row["operator_model"],
                "operator_cap_usd": row["operator_cap_usd"],
                "budget_usd": row["budget_usd"], "ceiling_usd": row["ceiling_usd"],
                "notify_phone": bool(row["notify_phone"])}

    @_serialized
    async def set_notify_phone(self, slug: str, on: bool, by: str) -> None:
        await self.db.execute(
            "INSERT INTO workflow_settings (workflow_slug, operator_agent, notify_phone, updated_at, updated_by)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT(workflow_slug) DO UPDATE SET"
            " notify_phone = excluded.notify_phone, updated_at = excluded.updated_at,"
            " updated_by = excluded.updated_by",
            (slug, self.default_agent, int(on), time.time(), by),
        )
        await self.db.commit()

    @_serialized
    async def clear_notify_phone(self, slug: str) -> None:
        """Switches the phone off without ever creating a settings row."""
        await self.db.execute("UPDATE workflow_settings SET notify_phone = 0 WHERE workflow_slug = ?", (slug,))
        await self.db.commit()

    @_serialized
    async def notify_phone_slugs(self) -> list[str]:
        async with self.db.execute(
            "SELECT workflow_slug FROM workflow_settings WHERE notify_phone = 1 ORDER BY workflow_slug"
        ) as cur:
            return [row["workflow_slug"] for row in await cur.fetchall()]

    @_serialized
    async def push_token_add(self, token: str, device: str | None) -> None:
        await self.db.execute(
            "INSERT INTO push_tokens (token, device, created_at) VALUES (?, ?, ?)"
            " ON CONFLICT(token) DO UPDATE SET device = excluded.device",
            (token, device, time.time()),
        )
        await self.db.commit()

    @_serialized
    async def push_token_remove(self, token: str) -> None:
        await self.db.execute("DELETE FROM push_tokens WHERE token = ?", (token,))
        await self.db.commit()

    @_serialized
    async def push_tokens(self) -> list[dict]:
        async with self.db.execute("SELECT token, device, created_at FROM push_tokens ORDER BY created_at") as cur:
            return [{"token": r["token"], "device": r["device"], "created_at": r["created_at"]}
                    for r in await cur.fetchall()]

    @_serialized
    async def push_tokens_remove(self, tokens: list[str]) -> None:
        if not tokens:
            return
        await self.db.executemany("DELETE FROM push_tokens WHERE token = ?", [(t,) for t in tokens])
        await self.db.commit()

    @_serialized
    async def set_limits(self, slug: str, budget_usd: float | None, ceiling_usd: float | None,
                         by: str) -> None:
        await self.db.execute(
            "INSERT INTO workflow_settings"
            " (workflow_slug, operator_agent, budget_usd, ceiling_usd, updated_at, updated_by)"
            " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(workflow_slug) DO UPDATE SET"
            " budget_usd = excluded.budget_usd, ceiling_usd = excluded.ceiling_usd,"
            " updated_at = excluded.updated_at, updated_by = excluded.updated_by",
            (slug, self.default_agent, budget_usd, ceiling_usd, time.time(), by),
        )
        await self.db.commit()

    @_serialized
    async def set_operator_agent(self, slug: str, agent: str, model: str, by: str,
                                 cap_usd: float | None = 5.0) -> None:
        if agent not in AGENTS:
            raise ValueError(f"unknown operator agent {agent!r}")
        await self.db.execute(
            "INSERT INTO workflow_settings (workflow_slug, operator_agent, operator_model, operator_cap_usd,"
            " updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(workflow_slug) DO UPDATE SET"
            " operator_agent = excluded.operator_agent, operator_model = excluded.operator_model,"
            " operator_cap_usd = excluded.operator_cap_usd,"
            " updated_at = excluded.updated_at, updated_by = excluded.updated_by",
            (slug, agent, model, cap_usd, time.time(), by),
        )
        await self.db.commit()

    @_serialized
    async def set_operator_mode(self, slug: str, mode: str, by: str) -> None:
        if mode not in ("edit", "monitor"):
            raise ValueError(f"unknown operator mode {mode!r}")
        await self.db.execute(
            "INSERT INTO workflow_settings (workflow_slug, operator_agent, operator_mode, updated_at, updated_by)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT(workflow_slug) DO UPDATE SET"
            " operator_mode = excluded.operator_mode, updated_at = excluded.updated_at,"
            " updated_by = excluded.updated_by",
            (slug, self.default_agent, mode, time.time(), by),
        )
        await self.db.commit()

    @_serialized
    async def operator_session_start(self, slug: str, pid: int, mode: str, by: str,
                                     os_user: str | None = None, agent: str = "claude_code") -> int:
        cur = await self.db.execute(
            "INSERT INTO operator_sessions (workflow_slug, pid, mode, started_at, started_by, os_user, agent)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (slug, pid, mode, time.time(), by, os_user, agent),
        )
        await self.db.commit()
        return cur.lastrowid

    @_serialized
    async def operator_session_set_session_id(self, id: int, session_id: str) -> None:
        await self.db.execute("UPDATE operator_sessions SET session_id = ? WHERE id = ?", (session_id, id))
        await self.db.commit()

    @_serialized
    async def operator_session_set_resumable(self, id: int, flag: bool) -> None:
        await self.db.execute("UPDATE operator_sessions SET resumable = ? WHERE id = ?", (int(flag), id))
        await self.db.commit()

    @_serialized
    async def operator_session_set_pid(self, id: int, pid: int) -> None:
        await self.db.execute("UPDATE operator_sessions SET pid = ? WHERE id = ?", (pid, id))
        await self.db.commit()

    @_serialized
    async def operator_session_set_server(self, id: int, pid: int, start: int) -> None:
        """The background server a session's agent started (OpenCode): its pid and its start
        time (field 22 of /proc/<pid>/stat), so a boot after a crash can stop it."""
        await self.db.execute("UPDATE operator_sessions SET server_pid = ?, server_start = ? WHERE id = ?",
                              (pid, start, id))
        await self.db.commit()

    @_serialized
    async def operator_session_clear_server(self, id: int) -> None:
        await self.db.execute("UPDATE operator_sessions SET server_pid = NULL, server_start = NULL WHERE id = ?",
                              (id,))
        await self.db.commit()

    @_serialized
    async def operator_session_discard(self, id: int) -> None:
        """A row made for a Start that failed: dropped (an earlier row keeps its resume), unless
        it still names a server that outlived the failure."""
        await self.db.execute("DELETE FROM operator_sessions WHERE id = ? AND server_pid IS NULL", (id,))
        await self.db.execute(
            "UPDATE operator_sessions SET stopped_at = ? WHERE id = ? AND stopped_at IS NULL", (time.time(), id))
        await self.db.commit()

    @_serialized
    async def operator_sessions_with_server(self) -> list[dict]:
        async with self.db.execute(
            "SELECT * FROM operator_sessions WHERE server_pid IS NOT NULL ORDER BY id"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def operator_session_stop(self, id: int) -> None:
        await self.db.execute(
            "UPDATE operator_sessions SET stopped_at = ? WHERE id = ? AND stopped_at IS NULL",
            (time.time(), id),
        )
        await self.db.commit()

    @_serialized
    async def last_operator_session(self, slug: str, agent: str | None = None) -> dict | None:
        sql = "SELECT * FROM operator_sessions WHERE workflow_slug = ?"
        args: tuple = (slug,)
        if agent is not None:
            sql += " AND agent = ?"
            args += (agent,)
        async with self.db.execute(sql + " ORDER BY id DESC LIMIT 1", args) as cur:
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    @_serialized
    async def super_message_add(self, slug: str, text: str, kind: str = "operator") -> dict:
        """A message for the super-operator, an Operator's or (kind != "operator") TeamAI's own notice;
        only the newest SUPER_KEEP are kept."""
        now = time.time()
        cur = await self.db.execute(
            "INSERT INTO super_messages (workflow_slug, text, created, kind) VALUES (?, ?, ?, ?)",
            (slug, text, now, kind))
        await self.db.execute(
            "DELETE FROM super_messages WHERE id <= ?", (cur.lastrowid - SUPER_KEEP,))
        await self.db.commit()
        return {"id": cur.lastrowid, "workflow_slug": slug, "text": text, "created": now, "delivered": None,
                "kind": kind}

    @_serialized
    async def super_messages_open(self) -> list[dict]:
        async with self.db.execute("SELECT * FROM super_messages WHERE delivered IS NULL ORDER BY id") as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def super_messages_recent(self, limit: int = 50) -> list[dict]:
        async with self.db.execute("SELECT * FROM super_messages ORDER BY id DESC LIMIT ?", (limit,)) as cur:
            return [dict(r) for r in await cur.fetchall()][::-1]

    @_serialized
    async def super_message_delivered(self, id: int) -> bool:
        cur = await self.db.execute(
            "UPDATE super_messages SET delivered = ? WHERE id = ? AND delivered IS NULL", (time.time(), id))
        await self.db.commit()
        return cur.rowcount == 1

    @_serialized
    async def wake_add(self, slug: str, run_id: str, port: str, iteration: int | None, value: Any) -> int:
        cur = await self.db.execute(
            "INSERT INTO wake_queue (workflow_slug, run_id, port, iteration, value_json, created)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (slug, run_id, port, iteration, json.dumps(value), time.time()),
        )
        await self.db.commit()
        return cur.lastrowid

    @_serialized
    async def wakes_open(self, slug: str) -> list[dict]:
        """Open wakes of a workflow, oldest first."""
        async with self.db.execute(
            "SELECT * FROM wake_queue WHERE workflow_slug = ? AND closed IS NULL ORDER BY id", (slug,)
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def wake_slugs_open(self) -> list[str]:
        async with self.db.execute(
            "SELECT DISTINCT workflow_slug FROM wake_queue WHERE closed IS NULL ORDER BY workflow_slug"
        ) as cur:
            return [r["workflow_slug"] for r in await cur.fetchall()]

    @_serialized
    async def wake_get(self, id: int) -> dict | None:
        async with self.db.execute("SELECT * FROM wake_queue WHERE id = ?", (id,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    @_serialized
    async def wake_close(self, id: int, by: str) -> None:
        await self.db.execute(
            "UPDATE wake_queue SET closed = ?, closed_by = ? WHERE id = ? AND closed IS NULL",
            (time.time(), by, id),
        )
        await self.db.commit()

    @_serialized
    async def wake_mark_delivered(self, id: int) -> None:
        await self.db.execute("UPDATE wake_queue SET delivered = ? WHERE id = ?", (time.time(), id))
        await self.db.commit()

    @_serialized
    async def wakes_close(
        self, run_id: str, by: str, iteration: int | None = None, keep_ports: tuple[str, ...] = ()
    ) -> int:
        """Close a run's open wakes; with iteration, only that one wake (a wake with no
        iteration, such as run_end, is closed only without it). Wakes on keep_ports stay open."""
        sql = "UPDATE wake_queue SET closed = ?, closed_by = ? WHERE run_id = ? AND closed IS NULL"
        args: tuple = (time.time(), by, run_id)
        if iteration is not None:
            sql, args = sql + " AND iteration = ?", (*args, iteration)
        if keep_ports:
            sql += f" AND port NOT IN ({','.join('?' * len(keep_ports))})"
            args = (*args, *keep_ports)
        cur = await self.db.execute(sql, args)
        await self.db.commit()
        return cur.rowcount

    @_serialized
    async def wakes_close_step(self, run_id: str, port: str, step: str, by: str) -> int:
        """Close the run's open wakes on `port` whose value names `step` (an agent step's path)."""
        cur = await self.db.execute(
            "UPDATE wake_queue SET closed = ?, closed_by = ? WHERE run_id = ? AND port = ? AND closed IS NULL"
            " AND json_extract(value_json, '$.step') = ?",
            (time.time(), by, run_id, port, step),
        )
        await self.db.commit()
        return cur.rowcount

    @_serialized
    async def wakes_pending_count(self, slug: str) -> int:
        async with self.db.execute(
            "SELECT COUNT(*) AS n FROM wake_queue WHERE workflow_slug = ? AND closed IS NULL", (slug,)
        ) as cur:
            return (await cur.fetchone())["n"]

    @_serialized
    async def get_run(self, run_id: str) -> RunRecord:
        return await self._get_run(run_id)

    async def _get_run(self, run_id: str) -> RunRecord:
        async with self.db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)) as cur:
            row = await cur.fetchone()
        if row is None:
            raise KeyError(run_id)
        return _record(row)

    @_serialized
    async def list_runs(
        self, workflow_slug: str | None = None, *, before: float | None = None, before_id: str | None = None,
        limit: int | None = None,
    ) -> list[RunRecord]:
        """Newest first; `before` keeps runs started earlier than it, `limit` caps the page.
        With `before_id` (the oldest run shown), runs sharing that start time but listed after it stay."""
        where, args = [], []
        if workflow_slug is not None:
            where.append("workflow_slug = ?")
            args.append(workflow_slug)
        if before is not None and before_id is not None:
            where.append("(started_at < ? OR (started_at = ? AND rowid < (SELECT rowid FROM runs WHERE id = ?)))")
            args += [before, before, before_id]
        elif before is not None:
            where.append("started_at < ?")
            args.append(before)
        sql = "SELECT * FROM runs" + (" WHERE " + " AND ".join(where) if where else "")
        sql += " ORDER BY started_at DESC, rowid DESC"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit)
        async with self.db.execute(sql, args) as cur:
            return [_record(r) for r in await cur.fetchall()]

    @_serialized
    async def append(self, event: RunEvent) -> None:
        # Single connection + one commit: seq allocation and insert are atomic.
        async with self.db.execute(
            "INSERT INTO events (run_id, seq, ts, type, node_id, iteration, payload_json)"
            " SELECT ?, COALESCE(MAX(seq), -1) + 1, ?, ?, ?, ?, ? FROM events WHERE run_id = ?"
            " RETURNING seq",
            (event.run_id, event.ts, event.type, event.node_id, event.iteration,
             json.dumps(event.payload), event.run_id),
        ) as cur:
            row = await cur.fetchone()
        await self.db.commit()
        event.seq = row["seq"]

    @_serialized
    async def events(self, run_id: str, after_seq: int = -1) -> list[RunEvent]:
        async with self.db.execute(
            "SELECT * FROM events WHERE run_id = ? AND seq > ? ORDER BY seq", (run_id, after_seq)
        ) as cur:
            rows = await cur.fetchall()
        return [
            RunEvent(
                seq=r["seq"], run_id=r["run_id"], ts=r["ts"], type=r["type"],
                node_id=r["node_id"], iteration=r["iteration"],
                payload=json.loads(r["payload_json"]),
            )
            for r in rows
        ]

    async def _events_of(self, run_id: str, types: tuple[str, ...]) -> list[RunEvent]:
        marks = ", ".join("?" for _ in types)
        async with self.db.execute(
            f"SELECT * FROM events WHERE run_id = ? AND type IN ({marks}) ORDER BY seq", (run_id, *types)
        ) as cur:
            rows = await cur.fetchall()
        return [RunEvent(seq=r["seq"], run_id=r["run_id"], ts=r["ts"], type=r["type"], node_id=r["node_id"],
                         iteration=r["iteration"], payload=json.loads(r["payload_json"])) for r in rows]

    @_serialized
    async def write_request_event(self, run_id: str, approval_id: int) -> RunEvent | None:
        """The run's one `write_approval_requested` event for this approval; None when there is none
        or more than one."""
        found = [e for e in await self._events_of(run_id, ("write_approval_requested",))
                 if e.payload.get("approval_id") == approval_id]
        return found[0] if len(found) == 1 else None

    @_serialized
    async def node_ended_since(self, run_id: str, node_id: str, iteration: int | None, after_seq: int) -> bool:
        """Whether node_id ended (finished or failed in this iteration, or, called as a tool, its
        call answered) after the event `after_seq`."""
        async with self.db.execute(
            "SELECT 1 FROM events WHERE run_id = ? AND seq > ? AND ("
            "(type IN ('node_finished', 'node_failed') AND node_id = ? AND iteration IS ?)"
            " OR (type = 'tool_result' AND json_extract(payload_json, '$.node_id') = ?)) LIMIT 1",
            (run_id, after_seq, node_id, iteration, node_id),
        ) as cur:
            return await cur.fetchone() is not None

    @_serialized
    async def applied_since_launch(self, run_id: str, node_id: str, iteration: int | None, request_seq: int) -> bool:
        """Whether a `workflow_applied` event (a live apply) came after the launch of the node instance
        that asked at `request_seq`: its last `node_started` (this node, this iteration) before the
        request. With no such launch on record (a node called as a tool), any apply in the run counts."""
        async with self.db.execute(
            "SELECT 1 FROM events WHERE run_id = ? AND type = 'workflow_applied' AND seq > COALESCE("
            "(SELECT MAX(seq) FROM events WHERE run_id = ? AND type = 'node_started' AND node_id = ?"
            " AND iteration IS ? AND seq < ?), -1) LIMIT 1",
            (run_id, run_id, node_id, iteration, request_seq),
        ) as cur:
            return await cur.fetchone() is not None

    @_serialized
    async def set_status(
        self, run_id: str, status: RunStatus, goal_result: Any = None, stop_reason: str | None = None,
    ) -> None:
        sets, args = ["status = ?"], [status]
        if stop_reason is not None:
            sets.append("stop_reason = ?")
            args.append(stop_reason)
        if status in _TERMINAL:
            sets.append("finished_at = ?")
            args.append(time.time())
        if goal_result is not None:
            sets.append("goal_result = ?")
            args.append(json.dumps(goal_result))
        await self.db.execute(f"UPDATE runs SET {', '.join(sets)} WHERE id = ?", (*args, run_id))
        await self.db.commit()

    @_serialized
    async def add_usage(self, run_id: str, tokens_in: int, tokens_out: int, cost: float) -> None:
        await self.db.execute(
            "UPDATE runs SET tokens_in = tokens_in + ?, tokens_out = tokens_out + ?, cost = cost + ?"
            " WHERE id = ?",
            (tokens_in, tokens_out, cost, run_id),
        )
        await self.db.commit()

    @_serialized
    async def adjust_cost(
        self, run_id: str, node_id: str, iteration: int, service: str, delta: float, quantity: float | None,
        *, add_quantity: float | None = None,
    ) -> None:
        """Correct a finished run's cost by delta: the run total, and the node's service line and
        total. A quantity, when given, replaces the line's quantity (add_quantity adds to it instead);
        a missing line is created."""
        await self._adjust_cost(run_id, node_id, iteration, service, delta, quantity, add_quantity=add_quantity)
        await self.db.commit()

    async def _adjust_cost(
        self, run_id: str, node_id: str, iteration: int, service: str, delta: float, quantity: float | None,
        *, add_quantity: float | None = None, warning: str | None = None,
    ) -> None:
        """adjust_cost's writes, uncommitted, so a caller can join them to its own in one transaction."""
        await self.db.execute("UPDATE runs SET cost = cost + ? WHERE id = ?", (delta, run_id))
        async with self.db.execute(
            "SELECT usage_json FROM node_io WHERE run_id = ? AND node_id = ? AND iteration = ?",
            (run_id, node_id, iteration),
        ) as cur:
            row = await cur.fetchone()
        if row is not None:
            usage = _loads(row["usage_json"]) or {"tokens_in": 0, "tokens_out": 0, "cost": 0.0}
            line = usage.setdefault("services", {}).setdefault(service, {"quantity": 0, "cost": 0.0})
            line["cost"] += delta
            if quantity is not None:
                line["quantity"] = quantity
            if add_quantity is not None:
                line["quantity"] += add_quantity
            usage["cost"] = usage.get("cost", 0.0) + delta
            if warning is not None and warning not in usage.setdefault("warnings", []):
                usage["warnings"].append(warning)
            await self.db.execute(
                "UPDATE node_io SET usage_json = ? WHERE run_id = ? AND node_id = ? AND iteration = ?",
                (json.dumps(usage), run_id, node_id, iteration),
            )

    @_serialized
    async def put_blob(self, run_id: str, node_id: str, iteration: int, port: str, value: Any) -> dict:
        text = json.dumps(value)
        if len(text) <= BLOB_THRESHOLD:
            return value
        blob_id = uuid.uuid4().hex
        size = len(text.encode())
        await self.db.execute(
            "INSERT INTO blobs (id, run_id, node_id, iteration, port, content, size)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (blob_id, run_id, node_id, iteration, port, text, size),
        )
        await self.db.commit()
        return {"$blob": blob_id, "preview": text[:PREVIEW_CHARS], "size": size}

    @_serialized
    async def get_blob(self, run_id: str, blob_id: str) -> Any:
        async with self.db.execute(
            "SELECT content FROM blobs WHERE id = ? AND run_id = ?", (blob_id, run_id)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            raise KeyError(blob_id)
        return json.loads(row["content"])

    @_serialized
    async def record_node_io(
        self, run_id: str, node_id: str, iteration: int, inputs: dict, outputs: dict | None,
        status: str, error: str | None, started_at: float | None, finished_at: float | None,
        usage: dict | None,
    ) -> None:
        def dumps(v: Any) -> str | None:
            return None if v is None else json.dumps(v)

        await self.db.execute(
            "INSERT OR REPLACE INTO node_io (run_id, node_id, iteration, inputs_json, outputs_json,"
            " status, error, started_at, finished_at, usage_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (run_id, node_id, iteration, dumps(inputs), dumps(outputs), status, error,
             started_at, finished_at, dumps(usage)),
        )
        await self.db.commit()

    @_serialized
    async def node_history(self, workflow_slug: str, node_id: str) -> list[dict]:
        async with self.db.execute(
            "SELECT n.* FROM node_io n JOIN runs r ON r.id = n.run_id"
            " WHERE r.workflow_slug = ? AND n.node_id = ?"
            " ORDER BY r.started_at DESC, r.rowid DESC, n.iteration DESC",
            (workflow_slug, node_id),
        ) as cur:
            rows = await cur.fetchall()
        return [
            {
                "run_id": r["run_id"], "iteration": r["iteration"], "status": r["status"],
                "error": r["error"], "started_at": r["started_at"], "finished_at": r["finished_at"],
                "usage": _loads(r["usage_json"]), "outputs": _loads(r["outputs_json"]),
            }
            for r in rows
        ]

    @_serialized
    async def node_last_run(self, workflow_slug: str, node_id: str) -> dict | None:
        """A node's latest activity: its newest step (node_io row) or, when newer, the latest
        tool call made to it. Only a finished run is reported: a node that is running now is shown
        live by the canvas, and the last run is refetched when it finishes. Values are returned as
        stored, blob references included."""
        async def fetch(sql: str, args: tuple) -> list[aiosqlite.Row]:
            async with self.db.execute(sql, args) as cur:
                return list(await cur.fetchall())

        async def logs(run_id: str, where: str, args: tuple) -> list[dict]:
            rows = await fetch(
                "SELECT ts, iteration, payload_json FROM events WHERE run_id = ? AND node_id = ?"
                f" AND type = 'log' {where} ORDER BY seq DESC LIMIT {LAST_RUN_LOGS}",
                (run_id, node_id, *args),
            )
            return [{"ts": r["ts"], "iteration": r["iteration"], **json.loads(r["payload_json"])}
                    for r in reversed(rows)]

        steps = await fetch(
            "SELECT n.*, r.started_at AS run_started FROM node_io n JOIN runs r ON r.id = n.run_id"
            " WHERE r.workflow_slug = ? AND n.node_id = ?"
            " ORDER BY r.started_at DESC, r.rowid DESC, n.iteration DESC LIMIT 1",
            (workflow_slug, node_id),
        )
        # The newest call, newest run first; a run older than the step's cannot beat it.
        floor = steps[0]["run_started"] if steps else None
        results: list[aiosqlite.Row] = []
        for run in await fetch(
            "SELECT id FROM runs WHERE workflow_slug = ? AND (? IS NULL OR started_at >= ?)"
            " ORDER BY started_at DESC, rowid DESC", (workflow_slug, floor, floor),
        ):
            results = await fetch(
                "SELECT * FROM events WHERE run_id = ? AND type = 'tool_result'"
                " AND json_extract(payload_json, '$.node_id') = ? ORDER BY ts DESC, seq DESC LIMIT 1",
                (run["id"], node_id),
            )
            if results:
                break
        step, result = (steps or [None])[0], (results or [None])[0]
        if step is None and result is None:
            return None

        # A step with no times at all is preferred over a call: it is the one recorded activity.
        step_end = None if step is None else step["finished_at"] or step["started_at"]
        if result is not None and (step is None or (step_end is not None and result["ts"] > step_end)):
            body = json.loads(result["payload_json"])
            queue: list[aiosqlite.Row] = []  # FIFO per tool node, as the step branch pairs
            called = None
            for e in await fetch(
                "SELECT seq, ts, type, payload_json FROM events WHERE run_id = ? AND node_id = ?"
                " AND type IN ('tool_called', 'tool_result') AND seq <= ?"
                " AND json_extract(payload_json, '$.node_id') = ? ORDER BY seq",
                (result["run_id"], result["node_id"], result["seq"], node_id),
            ):
                if e["type"] == "tool_called":
                    queue.append(e)
                elif queue:
                    paired = queue.pop(0)
                    if e["seq"] == result["seq"]:
                        called = paired
            started = result["ts"] if called is None else called["ts"]
            # Overlapping parallel calls of one tool node share this window (and its logs).
            lines = await logs(result["run_id"], "AND ts >= ? AND ts <= ?", (started, result["ts"]))
            return {
                "run_id": result["run_id"], "iteration": body.get("iteration", 0),
                "status": "failed" if "error" in body else "completed",
                "started_at": started, "finished_at": result["ts"],
                "inputs": None if called is None else json.loads(called["payload_json"]).get("arguments"),
                "outputs": body.get("outputs"), "error": body.get("error"),
                "logs": [{k: v for k, v in line.items() if k != "iteration"} for line in lines],
                "tool_calls": [], "called_by": result["node_id"],
            }

        calls: list[dict] = []
        open_calls: dict[str, list[dict]] = {}  # tool node -> calls still waiting for a result
        for e in await fetch(
            "SELECT ts, type, payload_json FROM events WHERE run_id = ? AND node_id = ? AND iteration = ?"
            " AND type IN ('tool_called', 'tool_result') ORDER BY seq",
            (step["run_id"], node_id, step["iteration"]),
        ):
            body = json.loads(e["payload_json"])
            if e["type"] == "tool_called":
                calls.append({"ts": e["ts"], "tool": body["tool"], "arguments": body.get("arguments")})
                open_calls.setdefault(body["node_id"], []).append(calls[-1])
            elif open_calls.get(body["node_id"]):
                open_calls[body["node_id"]].pop(0).update(
                    {k: body[k] for k in ("outputs", "error") if k in body})
        lines = await logs(step["run_id"], "AND iteration = ?", (step["iteration"],))
        return {
            "run_id": step["run_id"], "iteration": step["iteration"], "status": step["status"],
            "started_at": step["started_at"], "finished_at": step["finished_at"],
            "inputs": _loads(step["inputs_json"]), "outputs": _loads(step["outputs_json"]),
            "error": step["error"],
            "logs": [{k: v for k, v in line.items() if k != "iteration"} for line in lines],
            "tool_calls": calls, "called_by": None,
        }

    @_serialized
    async def last_inputs(self, run_id: str, node_id: str) -> dict | None:
        async with self.db.execute(
            "SELECT inputs_json FROM node_io WHERE run_id = ? AND node_id = ?"
            " ORDER BY iteration DESC LIMIT 1",
            (run_id, node_id),
        ) as cur:
            row = await cur.fetchone()
        return None if row is None else _loads(row["inputs_json"])

    @_serialized
    async def mark_interrupted(self) -> int:
        """At boot: no run survives a restart. Live runs become interrupted, and the open wakes
        of interrupted runs (and every open agent step wake) are closed, since nothing can answer
        them any more."""
        marks = ",".join("?" * len(_LIVE))
        now = time.time()
        cur = await self.db.execute(
            f"UPDATE runs SET status = 'interrupted', finished_at = ? WHERE status IN ({marks})",
            (now, *_LIVE),
        )
        marked = cur.rowcount
        await self.db.execute(
            "UPDATE wake_queue SET closed = ?, closed_by = 'interrupted' WHERE closed IS NULL"
            " AND run_id IN (SELECT id FROM runs WHERE status = 'interrupted')",
            (now,),
        )
        # Nor does any agent step wait any more: a step wake left open by a run that ended (written
        # as it ended) is closed too, or every Operator start would replay it.
        await self.db.execute(
            "UPDATE wake_queue SET closed = ?, closed_by = 'interrupted' WHERE closed IS NULL AND port = 'agent_step'",
            (now,),
        )
        # Nothing can decide a write of an interrupted run any more: stop paging for it.
        await self.db.execute(
            "UPDATE escalations SET acked_at = ?, acked_via = 'interrupted' WHERE acked_at IS NULL"
            " AND kind = 'write' AND ref IN (SELECT w.id FROM write_approvals w JOIN runs r"
            " ON r.id = w.run_id WHERE w.status = 'pending' AND r.status = 'interrupted')",
            (now,),
        )
        await self.db.execute(
            "UPDATE write_approvals SET status = 'cancelled', decided_at = ?, via = 'interrupted'"
            " WHERE status = 'pending' AND run_id IN (SELECT id FROM runs WHERE status = 'interrupted')",
            (now,),
        )
        await self.db.commit()
        return marked

    @_serialized
    async def memory_get(self, workflow_slug: str, key: str) -> Any:
        async with self.db.execute(
            "SELECT value_json FROM memory WHERE workflow_slug = ? AND key = ?", (workflow_slug, key)
        ) as cur:
            row = await cur.fetchone()
        return None if row is None else json.loads(row["value_json"])

    @_serialized
    async def memory_set(self, workflow_slug: str, key: str, value: Any) -> None:
        await self.db.execute(
            "INSERT OR REPLACE INTO memory (workflow_slug, key, value_json) VALUES (?, ?, ?)",
            (workflow_slug, key, json.dumps(value)),
        )
        await self.db.commit()

    @_serialized
    async def tg_add(
        self, direction: str, text: str, *, tg_message_id: int | None = None, chat_id: int | None = None,
        reply_to_tg: int | None = None, slug: str | None = None, escalation_id: int | None = None,
        run_id: str | None = None,
    ) -> int:
        cur = await self.db.execute(
            "INSERT INTO telegram_messages (direction, text, tg_message_id, chat_id, reply_to_tg,"
            " workflow_slug, escalation_id, run_id, created) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (direction, text, tg_message_id, chat_id, reply_to_tg, slug, escalation_id, run_id, time.time()),
        )
        await self.db.commit()
        return cur.lastrowid

    @_serialized
    async def tg_get(self, id: int) -> dict | None:
        async with self.db.execute("SELECT * FROM telegram_messages WHERE id = ?", (id,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    @_serialized
    async def tg_take(self, id: int) -> bool:
        """Mark an owner message as the answer to a question; False when it answered one before."""
        cur = await self.db.execute(
            "UPDATE telegram_messages SET relayed_at = ? WHERE id = ? AND relayed_at IS NULL", (time.time(), id))
        await self.db.commit()
        return cur.rowcount == 1

    @_serialized
    async def tg_give_back(self, id: int) -> None:
        """The answer was not taken: the message may still answer."""
        await self.db.execute("UPDATE telegram_messages SET relayed_at = NULL WHERE id = ?", (id,))
        await self.db.commit()

    @_serialized
    async def tg_out_by_tg_id(self, tg_message_id: int) -> dict | None:
        async with self.db.execute(
            "SELECT * FROM telegram_messages WHERE direction = 'out' AND tg_message_id = ?"
            " ORDER BY id DESC LIMIT 1",
            (tg_message_id,),
        ) as cur:
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    @_serialized
    async def tg_route(self, id: int, slug: str | None, escalation_id: int | None, run_id: str | None) -> None:
        await self.db.execute(
            "UPDATE telegram_messages SET workflow_slug = ?, escalation_id = ?, run_id = ? WHERE id = ?",
            (slug, escalation_id, run_id, id),
        )
        await self.db.commit()

    @_serialized
    async def code_approved_all(self) -> set[str]:
        async with self.db.execute("SELECT hash FROM approved_code") as cur:
            return {row["hash"] async for row in cur}

    @_serialized
    async def code_approve(self, hashes: list[str], via: str) -> None:
        now = time.time()
        await self.db.executemany(
            "INSERT OR IGNORE INTO approved_code (hash, approved_at, via) VALUES (?, ?, ?)",
            [(h, now, via) for h in hashes],
        )
        await self.db.commit()

    @_serialized
    async def code_unapprove(self, hashes: list[str]) -> None:
        await self.db.executemany("DELETE FROM approved_code WHERE hash = ?", [(h,) for h in hashes])
        await self.db.commit()

    @_serialized
    async def folders_get(self, slug: str) -> set[tuple[str, str, str]]:
        """(as written, real path, access) of the folders of the computer that the owner gave this workflow."""
        async with self.db.execute("SELECT written, real, access FROM workflow_folders WHERE workflow_slug = ?", (slug,)) as cur:
            return {tuple(row) async for row in cur}

    @_serialized
    async def folders_set(self, slug: str, folders: Iterable[tuple[str, str, str]]) -> None:
        await self.db.execute("DELETE FROM workflow_folders WHERE workflow_slug = ?", (slug,))
        await self.db.executemany("INSERT INTO workflow_folders VALUES (?, ?, ?, ?)", [(slug, *f) for f in sorted(folders)])
        await self.db.commit()

    async def code_documents(self) -> AsyncIterator[dict]:
        """What held code: each kept run's workflow and each proposal, one at a time. For the start, when nothing else
        uses the database."""
        for sql in ("SELECT DISTINCT workflow_snapshot FROM runs", "SELECT body FROM proposals"):
            async with self.db.execute(sql) as cur:
                async for row in cur:
                    with contextlib.suppress(ValueError):
                        yield json.loads(row[0])

    @_serialized
    async def code_proposals(self) -> list[dict]:
        """Every proposal to approve a node's code: {"id", "node_type", "code"}."""
        async with self.db.execute("SELECT id, body, code FROM proposals WHERE kind = 'code' AND code IS NOT NULL") as cur:
            return [{"id": r["id"], "node_type": json.loads(r["body"]).get("node_type"), "code": json.loads(r["code"])}
                    async for r in cur]

    @_serialized
    async def code_proposal_set(self, id: int, code: list[str]) -> None:
        await self.db.execute("UPDATE proposals SET code = ? WHERE id = ?", (json.dumps(code), id))
        await self.db.commit()

    @_serialized
    async def code_seen_all(self) -> set[str]:
        async with self.db.execute("SELECT hash FROM code_seen") as cur:
            return {row["hash"] async for row in cur}

    @_serialized
    async def code_seen_add(self, hashes: list[str]) -> None:
        now = time.time()
        await self.db.executemany(
            "INSERT OR IGNORE INTO code_seen (hash, seen_at) VALUES (?, ?)", [(h, now) for h in hashes]
        )
        await self.db.commit()

    @_serialized
    async def code_seen_forget(self, hashes: list[str]) -> None:
        await self.db.executemany("DELETE FROM code_seen WHERE hash = ?", [(h,) for h in hashes])
        await self.db.commit()

    @_serialized
    async def library_ran(self, type_: str, ts: float) -> None:
        await self.db.execute("INSERT OR REPLACE INTO library_runs (type, last_ran) VALUES (?, ?)", (type_, ts))
        await self.db.commit()

    @_serialized
    async def library_last_ran(self) -> dict[str, float]:
        async with self.db.execute("SELECT type, last_ran FROM library_runs") as cur:
            return {row["type"]: row["last_ran"] async for row in cur}

    @_serialized
    async def slug_has_rows(self, slug: str) -> bool:
        """True when any table still holds rows for `slug` (a deleted workflow leaves them)."""
        for table in _SLUG_TABLES:
            async with self.db.execute(f"SELECT 1 FROM {table} WHERE workflow_slug = ? LIMIT 1", (slug,)) as cur:
                if await cur.fetchone() is not None:
                    return True
        return False

    @_serialized
    async def rename_workflow(self, old: str, new: str) -> None:
        """Moves every row of `old` to `new` in one transaction; run snapshots stay as recorded."""
        try:
            await self.db.execute("DELETE FROM workflow_folders WHERE workflow_slug = ?", (new,))
            for table in ("workflow_folders", *_SLUG_TABLES):
                await self.db.execute(f"UPDATE {table} SET workflow_slug = ? WHERE workflow_slug = ?", (new, old))
            await self.db.execute(
                "UPDATE telegram_state SET value = ? WHERE key = 'last_selected' AND value = ?", (new, old)
            )
            await self.db.commit()
        except BaseException:
            await self.db.rollback()
            raise

    @_serialized
    async def tg_state_get(self, key: str) -> str | None:
        async with self.db.execute("SELECT value FROM telegram_state WHERE key = ?", (key,)) as cur:
            row = await cur.fetchone()
        return row["value"] if row is not None else None

    @_serialized
    async def tg_state_set(self, key: str, value: str | None) -> None:
        if value is None:
            await self.db.execute("DELETE FROM telegram_state WHERE key = ?", (key,))
        else:
            await self.db.execute("INSERT OR REPLACE INTO telegram_state (key, value) VALUES (?, ?)", (key, value))
        await self.db.commit()

    @_serialized
    async def esc_add(self, slug: str, run_id: str | None, text: str, interval_s: float, cap_s: float,
                      now: float, kind: str = "page", ref: int | None = None, held: bool = False) -> int:
        cur = await self.db.execute(
            "INSERT INTO escalations (workflow_slug, run_id, text, created, next_send, interval_s, cap_s, kind, ref,"
            " held) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (slug, run_id, text, now, now, interval_s, cap_s, kind, ref, int(held)),
        )
        await self.db.commit()
        return cur.lastrowid

    @_serialized
    async def esc_shorten(self, longest_s: float, now: float) -> None:
        """No open reminder waits longer than this for its next turn."""
        await self.db.execute(
            "UPDATE escalations SET interval_s = MIN(interval_s, ?), cap_s = MIN(cap_s, ?), next_send = MIN(next_send, ?)"
            " WHERE acked_at IS NULL AND (interval_s > ? OR cap_s > ? OR next_send > ?)",
            (longest_s, longest_s, now + longest_s, longest_s, longest_s, now + longest_s))
        await self.db.commit()

    @_serialized
    async def esc_get(self, id: int) -> dict | None:
        async with self.db.execute("SELECT * FROM escalations WHERE id = ?", (id,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    @_serialized
    async def esc_open(self, slug: str | None = None, kind: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM escalations WHERE acked_at IS NULL", ()
        if slug is not None:
            sql, args = sql + " AND workflow_slug = ?", (slug,)
        if kind is not None:
            sql, args = sql + " AND kind = ?", (*args, kind)
        async with self.db.execute(sql + " ORDER BY id DESC", args) as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def esc_set_text(self, id: int, text: str) -> None:
        await self.db.execute("UPDATE escalations SET text = ? WHERE id = ?", (text, id))
        await self.db.commit()

    @_serialized
    async def esc_open_ref(self, kind: str, ref: int) -> list[dict]:
        async with self.db.execute(
            "SELECT * FROM escalations WHERE acked_at IS NULL AND kind = ? AND ref = ? ORDER BY id", (kind, ref)
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def esc_due(self, now: float) -> list[dict]:
        async with self.db.execute(
            "SELECT * FROM escalations WHERE acked_at IS NULL AND held = 0 AND next_send <= ? ORDER BY id",
            (now,)
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def esc_hold(self, id: int) -> None:
        """Stored but never sent: no sender sees the row until `esc_release`."""
        await self.db.execute("UPDATE escalations SET held = 1 WHERE id = ? AND acked_at IS NULL", (id,))
        await self.db.commit()

    @_serialized
    async def esc_release(self, id: int, now: float, text: str | None = None) -> bool:
        """Un-hold an open held row, set its text when given, and make it due now, in one UPDATE;
        False (and nothing changed) when it is not held or already ended."""
        cur = await self.db.execute(
            "UPDATE escalations SET held = 0, next_send = ?, text = COALESCE(?, text)"
            " WHERE id = ? AND held = 1 AND acked_at IS NULL",
            (now, text, id),
        )
        await self.db.commit()
        return cur.rowcount == 1

    @_serialized
    async def esc_held(self) -> list[dict]:
        async with self.db.execute(
            "SELECT * FROM escalations WHERE acked_at IS NULL AND held = 1 ORDER BY id"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def esc_claim(self, id: int, expected_next_send: float, next_send: float, interval_s: float) -> bool:
        """Take the right to send this row now; only one caller wins a given schedule slot."""
        cur = await self.db.execute(
            "UPDATE escalations SET next_send = ?, interval_s = ?"
            " WHERE id = ? AND next_send = ? AND acked_at IS NULL AND held = 0",
            (next_send, interval_s, id, expected_next_send),
        )
        await self.db.commit()
        return cur.rowcount == 1

    @_serialized
    async def esc_sent(self, id: int, *, next_send: float, interval_s: float, sends: int,
                       error: str | None) -> None:
        await self.db.execute(
            "UPDATE escalations SET next_send = ?, interval_s = ?, sends = ?, last_error = ? WHERE id = ?",
            (next_send, interval_s, sends, error, id),
        )
        await self.db.commit()

    @_serialized
    async def esc_ack(self, id: int, at: float, via: str) -> bool:
        cur = await self.db.execute(
            "UPDATE escalations SET acked_at = ?, acked_via = ? WHERE id = ? AND acked_at IS NULL",
            (at, via, id),
        )
        await self.db.commit()
        return cur.rowcount == 1

    _REVIEW_FIELDS = frozenset({"state", "verdict", "reasons", "flags", "note", "model", "cost", "decided",
                                "own_pass"})

    @staticmethod
    def _review(row) -> dict:
        d = dict(row)
        d["slug"] = d.pop("workflow_slug")
        d["reasons"] = json.loads(d["reasons"]) if d["reasons"] else []
        d["flags"] = json.loads(d["flags"]) if d["flags"] else []
        return d

    @_serialized
    async def review_add(self, kind: str, ref: int, slug: str, created: float | None = None) -> dict:
        cur = await self.db.execute(
            "INSERT INTO reviews (kind, ref, workflow_slug, created) VALUES (?, ?, ?, ?)",
            (kind, ref, slug, time.time() if created is None else created),
        )
        await self.db.commit()
        async with self.db.execute("SELECT * FROM reviews WHERE id = ?", (cur.lastrowid,)) as c:
            return self._review(await c.fetchone())

    @_serialized
    async def review_get(self, id: int) -> dict | None:
        async with self.db.execute("SELECT * FROM reviews WHERE id = ?", (id,)) as cur:
            row = await cur.fetchone()
        return self._review(row) if row is not None else None

    @_serialized
    async def review_for(self, kind: str, ref: int) -> dict | None:
        async with self.db.execute(
            "SELECT * FROM reviews WHERE kind = ? AND ref = ? ORDER BY id DESC LIMIT 1", (kind, ref)
        ) as cur:
            row = await cur.fetchone()
        return self._review(row) if row is not None else None

    @_serialized
    async def review_set(self, id: int, **fields: Any) -> dict:
        unknown = set(fields) - self._REVIEW_FIELDS
        if unknown:
            raise ValueError(f"unknown review fields: {sorted(unknown)}")
        if "state" in fields and fields["state"] not in REVIEW_STATES:
            raise ValueError(f"unknown review state: {fields['state']!r}")
        for key in ("reasons", "flags"):
            if key in fields:
                fields[key] = json.dumps(fields[key] or [])
        if fields:
            await self.db.execute(
                f"UPDATE reviews SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?", (*fields.values(), id)
            )
            await self.db.commit()
        async with self.db.execute("SELECT * FROM reviews WHERE id = ?", (id,)) as cur:
            row = await cur.fetchone()
        if row is None:
            raise KeyError(id)
        return self._review(row)

    @_serialized
    async def review_move(self, id: int, from_state: str, to_state: str, **fields: Any) -> bool:
        """Compare-and-set: the review goes from `from_state` to `to_state` (with `fields`) in one
        UPDATE; False, and nothing changed, when it is not in `from_state` (or does not exist)."""
        unknown = set(fields) - (self._REVIEW_FIELDS - {"state"})
        if unknown:
            raise ValueError(f"unknown review fields: {sorted(unknown)}")
        for state in (from_state, to_state):
            if state not in REVIEW_STATES:
                raise ValueError(f"unknown review state: {state!r}")
        for key in ("reasons", "flags"):
            if key in fields:
                fields[key] = json.dumps(fields[key] or [])
        sets = {"state": to_state, **fields}
        cur = await self.db.execute(
            f"UPDATE reviews SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ? AND state = ?",
            (*sets.values(), id, from_state),
        )
        await self.db.commit()
        return cur.rowcount == 1

    @_serialized
    async def reviews_in(self, states: tuple[str, ...], limit: int = 200) -> list[dict]:
        """The newest `limit` reviews in any of `states`."""
        for state in states:
            if state not in REVIEW_STATES:
                raise ValueError(f"unknown review state: {state!r}")
        marks = ", ".join("?" for _ in states)
        async with self.db.execute(
            f"SELECT * FROM reviews WHERE state IN ({marks}) ORDER BY id DESC LIMIT ?", (*states, limit)
        ) as cur:
            return [self._review(r) for r in await cur.fetchall()]

    @_serialized
    async def esc_held_unreviewed(self, before: float, limit: int = 200) -> list[dict]:
        """Open held pages of a proposal, write or test, created before `before`, with no review
        holding their request: waiting, reviewing, or claimed approved/rejected while its decision
        is applied (a crash's claims are startup's); the oldest `limit`."""
        async with self.db.execute(
            "SELECT * FROM escalations e WHERE e.held = 1 AND e.acked_at IS NULL AND e.created < ?"
            " AND e.kind IN ('proposal', 'write', 'test') AND NOT EXISTS (SELECT 1 FROM reviews r"
            " WHERE r.kind = e.kind AND r.ref = e.ref AND r.state IN ('waiting', 'reviewing', 'approved', 'rejected'))"
            " ORDER BY e.id LIMIT ?", (before, limit)
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def review_endings(self, slug: str, since: float) -> dict[str, int]:
        """How many reviews of this workflow created at or after `since` ended rejected, and how many
        passed on the reviewer's own `pass` (not a pass TeamAI made: a packet that could not be built,
        a reviewer that failed, a request that changed): {"rejected": n, "passed": m}. One aggregate."""
        async with self.db.execute(
            "SELECT state, COUNT(*) AS n FROM reviews WHERE workflow_slug = ? AND created >= ?"
            " AND (state = 'rejected' OR (state = 'passed' AND own_pass = 1)) GROUP BY state", (slug, since),
        ) as cur:
            counts = {r["state"]: r["n"] for r in await cur.fetchall()}
        return {"rejected": counts.get("rejected", 0), "passed": counts.get("passed", 0)}

    @_serialized
    async def reviews_open(self) -> list[dict]:
        async with self.db.execute(
            "SELECT * FROM reviews WHERE state IN ('waiting', 'reviewing') ORDER BY id"
        ) as cur:
            return [self._review(r) for r in await cur.fetchall()]

    @_serialized
    async def reviews_recent(self, limit: int = 100) -> list[dict]:
        async with self.db.execute("SELECT * FROM reviews ORDER BY id DESC LIMIT ?", (limit,)) as cur:
            return [self._review(r) for r in await cur.fetchall()]

    @_serialized
    async def budget_ping_add(self, run_id: str, slug: str, budget_usd: float, now: float) -> int:
        cur = await self.db.execute(
            "INSERT INTO budget_pings (run_id, workflow_slug, budget_usd, created) VALUES (?, ?, ?, ?)",
            (run_id, slug, budget_usd, now),
        )
        await self.db.commit()
        return cur.lastrowid

    @_serialized
    async def budget_ping_get(self, id: int) -> dict | None:
        async with self.db.execute("SELECT * FROM budget_pings WHERE id = ?", (id,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    @_serialized
    async def budget_pings_for_run(self, run_id: str) -> list[dict]:
        async with self.db.execute("SELECT * FROM budget_pings WHERE run_id = ? ORDER BY id", (run_id,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def budget_pings_open(self) -> list[dict]:
        async with self.db.execute("SELECT * FROM budget_pings WHERE status = 'open' ORDER BY id") as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def budget_ping_settle(self, id: int, status: str, via: str, at: float) -> bool:
        """Move an open ping to its outcome; False when it is no longer open (only one caller wins)."""
        cur = await self.db.execute(
            "UPDATE budget_pings SET status = ?, via = ?, answered = ? WHERE id = ? AND status = 'open'",
            (status, via, at, id),
        )
        await self.db.commit()
        return cur.rowcount == 1

    @_serialized
    async def agent_profile_get(self, name: str):
        async with self.db.execute("SELECT * FROM agent_profiles WHERE name = ?", (name,)) as cur:
            row = await cur.fetchone()
        return Profile(name=row["name"], actions=json.loads(row["actions"]), tools=json.loads(row["tools"])) if row is not None else None

    @_serialized
    async def agent_profiles_list(self) -> list:
        async with self.db.execute("SELECT * FROM agent_profiles ORDER BY name") as cur:
            return [Profile(name=r["name"], actions=json.loads(r["actions"]), tools=json.loads(r["tools"])) for r in await cur.fetchall()]

    @_serialized
    async def agent_profile_put(self, profile) -> None:
        await self.db.execute(
            "INSERT INTO agent_profiles (name, actions, tools, updated) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(name) DO UPDATE SET actions = excluded.actions, tools = excluded.tools,"
            " updated = excluded.updated",
            (profile.name, json.dumps(profile.actions), json.dumps(profile.tools), time.time()),
        )
        await self.db.commit()

    @_serialized
    async def agent_profile_delete(self, name: str) -> None:
        await self.db.execute("DELETE FROM agent_profiles WHERE name = ?", (name,))
        await self.db.commit()

    @_serialized
    async def package_add(self, record) -> None:
        await self.db.execute(
            "INSERT INTO packages (slug, version, revision, built_at, size, manifest) VALUES (?, ?, ?, ?, ?, ?)",
            (record.slug, record.version, record.revision, record.built_at, record.size,
             json.dumps(record.manifest, sort_keys=True)),
        )
        await self.db.commit()

    @staticmethod
    def _package(row) -> dict:
        return {"slug": row["slug"], "version": row["version"], "revision": row["revision"],
                "built_at": row["built_at"], "size": row["size"], "manifest": json.loads(row["manifest"])}

    @_serialized
    async def packages_list(self, slug: str | None = None) -> list[dict]:
        """Newest first; one workflow's when `slug` is given."""
        sql, args = "SELECT * FROM packages", ()
        if slug is not None:
            sql, args = sql + " WHERE slug = ?", (slug,)
        async with self.db.execute(sql + " ORDER BY built_at DESC, version DESC", args) as cur:
            return [self._package(r) for r in await cur.fetchall()]

    @_serialized
    async def package_get(self, slug: str, version: int) -> dict | None:
        async with self.db.execute("SELECT * FROM packages WHERE slug = ? AND version = ?", (slug, version)) as cur:
            row = await cur.fetchone()
        return self._package(row) if row is not None else None

    @_serialized
    async def package_next_version(self, slug: str) -> int:
        async with self.db.execute("SELECT MAX(version) AS v FROM packages WHERE slug = ?", (slug,)) as cur:
            row = await cur.fetchone()
        return (row["v"] or 0) + 1

    _INSTANCE_FIELDS = frozenset({"version", "interval_s", "last_beat_at", "last_ok_at", "state", "incident_at",
                                  "incident_event_at", "failures"})

    @_serialized
    async def package_instance_add(self, name: str, slug: str, version: int, created_at: float,
                                   interval_s: float = 300) -> bool:
        """False when the name is taken."""
        cur = await self.db.execute(
            "INSERT OR IGNORE INTO package_instances (name, slug, version, interval_s, created_at)"
            " VALUES (?, ?, ?, ?, ?)", (name, slug, version, interval_s, created_at),
        )
        await self.db.commit()
        return cur.rowcount == 1

    @_serialized
    async def package_instance_get(self, name: str) -> dict | None:
        async with self.db.execute("SELECT * FROM package_instances WHERE name = ?", (name,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    @_serialized
    async def package_instances_list(self) -> list[dict]:
        async with self.db.execute("SELECT * FROM package_instances ORDER BY name") as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def package_instance_update(self, name: str, **fields: Any) -> None:
        unknown = set(fields) - self._INSTANCE_FIELDS
        if unknown:
            raise ValueError(f"unknown package instance fields: {sorted(unknown)}")
        if not fields:
            return
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self.db.execute(f"UPDATE package_instances SET {sets} WHERE name = ?", (*fields.values(), name))
        await self.db.commit()

    @_serialized
    async def package_instance_delete(self, name: str) -> bool:
        """False when there was no such instance."""
        await self.db.execute("DELETE FROM package_health_ids WHERE name = ?", (name,))
        cur = await self.db.execute("DELETE FROM package_instances WHERE name = ?", (name,))
        await self.db.commit()
        return cur.rowcount == 1

    _SERVER_COLS = ("name", "address", "port", "state", "host_key", "fingerprint", "teamai_url", "helper",
                    "created_at")
    _SERVER_UPDATE = frozenset(_SERVER_COLS) - {"name", "created_at"}
    _DEPLOYMENT_COLS = ("server", "slug", "version", "previous", "port", "listen_tailnet", "instance", "agents",
                        "state", "step", "error", "log", "updated_at", "healthy_version", "local_keys")
    _DEPLOYMENT_UPDATE = frozenset(_DEPLOYMENT_COLS) - {"server", "slug"}
    _DEPLOYMENT_JSON = ("agents", "log", "local_keys")

    @staticmethod
    def _deployment_row(row) -> dict:
        d = dict(row)
        d["agents"] = json.loads(d["agents"]) if d["agents"] else None
        d["log"] = json.loads(d["log"]) if d["log"] else []
        d["local_keys"] = json.loads(d["local_keys"]) if d["local_keys"] else []
        return d

    @_serialized
    async def deploy_server_put(self, row: dict) -> None:
        data = {c: row.get(c) for c in self._SERVER_COLS}
        data["state"] = data["state"] or "new"
        await self.db.execute(
            f"INSERT OR REPLACE INTO deploy_servers ({', '.join(self._SERVER_COLS)})"
            f" VALUES ({', '.join('?' * len(self._SERVER_COLS))})", tuple(data.values()))
        await self.db.commit()

    @_serialized
    async def deploy_server_get(self, name: str) -> dict | None:
        async with self.db.execute("SELECT * FROM deploy_servers WHERE name = ?", (name,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    @_serialized
    async def deploy_servers_list(self) -> list[dict]:
        async with self.db.execute("SELECT * FROM deploy_servers ORDER BY name") as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def deploy_server_update(self, name: str, **fields: Any) -> None:
        unknown = set(fields) - self._SERVER_UPDATE
        if unknown:
            raise ValueError(f"unknown deploy server fields: {sorted(unknown)}")
        if not fields:
            return
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self.db.execute(f"UPDATE deploy_servers SET {sets} WHERE name = ?", (*fields.values(), name))
        await self.db.commit()

    @_serialized
    async def deploy_server_delete(self, name: str) -> bool:
        """False when there was no such server; ValueError while it still has deployments."""
        async with self.db.execute("SELECT COUNT(*) AS n FROM deployments WHERE server = ?", (name,)) as cur:
            if (await cur.fetchone())["n"]:
                raise ValueError(f"server {name!r} still has deployments")
        cur = await self.db.execute("DELETE FROM deploy_servers WHERE name = ?", (name,))
        await self.db.execute("DELETE FROM deploy_server_services WHERE server = ?", (name,))
        await self.db.execute("DELETE FROM deploy_server_folders WHERE server = ?", (name,))
        await self.db.commit()
        return cur.rowcount == 1

    @_serialized
    async def deploy_server_services(self, server: str) -> list[dict]:
        async with self.db.execute(
                "SELECT id, address, takes_key, absent FROM deploy_server_services WHERE server = ? ORDER BY id",
                (server,)) as cur:
            return [{**dict(r), "takes_key": bool(r["takes_key"]), "absent": bool(r["absent"])}
                    for r in await cur.fetchall()]

    @_serialized
    async def deploy_server_service_put(self, server: str, entry: dict) -> None:
        await self.db.execute(
            "INSERT OR REPLACE INTO deploy_server_services (server, id, address, takes_key, absent)"
            " VALUES (?, ?, ?, ?, ?)",
            (server, entry["id"], entry.get("address"), int(bool(entry.get("takes_key"))),
             int(bool(entry.get("absent")))))
        await self.db.commit()

    @_serialized
    async def deploy_server_service_delete(self, server: str, id: str) -> bool:
        cur = await self.db.execute("DELETE FROM deploy_server_services WHERE server = ? AND id = ?", (server, id))
        await self.db.commit()
        return cur.rowcount == 1

    @_serialized
    async def deploy_server_folders(self, server: str) -> list[dict]:
        async with self.db.execute(
                "SELECT name, path FROM deploy_server_folders WHERE server = ? ORDER BY name", (server,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def deploy_server_folder_put(self, server: str, entry: dict) -> None:
        await self.db.execute("INSERT OR REPLACE INTO deploy_server_folders (server, name, path) VALUES (?, ?, ?)",
                              (server, entry["name"], entry["path"]))
        await self.db.commit()

    @_serialized
    async def deploy_server_folder_delete(self, server: str, name: str) -> bool:
        cur = await self.db.execute("DELETE FROM deploy_server_folders WHERE server = ? AND name = ?", (server, name))
        await self.db.commit()
        return cur.rowcount == 1

    @_serialized
    async def deployment_get(self, server: str, slug: str) -> dict | None:
        async with self.db.execute("SELECT * FROM deployments WHERE server = ? AND slug = ?",
                                   (server, slug)) as cur:
            row = await cur.fetchone()
        return self._deployment_row(row) if row is not None else None

    @_serialized
    async def deployments_list(self, server: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM deployments", ()
        if server is not None:
            sql, args = sql + " WHERE server = ?", (server,)
        async with self.db.execute(sql + " ORDER BY server, slug", args) as cur:
            return [self._deployment_row(r) for r in await cur.fetchall()]

    @_serialized
    async def deployment_put(self, row: dict) -> None:
        data = {c: row.get(c) for c in self._DEPLOYMENT_COLS}
        data["listen_tailnet"] = int(bool(data["listen_tailnet"]))
        data["agents"] = json.dumps(data["agents"]) if data["agents"] is not None else None
        data["log"] = json.dumps(data["log"] or [])
        data["local_keys"] = json.dumps(data["local_keys"] or [])
        data["updated_at"] = data["updated_at"] if data["updated_at"] is not None else time.time()
        await self.db.execute(
            f"INSERT OR REPLACE INTO deployments ({', '.join(self._DEPLOYMENT_COLS)})"
            f" VALUES ({', '.join('?' * len(self._DEPLOYMENT_COLS))})", tuple(data.values()))
        await self.db.commit()

    @_serialized
    async def deployment_update(self, server: str, slug: str, **fields: Any) -> None:
        unknown = set(fields) - self._DEPLOYMENT_UPDATE
        if unknown:
            raise ValueError(f"unknown deployment fields: {sorted(unknown)}")
        fields = dict(fields)
        for k in self._DEPLOYMENT_JSON:
            if k in fields and fields[k] is not None:
                fields[k] = json.dumps(fields[k])
        if "listen_tailnet" in fields:
            fields["listen_tailnet"] = int(bool(fields["listen_tailnet"]))
        fields.setdefault("updated_at", time.time())
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self.db.execute(f"UPDATE deployments SET {sets} WHERE server = ? AND slug = ?",
                              (*fields.values(), server, slug))
        await self.db.commit()

    @_serialized
    async def deployment_delete(self, server: str, slug: str) -> bool:
        cur = await self.db.execute("DELETE FROM deployments WHERE server = ? AND slug = ?", (server, slug))
        await self.db.commit()
        return cur.rowcount == 1

    @_serialized
    async def deploy_servers_setup_old(self, helper: int) -> int:
        """A server's state is stored when it is tested. After TeamAI's deploy command moved to
        version `helper`, a server last seen connected with an older one needs its setup re-run."""
        cur = await self.db.execute(
            "UPDATE deploy_servers SET state = 'setup_old' WHERE state = 'connected' AND helper < ?", (helper,))
        await self.db.commit()
        return cur.rowcount

    @_serialized
    async def deployments_interrupted(self) -> int:
        """Whatever was in flight when TeamAI stopped did not finish: it failed."""
        now = time.time()
        cur = await self.db.execute(
            "UPDATE deployments SET state = 'failed', error = ?, updated_at = ?"
            " WHERE state IN ('deploying', 'updating', 'removing')", (INTERRUPTED, now))
        n = cur.rowcount
        cur = await self.db.execute(
            "UPDATE deployments SET state = 'failed', error = ?, updated_at = ?"
            " WHERE state = 'pushing'", (INTERRUPTED_PUSH, now))
        n += cur.rowcount
        cur = await self.db.execute(
            "UPDATE deployments SET state = 'failed', error = ?, updated_at = ?"
            " WHERE state IN ('stopping', 'starting')", (INTERRUPTED_SERVICE, now))
        await self.db.commit()
        return n + cur.rowcount

    @_serialized
    async def deploy_ports(self, server: str) -> set[int]:
        async with self.db.execute("SELECT port FROM deployments WHERE server = ? AND port IS NOT NULL",
                                   (server,)) as cur:
            return {r["port"] for r in await cur.fetchall()}

    @_serialized
    async def package_health_id_take(self, name: str, id: str) -> bool:
        """Remember a health post id; False when it was already taken. The newest
        PACKAGE_HEALTH_IDS_KEEP ids per instance are kept."""
        cur = await self.db.execute("INSERT OR IGNORE INTO package_health_ids (name, id, at) VALUES (?, ?, ?)",
                                    (name, id, time.time()))
        if cur.rowcount != 1:
            return False
        await self.db.execute(
            "DELETE FROM package_health_ids WHERE name = ? AND id NOT IN"
            " (SELECT id FROM package_health_ids WHERE name = ? ORDER BY at DESC, rowid DESC LIMIT ?)",
            (name, name, PACKAGE_HEALTH_IDS_KEEP),
        )
        await self.db.commit()
        return True

    @_serialized
    async def package_health_id_release(self, name: str, id: str) -> None:
        """A post that could not be handled is not taken: the package may send it again."""
        await self.db.execute("DELETE FROM package_health_ids WHERE name = ? AND id = ?", (name, id))
        await self.db.commit()

    @staticmethod
    def _webhook(row) -> dict:
        return {"name": row["name"], "slug": row["slug"], "enabled": bool(row["enabled"]),
                "created_at": row["created_at"]}

    @_serialized
    async def webhook_put(self, name: str, slug: str, enabled: bool) -> None:
        await self.db.execute(
            "INSERT INTO webhooks (name, slug, enabled, created_at) VALUES (?, ?, ?, ?)"
            " ON CONFLICT(name) DO UPDATE SET slug = excluded.slug, enabled = excluded.enabled",
            (name, slug, int(enabled), time.time()),
        )
        await self.db.commit()

    @_serialized
    async def webhook_get(self, name: str) -> dict | None:
        async with self.db.execute("SELECT * FROM webhooks WHERE name = ?", (name,)) as cur:
            row = await cur.fetchone()
        return self._webhook(row) if row is not None else None

    @_serialized
    async def webhooks_list(self, slug: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM webhooks", ()
        if slug is not None:
            sql, args = sql + " WHERE slug = ?", (slug,)
        async with self.db.execute(sql + " ORDER BY name", args) as cur:
            return [self._webhook(r) for r in await cur.fetchall()]

    @_serialized
    async def webhook_delete(self, name: str) -> None:
        await self.db.execute("DELETE FROM webhook_posts WHERE name = ?", (name,))
        await self.db.execute("DELETE FROM webhooks WHERE name = ?", (name,))
        await self.db.commit()

    @_serialized
    async def webhooks_rename_workflow(self, old: str, new: str) -> None:
        await self.db.execute("UPDATE webhooks SET slug = ? WHERE slug = ?", (new, old))
        await self.db.commit()

    @_serialized
    async def webhooks_delete_workflow(self, slug: str) -> list[str]:
        async with self.db.execute("SELECT name FROM webhooks WHERE slug = ? ORDER BY name", (slug,)) as cur:
            names = [r["name"] for r in await cur.fetchall()]
        for name in names:
            await self.db.execute("DELETE FROM webhook_posts WHERE name = ?", (name,))
        await self.db.execute("DELETE FROM webhooks WHERE slug = ?", (slug,))
        # A deleted workflow keeps its rows, so a live incident is closed here, by the owner's delete.
        await self.db.execute(
            "UPDATE incidents SET state = 'closed', closed = ?, closed_by = 'owner'"
            " WHERE workflow_slug = ? AND state IN ('open', 'handed')", (time.time(), slug))
        await self.db.commit()
        return names

    @_serialized
    async def webhook_post_add(self, name: str, status: int, outcome: str, run_id: str | None) -> None:
        """Log a post. A refusal (status 400 and up) with the status and outcome of an earlier row bumps
        that row's count and time instead: refusals have few distinct outcomes, so a flood of bad posts
        fills a few rows and cannot push the started ones out of the log."""
        async with self.db.execute("SELECT MAX(at) AS at FROM webhook_posts WHERE name = ?", (name,)) as cur:
            latest = (await cur.fetchone())["at"]
        at = time.time() if latest is None else max(time.time(), latest + 1e-6)  # newest is strictly last
        if status >= 400:
            async with self.db.execute(
                "SELECT id FROM webhook_posts WHERE name = ? AND status = ? AND outcome = ? AND run_id IS NULL"
                " ORDER BY at DESC, id DESC LIMIT 1", (name, status, outcome),
            ) as cur:
                same = await cur.fetchone()
            if same is not None:
                await self.db.execute("UPDATE webhook_posts SET at = ?, count = count + 1 WHERE id = ?",
                                      (at, same["id"]))
                await self.db.commit()
                return
        await self.db.execute(
            "INSERT INTO webhook_posts (name, at, status, outcome, run_id) VALUES (?, ?, ?, ?, ?)",
            (name, at, status, outcome, run_id),
        )
        await self.db.execute(
            "DELETE FROM webhook_posts WHERE name = ? AND id NOT IN"
            " (SELECT id FROM webhook_posts WHERE name = ? ORDER BY at DESC, id DESC LIMIT ?)",
            (name, name, WEBHOOK_LOG_KEEP),
        )
        await self.db.commit()

    @_serialized
    async def webhook_post_id_get(self, name: str, post_id: str) -> str | None:
        """The run a post id started, or None when the id is new."""
        async with self.db.execute("SELECT run_id FROM webhook_post_ids WHERE name = ? AND post_id = ?",
                                   (name, post_id)) as cur:
            row = await cur.fetchone()
        return None if row is None else row["run_id"]

    @_serialized
    async def signed_posts(self) -> dict[tuple[str, str], float]:
        """The signed posts taken and still fresh, as hooks_common.take keeps them: a restart forgets none."""
        async with self.db.execute("SELECT name, signature, expires FROM signed_posts WHERE expires >= ?"
                                   " ORDER BY expires", (time.time(),)) as cur:
            return {(r["name"], r["signature"]): r["expires"] async for r in cur}

    @_serialized
    async def signed_post_add(self, name: str, signature: str, expires: float) -> None:
        await self.db.execute("DELETE FROM signed_posts WHERE expires < ?", (time.time(),))
        await self.db.execute("INSERT OR REPLACE INTO signed_posts (name, signature, expires) VALUES (?, ?, ?)",
                              (name, signature, expires))
        await self.db.commit()

    @_serialized
    async def signed_post_forget(self, name: str, signature: str) -> None:
        await self.db.execute("DELETE FROM signed_posts WHERE name = ? AND signature = ?", (name, signature))
        await self.db.commit()

    @_serialized
    async def webhook_post_id_add(self, name: str, post_id: str, run_id: str) -> None:
        """Remember that post_id started run_id; the newest WEBHOOK_POST_IDS_KEEP ids per name are kept."""
        await self.db.execute("INSERT OR REPLACE INTO webhook_post_ids (name, post_id, run_id, at) VALUES (?, ?, ?, ?)",
                              (name, post_id, run_id, time.time()))
        await self.db.execute(
            "DELETE FROM webhook_post_ids WHERE name = ? AND post_id NOT IN"
            " (SELECT post_id FROM webhook_post_ids WHERE name = ? ORDER BY at DESC, rowid DESC LIMIT ?)",
            (name, name, WEBHOOK_POST_IDS_KEEP),
        )
        await self.db.commit()

    @_serialized
    async def webhook_posts(self, name: str) -> list[dict]:
        async with self.db.execute("SELECT * FROM webhook_posts WHERE name = ? ORDER BY at DESC, id DESC",
                                   (name,)) as cur:
            return [{"at": r["at"], "status": r["status"], "outcome": r["outcome"], "run_id": r["run_id"],
                     "count": r["count"]}
                    for r in await cur.fetchall()]

    _TEST_JSON = ("body", "outputs", "checks", "reached", "granted", "written")
    _TEST_FIELDS = frozenset({"spec_hash", "status", "run_id", "outputs", "checks", "reached", "log", "error",
                              "cost", "decided_at", "via", "finished_at", "granted", "written"})

    @classmethod
    def _test_row(cls, row: aiosqlite.Row) -> dict:
        out = dict(row)
        for key in cls._TEST_JSON:
            out[key] = _loads(out[key])
        return out

    @_serialized
    async def test_add(self, slug: str, body: dict, spec_hash: str | None, status: str) -> int:
        cur = await self.db.execute(
            "INSERT INTO node_tests (workflow_slug, body, spec_hash, status, created) VALUES (?, ?, ?, ?, ?)",
            (slug, json.dumps(body), spec_hash, status, time.time()),
        )
        await self.db.commit()
        return cur.lastrowid

    @_serialized
    async def test_get(self, id: int) -> dict | None:
        async with self.db.execute("SELECT * FROM node_tests WHERE id = ?", (id,)) as cur:
            row = await cur.fetchone()
        return self._test_row(row) if row is not None else None

    @_serialized
    async def test_list(self, slug: str, limit: int = 20) -> list[dict]:
        """Newest first."""
        async with self.db.execute(
            "SELECT * FROM node_tests WHERE workflow_slug = ? ORDER BY id DESC LIMIT ?", (slug, limit)
        ) as cur:
            return [self._test_row(r) for r in await cur.fetchall()]

    @_serialized
    async def test_waiting(self) -> list[dict]:
        """Every test waiting for the owner, newest first, across workflows."""
        async with self.db.execute("SELECT * FROM node_tests WHERE status = 'waiting' ORDER BY id DESC") as cur:
            return [self._test_row(r) for r in await cur.fetchall()]

    @_serialized
    async def test_update(self, id: int, **fields: Any) -> None:
        unknown = set(fields) - self._TEST_FIELDS
        if unknown:
            raise ValueError(f"unknown node test fields: {sorted(unknown)}")
        if not fields:
            return
        values = [json.dumps(v) if k in self._TEST_JSON else v for k, v in fields.items()]
        sets = ", ".join(f"{k} = ?" for k in fields)
        await self.db.execute(f"UPDATE node_tests SET {sets} WHERE id = ?", (*values, id))
        await self.db.commit()

    @_serialized
    async def test_prune(self, before: float, keep: set[int]) -> int:
        """Delete the tests created before `before` whose ids are not in `keep`; how many went."""
        marks = ", ".join("?" * len(keep))
        sql = "DELETE FROM node_tests WHERE created < ?" + (f" AND id NOT IN ({marks})" if keep else "")
        cur = await self.db.execute(sql, (before, *keep))
        await self.db.commit()
        return cur.rowcount

    @_serialized
    async def test_end_running(self, error: str) -> list[dict]:
        """At boot: no test run survives a restart. Every running test ends as an error; returns
        the ended ones (id, workflow_slug, run_id)."""
        async with self.db.execute(
            "UPDATE node_tests SET status = 'error', error = ?, finished_at = ? WHERE status = 'running'"
            " RETURNING id, workflow_slug, run_id", (error, time.time()),
        ) as cur:
            ended = [dict(r) for r in await cur.fetchall()]
        await self.db.commit()
        return sorted(ended, key=lambda r: r["id"])

    @_serialized
    async def test_open_count(self, slug: str) -> int:
        async with self.db.execute(
            "SELECT COUNT(*) FROM node_tests WHERE workflow_slug = ? AND status IN ('waiting', 'running')", (slug,)
        ) as cur:
            return (await cur.fetchone())[0]

    _POD_FIELDS = frozenset({"pod_id", "status", "rate", "started_at", "stopped_at", "counted", "billed",
                             "settled", "stop_failing_since", "paged", "last_error", "bill_amount",
                             "bill_read_at"})

    @_serialized
    async def pod_add(self, run_id: str, slug: str, node_id: str, iteration: int | None, service: str,
                      provider: str, status: str, started_at: float) -> int:
        cur = await self.db.execute(
            "INSERT INTO pods (run_id, workflow_slug, node_id, iteration, service, provider, status, started_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, slug, node_id, iteration, service, provider, status, started_at),
        )
        await self.db.commit()
        return cur.lastrowid

    @_serialized
    async def pod_get(self, id: int) -> dict | None:
        async with self.db.execute("SELECT * FROM pods WHERE id = ?", (id,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    @_serialized
    async def pod_by_pod_id(self, pod_id: str) -> dict | None:
        async with self.db.execute("SELECT * FROM pods WHERE pod_id = ? ORDER BY id DESC", (pod_id,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    @_serialized
    async def pod_update(self, id: int, *, when_status: str | None = None, **fields: Any) -> bool:
        """Set the fields; with `when_status`, only if the record still has that status. True if it changed."""
        unknown = set(fields) - self._POD_FIELDS
        if unknown:
            raise ValueError(f"unknown pod fields: {sorted(unknown)}")
        if not fields:
            return False
        sets = ", ".join(f"{k} = ?" for k in fields)
        sql, args = f"UPDATE pods SET {sets} WHERE id = ?", [*fields.values(), id]
        if when_status is not None:
            sql, args = sql + " AND status = ?", [*args, when_status]
        cur = await self.db.execute(sql, args)
        await self.db.commit()
        return cur.rowcount == 1

    @_serialized
    async def pod_charge(
        self, id: int, *, counted_was: float, counted: float, billed: float | None = None, settle: bool = False,
        cost: tuple[str, str, int, str, float, float] | None = None, warning: str | None = None,
    ) -> bool:
        """Move a pod's counted amount from `counted_was` to `counted` (optionally recording its bill and
        settling it) and, with `cost` = (run, node, iteration, service, delta, hours added), correct the
        run's cost and the node's line, all in one transaction. Nothing changes, and False is returned, when the
        pod is already settled or its counted amount has moved: so no amount is ever counted twice."""
        sets, args = ["counted = ?"], [counted]
        if billed is not None:
            sets, args = [*sets, "billed = ?"], [*args, billed]
        if settle:
            sets.append("settled = 1")
        cur = await self.db.execute(
            f"UPDATE pods SET {', '.join(sets)} WHERE id = ? AND settled = 0 AND counted = ?",
            (*args, id, counted_was),
        )
        if cur.rowcount != 1:
            await self.db.rollback()
            return False
        if cost is not None:
            run_id, node_id, iteration, service, delta, hours = cost
            await self._adjust_cost(run_id, node_id, iteration, service, delta, None, add_quantity=hours,
                                    warning=warning)
        await self.db.commit()
        return True

    @_serialized
    async def runs_cost_pending(self, run_ids: list[str]) -> set[str]:
        """Those of the runs with a pod whose cost is not settled yet (still an estimate)."""
        if not run_ids:
            return set()
        marks = ", ".join("?" * len(run_ids))
        async with self.db.execute(
            f"SELECT DISTINCT run_id FROM pods WHERE settled = 0 AND run_id IN ({marks})", run_ids
        ) as cur:
            return {r["run_id"] for r in await cur.fetchall()}

    @_serialized
    async def pods_where(self, status: str | tuple[str, ...] | None = None, run_id: str | None = None,
                         settled: bool | None = None) -> list[dict]:
        """Pod records matching every filter given; status may be one status or several."""
        sql, args = "SELECT * FROM pods WHERE 1 = 1", []
        if status is not None:
            statuses = (status,) if isinstance(status, str) else tuple(status)
            sql += f" AND status IN ({', '.join('?' * len(statuses))})"
            args += statuses
        if run_id is not None:
            sql, args = sql + " AND run_id = ?", [*args, run_id]
        if settled is not None:
            sql, args = sql + " AND settled = ?", [*args, int(settled)]
        async with self.db.execute(sql + " ORDER BY id", args) as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def write_approval_add(self, run_id: str, slug: str, node_id: str, iteration: int | None,
                                 inputs: dict) -> int:
        cur = await self.db.execute(
            "INSERT INTO write_approvals (run_id, workflow_slug, node_id, iteration, inputs, created)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (run_id, slug, node_id, iteration, json.dumps(inputs, default=str), time.time()),
        )
        await self.db.commit()
        return cur.lastrowid

    @_serialized
    async def write_approval_get(self, id: int) -> dict | None:
        async with self.db.execute("SELECT * FROM write_approvals WHERE id = ?", (id,)) as cur:
            row = await cur.fetchone()
        return dict(row) if row is not None else None

    @_serialized
    async def write_approvals_open_of_run(self, run_id: str) -> list[dict]:
        """The run's write approvals still pending or approved (not rejected, not cancelled)."""
        async with self.db.execute(
            "SELECT * FROM write_approvals WHERE run_id = ? AND status IN ('pending', 'approved') ORDER BY id",
            (run_id,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    @_serialized
    async def write_approval_decide(self, id: int, approved: bool, reason: str | None, via: str) -> None:
        await self.db.execute(
            "UPDATE write_approvals SET status = ?, reason = ?, decided_at = ?, via = ?"
            " WHERE id = ? AND status = 'pending'",
            ("approved" if approved else "rejected", reason, time.time(), via, id),
        )
        await self.db.commit()

    @_serialized
    async def write_approval_cancel(self, id: int, via: str) -> None:
        """The run ended before anyone decided."""
        await self.db.execute(
            "UPDATE write_approvals SET status = 'cancelled', decided_at = ?, via = ?"
            " WHERE id = ? AND status = 'pending'",
            (time.time(), via, id),
        )
        await self.db.commit()

    @_serialized
    async def proposal_add(self, slug: str, kind: str, body: dict, code: list[str] | None) -> int:
        cur = await self.db.execute(
            "INSERT INTO proposals (workflow_slug, kind, body, code, created) VALUES (?, ?, ?, ?, ?)",
            (slug, kind, json.dumps(body), None if code is None else json.dumps(code), time.time()),
        )
        await self.db.commit()
        return cur.lastrowid

    @_serialized
    async def proposal_get(self, id: int) -> dict | None:
        async with self.db.execute("SELECT * FROM proposals WHERE id = ?", (id,)) as cur:
            row = await cur.fetchone()
        return self._proposal(row) if row is not None else None

    @_serialized
    async def proposal_list(self, slug: str | None = None, status: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM proposals WHERE 1 = 1", []
        if slug is not None:
            sql, args = sql + " AND workflow_slug = ?", [*args, slug]
        if status is not None:
            sql, args = sql + " AND status = ?", [*args, status]
        async with self.db.execute(sql + " ORDER BY id DESC", args) as cur:
            return [self._proposal(r) for r in await cur.fetchall()]

    @_serialized
    async def proposal_set_body(self, id: int, body: dict) -> None:
        """Replace the stored body of a proposal still pending (a master proposal's re-opened page)."""
        await self.db.execute("UPDATE proposals SET body = ? WHERE id = ? AND status = 'pending'",
                              (json.dumps(body), id))
        await self.db.commit()

    @_serialized
    async def proposal_decide(self, id: int, status: str, *, reason: str | None, error: str | None,
                              via: str, result: dict | None) -> bool:
        """Record a decision on a pending or failed proposal; False when it was already decided."""
        cur = await self.db.execute(
            "UPDATE proposals SET status = ?, reason = ?, error = ?, via = ?, result = ?, decided_at = ?"
            " WHERE id = ? AND status IN ('pending', 'failed')",
            (status, reason, error, via, None if result is None else json.dumps(result),
             None if status == "failed" else time.time(), id),
        )
        await self.db.commit()
        return cur.rowcount == 1

    @staticmethod
    def _proposal(row) -> dict:
        out = dict(row)
        for key in ("body", "code", "result"):
            out[key] = None if out[key] is None else json.loads(out[key])
        return out

    @_serialized
    async def runs_prune(self, keep: int) -> int:
        """Delete every ended run older than the newest `keep` runs, with every row keyed by its id
        (events, blobs, steps and their usage, approvals, jobs), and the ended jobs with no run past
        the newest `keep`; returns how many runs went. A live run is never pruned."""
        ended = ",".join("?" * len(_TERMINAL))
        old = (f"SELECT id FROM runs WHERE status IN ({ended}) AND id NOT IN"
               " (SELECT id FROM runs ORDER BY started_at DESC, rowid DESC LIMIT ?)")
        args = (*_TERMINAL, max(keep, 0))
        try:
            for table in _RUN_TABLES:  # every child first: the subquery reads runs, deleted last
                await self.db.execute(f"DELETE FROM {table} WHERE run_id IN ({old})", args)
            cur = await self.db.execute(f"DELETE FROM runs WHERE id IN ({old})", args)
            # A job that never got a run (it could not start) has no run to go with: it stays while it
            # is among the newest `keep` jobs (the one running now counts, as its run does).
            await self.db.execute(
                "DELETE FROM package_jobs WHERE state = 'done' AND run_id IS NULL AND id NOT IN"
                " (SELECT id FROM package_jobs ORDER BY received_at DESC, rowid DESC LIMIT ?)",
                (max(keep, 0),),
            )
            await self.db.commit()
        except BaseException:
            await self.db.rollback()
            raise
        return cur.rowcount

    @_serialized
    async def outbox_add(self, kind: str, destination: str, body: Any, post_id: str, now: float) -> int:
        """A new row to send at once. A heartbeat replaces any pending heartbeat, in the same commit."""
        try:
            if kind == "heartbeat":
                await self.db.execute("DELETE FROM outbox WHERE kind = 'heartbeat'")
            cur = await self.db.execute(
                "INSERT INTO outbox (kind, destination, post_id, body, created_at, next_at) VALUES (?, ?, ?, ?, ?, ?)",
                (kind, destination, post_id, json.dumps(body), now, now))
            await self.db.commit()
        except BaseException:
            await self.db.rollback()
            raise
        return cur.lastrowid

    @_serialized
    async def outbox_rows(self) -> list[dict]:
        """Every row, oldest first."""
        async with self.db.execute("SELECT * FROM outbox ORDER BY created_at, id") as cur:
            return [{**dict(r), "body": json.loads(r["body"])} for r in await cur.fetchall()]

    @_serialized
    async def outbox_state_get(self, key: str) -> float | None:
        async with self.db.execute("SELECT value FROM outbox_state WHERE key = ?", (key,)) as cur:
            row = await cur.fetchone()
        return None if row is None else row["value"]

    @_serialized
    async def outbox_state_set(self, key: str, value: float) -> None:
        await self.db.execute("INSERT OR REPLACE INTO outbox_state (key, value) VALUES (?, ?)", (key, value))
        await self.db.commit()

    @_serialized
    async def outbox_delete(self, id: int) -> None:
        await self.db.execute("DELETE FROM outbox WHERE id = ?", (id,))
        await self.db.commit()

    @_serialized
    async def outbox_failed(self, id: int, next_at: float, error: str) -> None:
        await self.db.execute("UPDATE outbox SET tries = tries + 1, next_at = ?, last_error = ? WHERE id = ?",
                              (next_at, error, id))
        await self.db.commit()

    @staticmethod
    def _job(row) -> dict:
        return {"id": row["id"], "body": json.loads(row["body"]), "received_at": row["received_at"],
                "state": row["state"], "run_id": row["run_id"], "requeues": row["requeues"]}

    @_serialized
    async def package_job_add(self, id: str, body: Any, received_at: float, post_id: str | None = None) -> None:
        """A new queued job; with a post id, the id is remembered in the same commit."""
        try:
            await self.db.execute("INSERT INTO package_jobs (id, body, received_at) VALUES (?, ?, ?)",
                                  (id, json.dumps(body), received_at))
            if post_id is not None:
                await self.db.execute("INSERT OR REPLACE INTO package_post_ids (post_id, job_id, at) VALUES (?, ?, ?)",
                                      (post_id, id, received_at))
                await self.db.execute(
                    "DELETE FROM package_post_ids WHERE post_id NOT IN"
                    " (SELECT post_id FROM package_post_ids ORDER BY at DESC, rowid DESC LIMIT ?)",
                    (PACKAGE_POST_IDS_KEEP,))
            await self.db.commit()
        except BaseException:
            await self.db.rollback()
            raise

    @_serialized
    async def package_post_id_get(self, post_id: str) -> str | None:
        """The job a post id queued, or None when the id is new."""
        async with self.db.execute("SELECT job_id FROM package_post_ids WHERE post_id = ?", (post_id,)) as cur:
            row = await cur.fetchone()
        return None if row is None else row["job_id"]

    @_serialized
    async def package_job_get(self, id: str) -> dict | None:
        async with self.db.execute("SELECT * FROM package_jobs WHERE id = ?", (id,)) as cur:
            row = await cur.fetchone()
        return None if row is None else self._job(row)

    @_serialized
    async def package_jobs(self, state: str) -> list[dict]:
        """The jobs in this state, oldest first."""
        async with self.db.execute("SELECT * FROM package_jobs WHERE state = ? ORDER BY received_at, rowid",
                                   (state,)) as cur:
            return [self._job(r) for r in await cur.fetchall()]

    @_serialized
    async def package_jobs_count(self, state: str) -> int:
        async with self.db.execute("SELECT COUNT(*) AS n FROM package_jobs WHERE state = ?", (state,)) as cur:
            return (await cur.fetchone())["n"]

    @_serialized
    async def package_job_set(self, id: str, state: str, run_id: str | None = None) -> None:
        """A new state; a run id given is kept, one left out keeps the job's own."""
        await self.db.execute("UPDATE package_jobs SET state = ?, run_id = COALESCE(?, run_id) WHERE id = ?",
                              (state, run_id, id))
        await self.db.commit()

    @_serialized
    async def package_job_requeue(self, id: str) -> None:
        """Queued again with no run: its next run is a new one. Its body and post id stay; the requeue
        is counted."""
        await self.db.execute("UPDATE package_jobs SET state = 'queued', run_id = NULL, requeues = requeues + 1"
                              " WHERE id = ?", (id,))
        await self.db.commit()

    async def _incident_dict(self, row) -> dict:
        inc = dict(row)
        inc["slug"] = inc.pop("workflow_slug")
        inc["fix_pending"] = bool(inc["fix_pending"])
        inc["armed"] = bool(inc["armed"])
        async with self.db.execute(
            "SELECT id, at, kind, text, run_id FROM incident_notes WHERE incident_id = ? ORDER BY id",
            (inc["id"],),
        ) as cur:
            inc["notes"] = [dict(r) for r in await cur.fetchall()]
        return inc

    @_serialized
    async def incident_open(self, slug: str) -> dict | None:
        async with self.db.execute(
            "SELECT * FROM incidents WHERE workflow_slug = ? AND state IN ('open', 'handed')"
            " ORDER BY id DESC LIMIT 1", (slug,),
        ) as cur:
            row = await cur.fetchone()
        return await self._incident_dict(row) if row is not None else None

    @_serialized
    async def incident_create(self, slug: str, run_id: str) -> dict:
        cur = await self.db.execute(
            "INSERT INTO incidents (workflow_slug, opened, run_id) VALUES (?, ?, ?)", (slug, time.time(), run_id))
        await self.db.commit()
        async with self.db.execute("SELECT * FROM incidents WHERE id = ?", (cur.lastrowid,)) as c2:
            row = await c2.fetchone()
        return await self._incident_dict(row)

    @_serialized
    async def incident_add_attempt(self, id: int) -> int:
        await self.db.execute("UPDATE incidents SET attempts = attempts + 1, fix_pending = 0 WHERE id = ?", (id,))
        await self.db.commit()
        async with self.db.execute("SELECT attempts FROM incidents WHERE id = ?", (id,)) as cur:
            return (await cur.fetchone())["attempts"]

    @_serialized
    async def incident_failed(self, id: int) -> int:
        await self.db.execute("UPDATE incidents SET failures = failures + 1 WHERE id = ?", (id,))
        await self.db.commit()
        async with self.db.execute("SELECT failures FROM incidents WHERE id = ?", (id,)) as cur:
            return (await cur.fetchone())["failures"]

    @_serialized
    async def incident_set(self, id: int, *, fix_pending: bool | None = None, armed: bool | None = None) -> None:
        if fix_pending is not None:
            await self.db.execute("UPDATE incidents SET fix_pending = ? WHERE id = ?", (int(fix_pending), id))
        if armed is not None:
            await self.db.execute("UPDATE incidents SET armed = ? WHERE id = ?", (int(armed), id))
        await self.db.commit()

    @_serialized
    async def incident_note_add(self, id: int, kind: str, text: str, run_id: str | None = None) -> dict:
        now = time.time()
        cur = await self.db.execute(
            "INSERT INTO incident_notes (incident_id, at, kind, text, run_id) VALUES (?, ?, ?, ?, ?)",
            (id, now, kind, text, run_id))
        await self.db.commit()
        return {"id": cur.lastrowid, "at": now, "kind": kind, "text": text, "run_id": run_id}

    @_serialized
    async def incident_hand(self, id: int, reason: str) -> bool:
        cur = await self.db.execute(
            "UPDATE incidents SET state = 'handed', reason = ? WHERE id = ? AND state = 'open'", (reason, id))
        await self.db.commit()
        return cur.rowcount > 0

    @_serialized
    async def incident_close(self, id: int, by: str) -> bool:
        cur = await self.db.execute(
            "UPDATE incidents SET state = 'closed', closed = ?, closed_by = ?"
            " WHERE id = ? AND state IN ('open', 'handed')", (time.time(), by, id))
        await self.db.commit()
        return cur.rowcount > 0

    @_serialized
    async def incidents_arm_open(self) -> int:
        """Every open incident sends its next notice: the super-operator has just started."""
        cur = await self.db.execute("UPDATE incidents SET armed = 1 WHERE state = 'open'")
        await self.db.commit()
        return cur.rowcount

    @_serialized
    async def incidents_handed_count(self) -> int:
        async with self.db.execute("SELECT COUNT(*) FROM incidents WHERE state = 'handed'") as cur:
            return (await cur.fetchone())[0]

    @_serialized
    async def incidents_list(self, closed_limit: int = 20) -> list[dict]:
        async with self.db.execute(
            "SELECT * FROM incidents WHERE state IN ('open', 'handed') ORDER BY opened DESC, id DESC") as cur:
            rows = list(await cur.fetchall())
        async with self.db.execute(
            "SELECT * FROM incidents WHERE state = 'closed' ORDER BY closed DESC, id DESC LIMIT ?",
            (closed_limit,)) as cur:
            rows += list(await cur.fetchall())
        return [await self._incident_dict(r) for r in rows]

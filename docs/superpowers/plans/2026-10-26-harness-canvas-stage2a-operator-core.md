# Harness Canvas Stage 2a (Operator Core) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The owner logs in with a printed URL, starts a resident Claude Code session (the operator) from a node on the canvas, talks to it in a terminal pane, watches it add and wire nodes live, wires a node into it, runs, sees the session wake on the value, and sees the run wait until the operator emits or says it is done; a mode switch the operator cannot flip refuses every write it makes.

**Architecture:** The backend gains an identity layer (owner / operator / nobody, token-based, loopback no longer trusted), a per-workflow operator mode enforced on every mutating route, an `operator` node whose arrivals are delivered to the session through a persisted wake queue and a hand-written stdio MCP server that doubles as a Claude Code channel, a PTY launcher with a terminal WebSocket, a `revision` counter with 409 on stale saves and a workflow WebSocket for live sync, and an explicit apply-to-run. The scheduler learns to keep a run open while the operator thinks and to rebuild its structure on apply. The frontend adds login handling, a three-way merge on 409, remote-change application with toasts, the operator node body, an xterm.js pane, and an apply button.

**Tech Stack:** Python 3.13, FastAPI, asyncio, aiosqlite, httpx, websockets 17 (already installed), stdlib `pty`/`termios`/`fcntl` for the PTY, no MCP SDK (hand-written JSON-RPC over stdio). Frontend: React 19, @xyflow/react 12, zustand 5, `@xterm/xterm` + `@xterm/addon-fit` (the only new frontend dependencies), vitest + testing-library.

**Spec:** `docs/superpowers/specs/2026-10-26-harness-canvas-stage2-operator-design.md` (sections 5–10, 14, 15, 17 define the contracts below; §17 item 1 is this plan's scope; 2b and 2c get their own plans). It builds on `docs/superpowers/specs/2026-10-25-agentic-harness-canvas-design.md`.

## Global Constraints

- In a cloud session the superpowers skills are vendored under `.claude/skills/` without the `superpowers:` prefix; `superpowers:<name>` in this plan means that skill. Cloud sessions cannot reach eyeball or spawn the owner's logged-in `claude`: they skip eyeball filing (listing the claims in the commit body) and the manual steps of Tasks 9, 10 and 16, which a local session completes.
- Tests are run **only** through `scripts/test.sh` (backend) and `scripts/test-web.sh` (frontend). Both cap memory at **3 GB** and workers at **4**. Never run `pytest` or `vitest` bare. The owner's machine crashed on an uncapped suite.
- Python: `backend/.venv` on pyenv 3.13.13. Node via `source ~/.nvm/nvm.sh`. Claude Code CLI 2.1.310 at `claude` on PATH.
- Backend port **7440**; Vite dev port **7441** proxying `/api`, `/ws` and now `/login` to 7440.
- A request with no valid token is **nobody** and gets `401`, on localhost too. The owner token lives at `<tokens_dir>/owner_token`, mode 600, `tokens_dir` default `~/.config/harness`, never inside the repo. Cookie name `harness_owner`, HttpOnly, SameSite=Lax, Path=/. Bearer header `Authorization: Bearer <token>` is accepted everywhere; WebSockets also accept `?token=`.
- Operator mode values are exactly `edit` and `monitor`; default `edit`. In `monitor` every mutating route refuses the operator with `403` and body `{"detail": {"error": "monitor_mode", "mode": "monitor", "attempted": "<METHOD> <path>", "hint": "only the owner can switch the mode, from the canvas"}}`. An operator token is bound to one workflow slug; any route for another slug is `403` regardless of mode.
- The operator node has id `operator`, type `operator`, family `operator`, colour `#e06c9f`; exactly one per workflow; not deletable; never a run-start source; all its input ports optional.
- Workflow JSON: `version` stays `1` (schema). New `revision: int`, starts at `0`, incremented by every successful save. A stale `PUT` gets `409` with `{"detail": {"revision": <current>, "workflow": <current document>}}`.
- New run event types: `operator_woken`, `operator_emitted`, `operator_done`, `workflow_applied`. Run status values are unchanged; a run blocked on the operator reports `waiting`.
- Wake re-send interval **60 s** while a delivered wake stays open and no tool call for that run has been seen. Operator session status is read from `~/.claude/sessions/<pid>.json` (`status`: `idle` | `busy`, `sessionId`).
- MCP server name `harness`; channel notification method `notifications/claude/channel` with params `{content: str, meta: dict}`; capability declared under `capabilities.experimental["claude/channel"] = {}`.
- Commit after every task with the message given in that task. UI work is verified with eyeball tasks filed after the commit, one claim per task; the implementer never claims a UI works.

## Review Focus

1. An untokened request from localhost, HTTP or WebSocket, to any `/api` or `/ws` route must get `401`, never data. → Task 1.
2. A `409` on save must lose neither the owner's keystroke nor the operator's change: the merge keeps both when they touch different nodes. → Task 12.
3. Stop while the run is `waiting` on the operator must end the run `stopped` and close the open wake, never hang. → Task 5 and Task 8.
4. The operator process dying on its own (killed, crashed) must leave the node showing `stopped`, keep queued wakes, and deliver them after the next Start. → Task 7 and Task 8.
5. Apply-to-run with a graph that has validation errors must return `400` and leave the running run untouched. → Task 6.

---

## File structure

```
backend/app/config.py                     + tokens_dir, claude_command, claude_sessions_dir
backend/app/api/identity.py               TokenStore, Principal, principal(), require_owner(), require_write()
backend/app/api/login.py                  GET /login
backend/app/tokens.py                     python -m app.tokens url [--port]
backend/app/api/workflows.py              revision check, 409, broadcast, write guard
backend/app/api/runs.py                   write guards, emit/done/apply routes
backend/app/api/ws.py                     identity on /ws/runs, + /ws/workflows/{slug}
backend/app/api/operator.py               status/start/stop/mode routes, /ws/operator/{slug}/terminal, /ws/operator/{slug}/channel
backend/app/store/bus.py                  Bus: per-key asyncio.Queue fan-out (workflow changes, wakes)
backend/app/store/runs.py                 + workflow_settings, operator_sessions, wake_queue tables and methods; update_snapshot
backend/app/store/workflows.py            ensure_operator on load/create
backend/app/engine/graph.py               Workflow.revision; operator validation
backend/app/engine/events.py              new event types
backend/app/engine/scheduler.py           operator wakes, waiting-on-operator, emit/done, apply
backend/app/engine/runner.py              emit/done/apply, wake hooks
backend/app/nodes/builtin/operator.py     Operator node type
backend/app/operator/__init__.py
backend/app/operator/launcher.py          SpawnSpec, PtyProcess, Launcher
backend/app/operator/files.py             per-slug settings/mcp config writers, system prompt text
backend/app/operator/service.py           OperatorService (start/stop/status/mode, session table)
backend/app/operator/wake.py              WakeService (queue, delivery, re-send, closure)
backend/app/operator/mcp_server.py        stdio JSON-RPC server: tools + channel; python -m entry
backend/tests/api/test_identity.py, test_mode.py, test_workflow_revision.py, test_ws_workflows.py, test_operator_api.py, test_apply.py
backend/tests/engine/test_scheduler_operator.py, test_scheduler_apply.py
backend/tests/operator/test_launcher.py, test_wake.py, test_mcp_server.py, test_files.py
backend/tests/store/test_runs_operator.py
.claude/skills/operator/SKILL.md          the operator's skill
scripts/login.sh                          prints the login URL for the dev UI
workflows/example-loop.json               + operator node
frontend/src/types.ts                     revision, OperatorStatus, new events
frontend/src/api/client.ts                operator/apply/emit/done calls
frontend/src/api/ws.ts                    connectWorkflow
frontend/src/store/merge.ts               mergeWorkflows (3-way, node/edge granularity)
frontend/src/store/workflow.ts            revision, 409 merge+retry, applyRemote, baseline
frontend/src/store/toasts.ts, components/Toasts.tsx
frontend/src/store/operator.ts            operator status/actions, polling
frontend/src/store/run.ts                 operator events, apply action
frontend/src/components/LoginNeeded.tsx
frontend/src/components/nodes/OperatorBody.tsx   state, switch, start/stop, wakes, done
frontend/src/components/TerminalPane.tsx  xterm.js floating window + pop-out
frontend/src/components/RunPanel.tsx      apply button
frontend/src/test/{merge,workflowSync,operatorStore,OperatorBody,TerminalPane}.test.ts(x)
```

---

### Task 1: Identity: owner token, login route, nobody on loopback

**Files:**
- Create: `backend/app/api/identity.py`, `backend/app/api/login.py`, `backend/app/tokens.py`, `backend/tests/api/test_identity.py`
- Modify: `backend/app/config.py`, `backend/app/main.py:37-66`, `backend/app/api/ws.py:16-17`, `backend/tests/conftest.py`, `backend/tests/api/test_ws.py`
- Modify: `frontend/vite.config.ts` (proxy `/login`)

**Interfaces:**
- Produces, in `identity.py`:
  - `Identity = Literal["owner", "operator"]`
  - `class Principal(BaseModel): kind: Identity; slug: str | None = None` (operator principals carry their slug)
  - `class TokenStore: def __init__(self, tokens_dir: Path)`; `owner_token() -> str` (creates `owner_token` with `secrets.token_hex(32)` and mode 600 if missing); `issue_operator(slug: str) -> str`; `revoke_operator(slug: str) -> None`; `resolve(token: str) -> Principal | None`.
  - `def token_from(request_or_ws) -> str | None`: Bearer header, then cookie `harness_owner`, then (WebSocket only) query `token`.
  - `async def principal(request: Request) -> Principal` (FastAPI dependency; `401 {"detail": "not signed in"}` when nobody).
  - `async def principal_ws(ws: WebSocket) -> Principal | None` (returns None instead of raising; callers close with code 4401).
  - `def require_owner(p: Principal = Depends(principal)) -> Principal` (`403` for operators).
- `app.state.tokens: TokenStore`. `Settings.tokens_dir: Path = Path.home() / ".config" / "harness"`.
- `GET /login?token=<t>`: owner token → `Set-Cookie harness_owner=<t>; HttpOnly; SameSite=Lax; Path=/` and `303` to `/`; anything else `403`. Registered in `create_app` before the SPA catch-all.
- `python -m app.tokens url [--port N]` prints `http://localhost:<N>/login?token=<owner token>`; default port is `settings.port`.

- [ ] **Step 1: Write the failing tests** in `backend/tests/api/test_identity.py`

```python
def test_untokened_request_is_nobody(settings):
    with TestClient(create_app(settings)) as c:
        assert c.get("/api/workflows").status_code == 401
        assert c.get("/api/nodes").status_code == 401
        with pytest.raises(WebSocketDisconnect) as exc:
            with c.websocket_connect("/ws/runs/nope"):
                pass
        assert exc.value.code == 4401

def test_bearer_and_cookie_both_identify_owner(settings):
    with TestClient(create_app(settings)) as c:
        token = c.app.state.tokens.owner_token()
        assert c.get("/api/workflows", headers={"Authorization": f"Bearer {token}"}).status_code == 200
        r = c.get(f"/login?token={token}", follow_redirects=False)
        assert r.status_code == 303 and "harness_owner=" in r.headers["set-cookie"]
        assert c.get("/api/workflows").status_code == 200  # cookie jar now carries it

def test_login_with_wrong_token_is_403(settings): ...
def test_owner_token_file_is_created_mode_600(settings):
    store = TokenStore(settings.tokens_dir)
    t = store.owner_token()
    assert len(t) == 64 and oct((settings.tokens_dir / "owner_token").stat().st_mode)[-3:] == "600"
    assert store.owner_token() == t

def test_operator_token_resolves_to_slug_and_revokes(settings):
    store = TokenStore(settings.tokens_dir)
    t = store.issue_operator("flow")
    assert store.resolve(t) == Principal(kind="operator", slug="flow")
    store.revoke_operator("flow")
    assert store.resolve(t) is None

def test_tokens_url_prints_login_url(settings, capsys):
    main(["url", "--port", "7441"], settings)
    assert capsys.readouterr().out.strip().startswith("http://localhost:7441/login?token=")
```

- [ ] **Step 2: Run to verify they fail**: `scripts/test.sh tests/api/test_identity.py -q` → import errors.
- [ ] **Step 3: Implement** `identity.py`, `login.py`, `tokens.py` (`def main(argv: list[str], settings: Settings | None = None) -> None`), `Settings.tokens_dir`, and in `main.py`: `app.state.tokens = TokenStore(settings.tokens_dir)`; include every `/api` router with `dependencies=[Depends(principal)]`; include `login.router` before the SPA mount. In `ws.py` call `principal_ws` first and `await ws.close(code=4401)` when it returns None (accept first, then close, so TestClient sees the code).
- [ ] **Step 4: Update the test fixtures**: in `conftest.py`, the `client` fixture sets `c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"` after entering the context, and `settings` adds `tokens_dir=tmp_path / "tokens"`. In `test_ws.py` pass `headers=client.headers` to each `websocket_connect` if Starlette does not forward client headers (check by running the file).
- [ ] **Step 5: Run the whole backend suite**: `scripts/test.sh -q` → all pass (previous 138 plus new).
- [ ] **Step 6: Vite proxy**: add `'/login': 'http://localhost:7440'` to `frontend/vite.config.ts`.
- [ ] **Step 7: Commit**: `git commit -m "feat(identity): owner token, login route, nobody on loopback"`

### Task 2: Workflow revision, 409 on stale save, workflow change broadcast

**Files:**
- Create: `backend/app/store/bus.py`, `backend/tests/api/test_workflow_revision.py`, `backend/tests/api/test_ws_workflows.py`
- Modify: `backend/app/engine/graph.py:41-47`, `backend/app/api/workflows.py:42-58`, `backend/app/api/ws.py`, `backend/app/main.py`

**Interfaces:**
- `Workflow.revision: int = 0` (graph.py).
- `class Bus: subscribe(key: str) -> asyncio.Queue; unsubscribe(key, q); publish(key, payload: dict)` (`put_nowait` to every subscriber). `app.state.workflow_bus: Bus`.
- `PUT /api/workflows/{slug}`: body `revision` must equal the stored one, else `409` as in Global Constraints; on success the saved document has `revision = stored + 1`, the response is `_result(wf, issues)`, and `workflow_bus.publish(slug, {"type": "workflow_changed", "revision": n, "by": principal.kind, "workflow": doc})`.
- `WS /ws/workflows/{slug}`: identity required; sends each published payload as JSON; answers text `ping` with `pong`; closes with `{"type": "eof"}` only on server shutdown.

- [ ] **Step 1: Failing tests**

```python
def test_put_increments_revision_and_stale_put_gets_409(client):
    wf = save(client, "flow", [], [])          # revision 0 after create, 1 after this PUT
    assert wf["revision"] == 1
    stale = dict(wf, revision=0)
    r = client.put("/api/workflows/flow", json=stale)
    assert r.status_code == 409
    assert r.json()["detail"]["revision"] == 1
    assert r.json()["detail"]["workflow"]["revision"] == 1

def test_loaded_legacy_file_without_revision_reads_zero(client, settings): ...  # write a file by hand, GET shows revision 0

def test_ws_workflows_receives_change_with_by_owner(client):
    save(client, "flow", [], [])
    with client.websocket_connect("/ws/workflows/flow", headers=client.headers) as ws:
        wf = client.get("/api/workflows/flow").json()["workflow"]
        wf["name"] = "renamed"
        assert client.put("/api/workflows/flow", json=wf).status_code == 200
        msg = json.loads(_recv(ws))
        assert msg["type"] == "workflow_changed" and msg["by"] == "owner"
        assert msg["revision"] == wf["revision"] + 1 and msg["workflow"]["name"] == "renamed"
```

- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** `revision` on the model, the check and bump in `put_workflow` (compare against `store.load(slug).revision`), `Bus`, the WS route (reuse `_answer_pings` from `ws.py`), and `app.state.workflow_bus`.
- [ ] **Step 4: Run `scripts/test.sh -q`** → pass. Note `tests/api/runs_helpers.py::save` must now send the revision it got from create (`0`).
- [ ] **Step 5: Commit**: `git commit -m "feat(workflows): revision with 409 on stale save, workflow change websocket"`

### Task 3: Operator mode: storage, routes, write guard, 403 table

**Files:**
- Create: `backend/app/api/operator.py` (mode routes only for now), `backend/tests/api/test_mode.py`, `backend/tests/store/test_runs_operator.py`
- Modify: `backend/app/store/runs.py` (schema + methods), `backend/app/api/identity.py`, `backend/app/api/workflows.py`, `backend/app/api/runs.py`, `backend/app/main.py`

**Interfaces:**
- RunStore: table `workflow_settings(workflow_slug TEXT PRIMARY KEY, operator_mode TEXT NOT NULL DEFAULT 'edit', wake_on_run_end INTEGER NOT NULL DEFAULT 1, updated_at REAL, updated_by TEXT)`; `async get_workflow_settings(slug) -> dict` (defaults when no row); `async set_operator_mode(slug, mode: str, by: str) -> None`.
- identity.py: `def require_write(slug_param: str = "slug")` returns a dependency that: owner → ok; operator with `p.slug != slug` → `403 {"detail": "operator token is bound to another workflow"}`; operator in `monitor` → `403` with the `monitor_mode` body (reads the mode from `request.app.state.run_store`). `def require_write_for_run()` does the same after resolving the run's slug via `run_store.get_run(run_id).workflow_slug` (`404` if unknown).
- Routes: `GET /api/workflows/{slug}/operator` → `{"mode": ..., "wake_on_run_end": ...}` (extended in Task 7); `PUT /api/workflows/{slug}/operator/mode` body `{"mode": "edit"|"monitor"}`, owner only, returns the settings dict.
- Guards applied: `PUT`/`DELETE /api/workflows/{slug}`, `POST /api/workflows/{slug}/runs`, `POST /api/runs/{id}/stop|step|input`, mode route (owner only), and `POST /api/workflows` (owner only).

- [ ] **Step 1: Failing tests**: in `test_runs_operator.py` the store round-trip (`get` defaults to `edit`, `set` then `get`). In `test_mode.py` a parametrized table:

```python
WRITES = [
    ("PUT", "/api/workflows/flow", lambda c: c.get("/api/workflows/flow").json()["workflow"]),
    ("POST", "/api/workflows/flow/runs", lambda c: {}),
    ("POST", "/api/runs/{run}/stop", None), ("POST", "/api/runs/{run}/step", None),
    ("POST", "/api/runs/{run}/input", lambda c: {"node_id": "ask", "value": "x"}),
    ("DELETE", "/api/workflows/flow", None),
]
@pytest.mark.parametrize("method,path,body", WRITES)
def test_operator_write_refused_in_monitor(client, operator, method, path, body): ...
    # expects 403 and detail.error == "monitor_mode", detail.attempted == f"{method} {path}"
@pytest.mark.parametrize("method,path,body", WRITES)
def test_operator_write_allowed_in_edit(client, operator, method, path, body): ...  # status != 401/403
def test_operator_cannot_touch_other_workflow(client, operator): ...          # GET /api/workflows/other → 403
def test_operator_cannot_change_mode(client, operator): ...                   # PUT mode → 403 in both modes
def test_owner_sets_mode(client): ...
```

The `operator` fixture (in `conftest.py`) returns a TestClient-like wrapper whose headers carry `client.app.state.tokens.issue_operator("flow")`.

- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** the table, methods, dependencies, routes, and attach the guards. Read routes for the operator stay open only for its own slug (apply the slug binding in `principal`-level check for paths containing `/workflows/{slug}`: implement as `require_same_slug` used by the read routes of `workflows.py` and `runs.py`).
- [ ] **Step 4: Run `scripts/test.sh -q`** → pass.
- [ ] **Step 5: Commit**: `git commit -m "feat(operator): mode storage and routes, write guard with 403 table"`

### Task 4: Operator node type, auto-insertion, validation

**Files:**
- Create: `backend/app/nodes/builtin/operator.py`, `backend/tests/nodes/test_operator_node.py`
- Modify: `backend/app/nodes/builtin/__init__.py`, `backend/app/store/workflows.py:38-63`, `backend/app/engine/graph.py:84-166`, `workflows/example-loop.json`, `backend/tests/store/test_workflows.py`, `backend/tests/engine/test_graph.py`

**Interfaces:**
- `class OperatorConfig(BaseModel): inputs: list[str] = []; outputs: list[str] = []; wake_on_run_end: bool = True`
- `class Operator(NodeType)`: `family = "operator"`, `name = "operator"`, `title = "Operator"`, `ui = {"color": "#e06c9f"}`, `ports(config)` → `([Port(n, "any", required=False) for n in inputs], [Port(n, "any") for n in outputs])`, `run()` raises `NodeError("the operator node is driven by the engine, not run")`.
- `def ensure_operator(wf: Workflow) -> Workflow` in `workflows.py`: adds `Node(id="operator", type="operator", title="Operator", position=Position(x=40, y=140))` when no node of type `operator` exists; `load()` and `create()` apply it.
- `validate()` adds error `expected exactly one operator node, found {n}` (node_id None).

- [ ] **Step 1: Failing tests**: ports from config; `run` raises; registry export contains `operator` with family `operator`; `WorkflowStore.load` of a file without the node returns one with id `operator`; `create` includes it; `validate` errors on zero and on two operator nodes.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement**; append `Operator` to `BUILTIN_NODES`; add the node to `workflows/example-loop.json` by hand (position `{"x": 40, "y": 140}`, empty inputs/outputs).
- [ ] **Step 4: Run `scripts/test.sh -q`** → pass (including `test_example_workflow.py`).
- [ ] **Step 5: Commit**: `git commit -m "feat(nodes): operator node type, auto-inserted and validated once per workflow"`

### Task 5: Scheduler: operator wakes, waiting on the operator, emit and done

**Files:**
- Create: `backend/tests/engine/test_scheduler_operator.py`
- Modify: `backend/app/engine/events.py:5-16`, `backend/app/engine/scheduler.py`, `backend/app/engine/runner.py`, `backend/app/api/runs.py`, `backend/tests/api/test_runs_api.py`

**Interfaces:**
- `EventType` += `"operator_woken" | "operator_emitted" | "operator_done" | "workflow_applied"`.
- Scheduler: `self._operator: str | None` (id of the type-`operator` node), `self._operator_outputs: set[str]`, `self._open_wake: bool`, `self._operator_event: asyncio.Event`.
  - `_propagate` becomes `async`; a value for the operator stores `_values[(op, port)]`, bumps `_iterations[op]`, sets `_open_wake = True`, emits `operator_woken {"port": port, "value": stored}` with `node_id=op`, `iteration=n`.
  - Sources exclude the operator node. `_ready()` never returns it.
  - Run loop end: when there are no tasks and no phases, if `_open_wake` → clear and `await _operator_event.wait()` then continue; else break. `stop()` sets the event.
  - `status` returns `"waiting"` when `_open_wake` and nothing else makes it final.
  - `async emit_output(self, port: str, value: Any) -> None`: `KeyError` if `port not in _operator_outputs`; `RuntimeError("run finished")` if `_final`; stores via `_store`, emits `operator_emitted {"port", "value"}`, `await _propagate(op, {port: value})`, `_open_wake = False`, sets the event.
  - `def operator_done(self) -> None`: `_open_wake = False`, emits `operator_done {}` (schedule via the emit callable), sets the event.
- RunManager: `async emit(run_id, port, value)`, `async done(run_id)` (both raise `RunNotLive`, `emit` re-raises `KeyError`); `on_operator_woken: Callable[[_LiveRun, RunEvent], Awaitable[None]] | None = None` and `on_run_finished` hooks called from `_emit` (Task 8 sets them).
- Routes: `POST /api/runs/{id}/emit` body `{"port": str, "value": Any}` → `202 {}` (`409` on unknown port); `POST /api/runs/{id}/done` → `202 {}`. Both behind `require_write_for_run`.

- [ ] **Step 1: Failing tests** (Harness from `test_scheduler.py`, plus an `operator` type registered with config-derived ports):

```python
async def test_arrival_wakes_operator_and_run_waits(h):
    s = h.scheduler([("g","goal"),("a","src"),("op","operator")], [("a","text","op","brief")],
                    configs={"op": {"inputs": ["brief"], "outputs": ["answer"]}})
    run = asyncio.create_task(s.run())
    await until(lambda: any(e[0] == "operator_woken" for e in h.events))
    assert s.status == "waiting"
    woken = h.of_type("operator_woken")[0]
    assert woken[1]["port"] == "brief" and woken[2] == "op" and woken[3] == 1
    assert not run.done()
    s.operator_done()
    assert await run == "completed"

async def test_emit_drives_downstream(h):   # op.answer -> echo; after the wake, await s.emit_output("answer", "x"); echo fires with inputs {"text": "x"} and the run completes without operator_done, because emit closes the wake
async def test_emit_unknown_port_raises_keyerror(h): ...
async def test_operator_without_inputs_is_not_a_source(h): ...   # op with outputs only never emits operator_woken, run completes
async def test_two_arrivals_are_two_wakes(h): ...               # iterations 1 and 2
async def test_stop_while_waiting_on_operator_ends_stopped(h): ...
```

- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement** scheduler changes, manager methods, routes, and the API test `test_emit_and_done_routes` in `test_runs_api.py` (operator workflow via `runs_helpers.save`, wait for `waiting`, emit, wait for `completed`).
- [ ] **Step 4: Run `scripts/test.sh -q`** → pass.
- [ ] **Step 5: Commit**: `git commit -m "feat(engine): operator wakes keep the run open; emit and done"`

### Task 6: Apply the current graph to a live run

**Files:**
- Create: `backend/tests/engine/test_scheduler_apply.py`, `backend/tests/api/test_apply.py`
- Modify: `backend/app/engine/scheduler.py`, `backend/app/engine/runner.py`, `backend/app/store/runs.py`, `backend/app/api/runs.py`

**Interfaces:**
- Scheduler: move structure building from `__init__` into `def _build(self, workflow: Workflow) -> None`; add `def apply(self, workflow: Workflow) -> None` which stores `_pending_apply = workflow` and sets both `_resume` and `_operator_event`. At the top of every loop iteration, if `_pending_apply` is set: rebuild with `_build`, keep `_values`/`_dirty`/`_iterations` for ids still present, create zero entries for new ids, drop entries for removed ids, and append `[new sources]` to `phases` (new nodes with no connected inputs, excluding goal and operator). `_propagate` skips targets not in `_order`.
- RunStore: `async update_snapshot(run_id: str, workflow: Workflow) -> None`.
- RunManager: `async apply(run_id: str, workflow: Workflow, by: str) -> None` → `scheduler.apply`, `update_snapshot`, emit `workflow_applied {"revision": wf.revision, "by": by}`.
- Route: `POST /api/runs/{run_id}/apply` → loads the current workflow from the store, `validate`, `400` with issues on errors, `404` when the run is not live, `202 {"revision": n}`. Behind `require_write_for_run`.

- [ ] **Step 1: Failing tests**:

```python
async def test_apply_changes_config_at_next_firing(h):
    # loop: src -> echo -> loop(retry back to echo) with max 3; after iteration 1, apply a workflow where echo's config suffix changed; iteration 2 output carries the new suffix
async def test_apply_new_source_fires_once(h): ...
async def test_apply_removed_running_node_outputs_are_dropped(h): ...
def test_apply_route_rejects_invalid_graph_and_leaves_run_untouched(client): ...  # PUT a workflow that validates, start, break it with an unknown-type node in the file directly, POST apply → 400; run still live and completes normally
def test_apply_route_records_event_and_snapshot(client): ...                     # events contain workflow_applied; GET run's workflow_snapshot has the new revision
```

- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `scripts/test.sh -q`** → pass.
- [ ] **Step 5: Commit**: `git commit -m "feat(engine): apply the current graph to a live run on request"`

### Task 7: Launcher, operator sessions, start/stop/status, terminal WebSocket

**Files:**
- Create: `backend/app/operator/__init__.py`, `backend/app/operator/launcher.py`, `backend/app/operator/files.py`, `backend/app/operator/service.py`, `backend/tests/operator/test_launcher.py`, `backend/tests/operator/test_files.py`, `backend/tests/api/test_operator_api.py`
- Modify: `backend/app/config.py`, `backend/app/api/operator.py`, `backend/app/store/runs.py`, `backend/app/main.py`

**Interfaces:**
- Settings: `claude_command: list[str] = ["claude"]`, `claude_sessions_dir: Path = Path.home() / ".claude" / "sessions"`, `operator_dir: Path = REPO / "data" / "operator"`.
- launcher.py:
  - `@dataclass SpawnSpec: slug: str; cwd: Path; env: dict[str, str]; argv: list[str]` (argv is complete; `files.py` builds it).
  - `class PtyProcess`: `pid: int`; `async read() -> bytes` (next chunk, `b""` at EOF); `write(data: bytes) -> None`; `resize(cols: int, rows: int) -> None` (`TIOCSWINSZ`); `alive() -> bool`; `async terminate(grace_s: float = 5.0) -> None` (SIGTERM to the process group, SIGKILL after grace); `returncode: int | None`.
  - `class Launcher: def spawn(self, spec: SpawnSpec) -> PtyProcess`: `pty.openpty()`, `subprocess.Popen(spec.argv, cwd, env, stdin=stdout=stderr=slave, preexec_fn=lambda: (os.setsid(), fcntl.ioctl(slave, termios.TIOCSCTTY, 0)))`, master read via `loop.add_reader` into an `asyncio.Queue`.
- files.py:
  - `def system_prompt(slug: str, cwd: Path, mode: str) -> str` returns exactly: `You are the operator of workflow "{slug}" in the Harness canvas at {cwd}. Operator mode: {mode}. Before anything else, load the "operator" skill and follow it.`
  - `def write_settings(dir: Path, mode: str, tokens_dir: Path) -> Path` writes `settings-{mode}.json`:
    - both modes `permissions.deny`: `Edit(workflows/**)`, `Write(workflows/**)`, `NotebookEdit(workflows/**)`, `Edit(data/**)`, `Write(data/**)`, `Edit(config/**)`, `Write(config/**)`, `Edit(.env)`, `Write(.env)`, `Read(<tokens_dir>/**)`;
    - `monitor` adds `Bash` (Claude's call: Bash cannot be denied per path, and monitor means observe and report; Read, Grep and Glob stay);
    - both modes `permissions.allow`: `mcp__harness__get_workflow`, `mcp__harness__get_node_types`, `mcp__harness__get_run`, `mcp__harness__list_runs`, `mcp__harness__node_history`, `mcp__harness__get_mode`.
  - `def write_mcp_config(dir: Path, api_url: str, token: str, slug: str, python: Path) -> Path` writes `mcp.json`: `{"mcpServers": {"harness": {"command": str(python), "args": ["-m", "app.operator.mcp_server"], "cwd": "<backend dir>", "env": {"HARNESS_API": api_url, "HARNESS_OPERATOR_TOKEN": token, "HARNESS_SLUG": slug}}}}`.
  - `def argv(settings: Settings, mcp_config: Path, settings_file: Path, prompt: str, session_id: str | None) -> list[str]` → `[*claude_command, "--mcp-config", mcp, "--settings", sf, "--append-system-prompt", prompt] + (["--resume", session_id] if session_id else [])`.
- RunStore: table `operator_sessions(id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL, pid INTEGER, session_id TEXT, mode TEXT NOT NULL, started_at REAL NOT NULL, stopped_at REAL, started_by TEXT)`; `operator_session_start(slug, pid, mode, by) -> int`; `operator_session_set_session_id(id, session_id)`; `operator_session_stop(id)`; `last_operator_session(slug) -> dict | None`.
- service.py `class OperatorService(settings, tokens, run_store, launcher)`:
  - `async start(slug: str, by: str) -> dict`: refuses (`RuntimeError("already running")`) if alive; resolves mode; writes files; issues the operator token; spawns with `--resume` of the last recorded `session_id` if any; records the session row; starts a reader task that drains `PtyProcess.read()` into a ring buffer (last 64 KiB) and fans out to terminal subscribers via `Bus`.
  - `async stop(slug: str) -> None`: terminate, revoke token, close the session row.
  - `async status(slug: str) -> dict`: `{"mode", "wake_on_run_end", "state": "stopped"|"starting"|"idle"|"busy", "pid", "session_id", "started_at", "pending_wakes": 0}` where `idle`/`busy` come from `claude_sessions_dir/<pid>.json` (`starting` while that file is absent); reading the file also records `sessionId` into the session row the first time.
  - `async set_mode(slug, mode, by)`: stores it; if a session is alive, `stop` then `start` (resume keeps context).
  - `process(slug) -> PtyProcess | None`; `terminal_bus: Bus` keyed by slug; `scrollback(slug) -> bytes`.
- Routes in `api/operator.py` (owner only unless noted): `GET /api/workflows/{slug}/operator` now returns `status()` (operator may read its own); `POST .../operator/start` → `202` + status; `POST .../operator/stop` → `202`; `PUT .../operator/mode` → sets through the service. `WS /ws/operator/{slug}/terminal` (owner): on connect sends the scrollback as one binary frame, then every PTY chunk as binary; client binary frames are written to the PTY; client text frames `{"resize": [cols, rows]}` resize.
- `app.state.operator: OperatorService`; `lifespan` shutdown stops every running operator.
- Restart behaviour in 2a (Claude's call, narrower than spec §7.1): the operator is a child of the backend, so a backend restart ends the process; `start()` passes `--resume <last session_id>` so the next Start continues the same conversation. Hosting the session under `claude --bg` so it outlives the backend is left to 2b, where the OS-user launcher is rewritten anyway. The operator node's help text says "Restarting the backend stops the operator; Start resumes it."

- [ ] **Step 1: Failing tests**:
  - `test_launcher.py`: spawn `["python3", "-c", "import sys\nfor line in sys.stdin: sys.stdout.write('echo:' + line); sys.stdout.flush()"]`; `write(b"hi\n")` → a read containing `b"echo:hi"`; `resize(100, 40)` does not raise; `terminate()` → `alive()` False within 6 s; EOF read returns `b""`.
  - `test_files.py`: `system_prompt` exact string; settings for `monitor` contains `"Bash"` in deny and `edit` does not; both contain `Read(<tokens_dir>/**)`; mcp.json env has the three keys; `argv` with and without `session_id`.
  - `test_operator_api.py` with `Settings(claude_command=[python3 echo loop])`: start → status `state` in (`starting`, `idle`) and a session row; start twice → `409`; terminal WS echoes bytes; stop → `state == "stopped"`; killing the pid externally → status `stopped` and queued state unaffected (queue arrives in Task 8); operator token cannot start/stop (`403`); `PUT mode` while running restarts with a new pid.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `scripts/test.sh -q`** → pass. Note the fake claude never writes a session file, so `state` is `starting` while alive; test for `idle` by writing `<claude_sessions_dir>/<pid>.json` with `{"sessionId": "s1", "status": "idle"}` by hand and asserting the status and the recorded `session_id`.
- [ ] **Step 5: Commit**: `git commit -m "feat(operator): PTY launcher, session records, start/stop/status, terminal websocket"`

### Task 8: Wake queue, channel WebSocket, delivery and re-send

**Files:**
- Create: `backend/app/operator/wake.py`, `backend/tests/operator/test_wake.py`
- Modify: `backend/app/store/runs.py`, `backend/app/engine/runner.py`, `backend/app/api/operator.py`, `backend/app/main.py`, `backend/tests/api/test_operator_api.py`

**Interfaces:**
- RunStore: table `wake_queue(id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL, run_id TEXT NOT NULL, port TEXT NOT NULL, iteration INTEGER, value_json TEXT, created REAL NOT NULL, delivered REAL, closed REAL, closed_by TEXT)`; `wake_add(slug, run_id, port, iteration, value) -> int`; `wakes_open(slug) -> list[dict]`; `wake_mark_delivered(id)`; `wakes_close(run_id, by)`; `wakes_pending_count(slug) -> int`.
- wake.py `class WakeService(run_store, bus: Bus, *, resend_s: float = 60.0, clock=time.monotonic)`:
  - `async enqueue(slug, run_id, port, iteration, value, mode: str) -> int`; publishes `{"type": "wake", "id", "content", "meta"}` on `bus` key `wake:{slug}`.
  - `content` is exactly: `Wake: workflow {slug}, run {run_id}, port {port}, iteration {n}. Mode: {mode}. {k} more queued.\nValue: {value_json}\nAnswer with the harness tools: emit(run_id, port, value) or done(run_id).` and `meta = {"wake_id", "run_id", "port", "iteration", "mode"}`.
  - `async replay(slug) -> list[dict]` (open, undelivered first, then delivered-but-open): what a freshly connected channel receives.
  - `async mark_delivered(id)`; `note_run_call(slug, run_id)` (records `clock()`); `async close_run(run_id, by)`.
  - `async run_resend_loop()` started in lifespan: every `resend_s / 4`, re-publish any open wake delivered more than `resend_s` ago whose run has had no tool call since delivery.
- RunManager hooks (set in lifespan): `operator_woken` → `enqueue` with the current mode; `operator_emitted` / `operator_done` / `run_finished` → `close_run`; `run_finished` with `wake_on_run_end` → `enqueue(port="run_end", value={"status": ...})` (the scheduler has no port named `run_end`; the queue accepts it).
- `WS /ws/operator/{slug}/channel` (operator token only, bound to slug): on connect sends `replay`; then every published wake; client text frames `{"type": "delivered", "id": n}` → `mark_delivered`; `{"type": "seen_run", "run_id": ...}` → `note_run_call`. The MCP server also calls `note_run_call` implicitly: the API records a tool call for a run when any `/api/runs/{id}` route is hit with an operator token (middleware-free: do it in `require_same_slug`/`require_write_for_run`).
- `status()["pending_wakes"]` from `wakes_pending_count`.

- [ ] **Step 1: Failing tests** (`test_wake.py` with a `RunStore` on tmp and a `Bus`; `clock` injectable):
  - enqueue publishes to a subscriber with the exact `content` for value `{"a": 1}` and `k = 0`;
  - replay on reconnect returns the undelivered wake, delivered ones after;
  - `mark_delivered` then `close_run` → `wakes_open` empty and `pending_count` 0;
  - resend: delivered wake, advance clock 61 s, one loop pass → published again; after `note_run_call`, not again;
  - API: operator workflow (`inputs: ["brief"]`), start run → wake row; channel WS as operator receives it; owner cannot open the channel (`4403`); after `POST /done` the row is closed; stop during waiting closes it (Review Focus 3); killing the operator process keeps the row open and a new channel connection replays it (Review Focus 4).
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `scripts/test.sh -q`** → pass.
- [ ] **Step 5: Commit**: `git commit -m "feat(operator): persisted wake queue, channel websocket, delivery and re-send"`

### Task 9: The harness MCP server (tools + channel) over stdio

**Files:**
- Create: `backend/app/operator/mcp_server.py`, `backend/tests/operator/test_mcp_server.py`

**Interfaces:**
- `class HarnessMcp(api: httpx.AsyncClient, slug: str, channel: Callable[[], AsyncIterator[dict]] | None)`; `async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None` speaks newline-delimited JSON-RPC 2.0:
  - `initialize` → `{"protocolVersion": <echo request's>, "capabilities": {"tools": {}, "experimental": {"claude/channel": {}}}, "serverInfo": {"name": "harness", "version": "0.1"}, "instructions": <one paragraph: wakes arrive as <channel source="harness"> blocks; answer with emit or done; in monitor mode only read tools exist>}`;
  - `notifications/initialized` → no reply, starts the channel task; `ping` → `{}`;
  - `tools/list` → the table below, hiding write tools when `GET /api/workflows/{slug}/operator` reports `monitor`;
  - `tools/call` → the mapped HTTP call; success `{"content": [{"type": "text", "text": <response JSON>}]}`; HTTP `403` with `monitor_mode` → `{"content": [{"type": "text", "text": <detail JSON>}], "isError": true}`; other errors likewise with status and body.
  - channel task: for each dict from `channel()` writes `{"jsonrpc": "2.0", "method": "notifications/claude/channel", "params": {"content": ..., "meta": ...}}` and acknowledges delivery through the channel object's `delivered(id)`.
- Tool table (name → method path, body from arguments):

| tool | route |
|---|---|
| `get_workflow` | `GET /api/workflows/{slug}` |
| `get_node_types` | `GET /api/nodes` |
| `add_node(type, config?, title?, position?)` | `GET` current, append node with id `f"{type}-{secrets.token_hex(3)}"`, `PUT` with its revision; returns the id |
| `update_node(id, config?, title?, notes?, position?)` | `GET`, patch, `PUT` |
| `remove_node(id)` | `GET`, drop node and its edges, `PUT` |
| `connect(source, source_port, target, target_port, back=False)` | `GET`, append edge id `f"{source}:{source_port}->{target}:{target_port}"`, `PUT` |
| `disconnect(edge_id)` | `GET`, drop, `PUT` |
| `start_run(step=False)` | `POST /api/workflows/{slug}/runs` |
| `step_run(run_id)`, `stop_run(run_id)` | `POST /api/runs/{id}/step|stop` |
| `apply_to_run(run_id)` | `POST /api/runs/{id}/apply` |
| `get_run(run_id)`, `list_runs()`, `node_history(node_id)` | the GET routes |
| `answer(run_id, node_id, value)` | `POST /api/runs/{id}/input` |
| `emit(run_id, port, value)`, `done(run_id)` | `POST /api/runs/{id}/emit|done` |
| `get_mode()` | `GET /api/workflows/{slug}/operator` → `{"mode": ...}` |

  Write tools retry once on `409` by re-reading the document. `notify`/`relay` are 2b.
- `python -m app.operator.mcp_server` reads `HARNESS_API`, `HARNESS_OPERATOR_TOKEN`, `HARNESS_SLUG`; builds `httpx.AsyncClient(base_url=HARNESS_API, headers=Bearer)`, a channel that connects with `websockets` to `HARNESS_API` turned into `ws://.../ws/operator/{slug}/channel` with the Bearer header and reconnects every 2 s, and serves stdin/stdout.

- [ ] **Step 1: Failing tests** (in-process: `httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(settings)), base_url="http://t")` with the operator token; stdio via `os.pipe()` pairs wrapped in StreamReader/Writer; a fake channel yielding one wake dict):
  - initialize returns the capability and server name; `tools/list` in `edit` has `emit`, in `monitor` does not;
  - `add_node` then `get_workflow` shows the node and revision bumped;
  - `connect` with a bad port returns `isError` with the 400 issues;
  - `emit` in `monitor` → `isError` and `error == "monitor_mode"`;
  - the fake wake is written out as a `notifications/claude/channel` line with the content and meta, and `delivered(id)` is called;
  - a `409` on `update_node` (simulated by a concurrent PUT between GET and PUT using a hook) is retried once and succeeds.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `scripts/test.sh -q`** → pass. Then a manual smoke, in a shell: start the backend, `echo '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{}}}' | HARNESS_API=http://127.0.0.1:7440 HARNESS_OPERATOR_TOKEN=<t> HARNESS_SLUG=example-loop backend/.venv/bin/python -m app.operator.mcp_server` prints the initialize result.
- [ ] **Step 5: Commit**: `git commit -m "feat(operator): harness MCP server with tools and channel over stdio"`

### Task 10: The operator skill and the first live session

**Files:**
- Create: `.claude/skills/operator/SKILL.md`, `scripts/login.sh`
- Modify: `scripts/dev.sh`, `README.md`

**Interfaces:**
- `SKILL.md` frontmatter `name: operator`, `description: Use when you are the operator of a Harness canvas workflow: how wakes arrive, how to answer them, what the tools do, and what monitor mode forbids.` Sections, in this order, each one page at most: *Who you are* (one workflow, you own its graph, every other node is your workforce); *The node contract* (ports, config, edges, back-edges, Goal, revision); *Tools* (the Task 9 table with one line each); *Wakes* (the exact `content` format from Task 8, how to read it, answer with `emit` or `done`, one answer per wake, never ignore one); *Live runs* (`apply_to_run` is how an edit reaches a running run); *Modes* (`edit` vs `monitor`; in `monitor` you read and talk to the owner in the pane and nothing else; the refusal text means the owner has to flip the switch; never try another path); *Talking to the owner* (the pane; be brief; say what you changed).
- `scripts/login.sh`: `cd backend && .venv/bin/python -m app.tokens url --port 7441`. `scripts/dev.sh` prints the same URL after starting the servers. README gains a "Signing in" and an "Operator" section (start from the node, pane, modes, what 2a does not yet enforce: the §9.5 sentence).

- [ ] **Step 1: Write the skill, scripts and README.**
- [ ] **Step 2: Manual verification** (not automatable; record the transcript in the task's commit message body): run `scripts/dev.sh`, sign in with the printed URL, `curl -X POST -H "Authorization: Bearer $(cat ~/.config/harness/owner_token)" localhost:7440/api/workflows/example-loop/operator/start`, then `python3 - <<'EOF'` connecting a `websockets` client to the terminal WS and printing 2 KiB of output: the Claude Code banner appears and the session loads the skill (the pane shows "operator" skill loaded or the session's first message names the workflow). Then `curl ... /api/workflows/example-loop/runs` after setting the operator node `inputs: ["brief"]` and wiring `brief.text → operator.brief`: within 10 s the terminal output contains `<channel source="harness"`. Stop the operator.
- [ ] **Step 3: Commit**: `git commit -m "feat(operator): operator skill, login script, README"`

### Task 11: Frontend: sign-in handling, types, API calls

**Files:**
- Create: `frontend/src/components/LoginNeeded.tsx`
- Modify: `frontend/src/types.ts`, `frontend/src/api/client.ts`, `frontend/src/App.tsx`, `frontend/src/test/client.test.ts`

**Interfaces:**
- types: `Workflow.revision: number`; `EventType` += `'operator_woken' | 'operator_emitted' | 'operator_done' | 'workflow_applied'`; `export type OperatorMode = 'edit' | 'monitor'`; `export interface OperatorStatus { mode: OperatorMode; wake_on_run_end: boolean; state: 'stopped' | 'starting' | 'idle' | 'busy'; pid: number | null; session_id: string | null; started_at: number | null; pending_wakes: number }`; `export interface WorkflowChanged { type: 'workflow_changed'; revision: number; by: 'owner' | 'operator'; workflow: Workflow }`.
- api: `operator(slug) => OperatorStatus`, `startOperator(slug)`, `stopOperator(slug)`, `setOperatorMode(slug, mode)`, `applyToRun(runId) => {revision}`, `emit(runId, port, value)`, `done(runId)`; `saveWorkflow` unchanged (body carries `revision`).
- `App.tsx`: when boot fails with `ApiError.status === 401` render `<LoginNeeded/>` instead of the error text: a centred panel with the heading `Not signed in` and the sentence `Run scripts/login.sh in the repo and open the URL it prints.` (exact copy).

- [ ] **Step 1: Failing tests**: `client.test.ts`: a 401 response produces `ApiError` with `status 401`; `api.emit` posts `{port, value}` to `/api/runs/<id>/emit`; `api.setOperatorMode` puts `{mode}`.
- [ ] **Step 2: Run** `scripts/test-web.sh src/test/client.test.ts` → fail.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `scripts/test-web.sh`** → pass; `npx tsc -b --noEmit` clean.
- [ ] **Step 5: Commit**: `git commit -m "feat(web): sign-in panel, operator API calls, new types"`

### Task 12: Frontend: revision, three-way merge on 409, remote changes, toasts

**Files:**
- Create: `frontend/src/store/merge.ts`, `frontend/src/store/toasts.ts`, `frontend/src/components/Toasts.tsx`, `frontend/src/test/merge.test.ts`, `frontend/src/test/workflowSync.test.ts`
- Modify: `frontend/src/api/ws.ts`, `frontend/src/store/workflow.ts`, `frontend/src/App.tsx`, `frontend/src/theme.css`

**Interfaces:**
- `mergeWorkflows(base: Workflow, local: Workflow, remote: Workflow): Workflow` in `merge.ts`: result takes `remote.revision`, `remote.name`; nodes by id: present in local but changed from base (deep-equal on `config`, `title`, `notes`, `position`) → local; removed locally → absent; added locally → added; otherwise remote; edges by id with the same rule (changed means `back` differs); edges referring to a node absent from the result are dropped.
- `store/toasts.ts`: `useToasts` with `items: {id, text}[]`, `push(text: string)` (auto-remove after 4000 ms), `dismiss(id)`. `<Toasts/>` renders `.toast` items bottom-left of `.workspace`.
- `api/ws.ts`: `connectWorkflow(slug: string, onChange: (m: WorkflowChanged) => void, onClose: (r: CloseReason) => void): RunConnection` (same ping/reconnect rules as `connectRun`; reconnect with no cursor).
- `store/workflow.ts`:
  - new state `revision: number` mirrors `workflow.revision`; module `baseline: Workflow | null` = last server-acknowledged document (set on open, on a successful PUT from `res.workflow`, and on `applyRemote`).
  - `putWorkflow`: on `409` → `merged = mergeWorkflows(baseline, local, detail.workflow)`; set it as `workflow`, `baseline = detail.workflow`, then PUT once more; a second 409 leaves `dirty: true` and pushes toast `Could not save: the graph changed again`.
  - `applyRemote(m: WorkflowChanged)`: ignore when `m.revision <= revision`; otherwise `workflow = mergeWorkflows(baseline, local-if-dirty-else-remote, m.workflow)`, `baseline = m.workflow`, `revision = m.revision`, keep `selectedId` if it still exists, refresh ports for nodes whose config changed, and push a toast `{by} {verb} {what}` computed from the diff (`added LLM call "x"`, `removed node "x"`, `changed node "x"`, `connected a → b`, `disconnected a → b`, or `changed the graph` when more than three changes).
  - `open(slug)` subscribes with `connectWorkflow`; `applyRemote` is wired as `onChange`. A `gave_up` close pushes toast `Lost live sync with the graph; reload to resync`.

- [ ] **Step 1: Failing tests**:
  - `merge.test.ts`: local edits node A's config while remote adds node B → both present; local removes A while remote changes A → A absent; both change A → local wins; remote removes a node that a local new edge targets → edge dropped; result revision is remote's.
  - `workflowSync.test.ts` (store with mocked api and a mocked `connectWorkflow`): PUT returns 409 with a remote that added a node → store holds both the local change and the new node and a second PUT is sent with the server revision; a `workflow_changed` message with higher revision from `operator` applies and pushes a toast containing `operator added`; a message with equal revision is ignored; our own save does not toast.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement**; mount `<Toasts/>` in `App.tsx`; CSS `.toast` (panel background, 1px line border, 6px radius, fade).
- [ ] **Step 4: Run `scripts/test-web.sh`** → pass; tsc and lint clean.
- [ ] **Step 5: Commit**: `git commit -m "feat(web): revision-aware saves with three-way merge, live graph sync, toasts"`
- [ ] **Step 6: File eyeball tasks** (feature `operator-2a`, path `/?workflow=example-loop`): "A node added by the operator appears on the canvas with a toast naming it" (steps: start the operator, ask it in the pane to add a Text node; expected: node card appears without reload and a toast reads `operator added Text "…"`).

### Task 13: Frontend: the operator node body, mode switch, wakes

**Files:**
- Create: `frontend/src/store/operator.ts`, `frontend/src/components/nodes/OperatorBody.tsx`, `frontend/src/test/operatorStore.test.ts`, `frontend/src/test/OperatorBody.test.tsx`
- Modify: `frontend/src/components/nodes/BaseNode.tsx`, `frontend/src/store/flow.ts:67`, `frontend/src/store/workflow.ts` (`removeNode` refuses `operator`), `frontend/src/components/Library.tsx` (hide `operator`), `frontend/src/components/Inspector.tsx` (Duplicate disabled for operator), `frontend/src/store/run.ts`, `frontend/src/theme.css`

**Interfaces:**
- `store/operator.ts` `useOperator`: `status: OperatorStatus | null`, `error: string | null`, `load(slug)`, `start(slug)`, `stop(slug)`, `setMode(slug, mode)`, `startPolling(slug)` (every 3000 ms while the operator node is mounted; `stopPolling()`), `paneOpen: boolean`, `togglePane()`.
- `store/run.ts`: `openWakes: {port: string; iteration: number; value: unknown}[]` on `RunData`; `applyEvent` appends on `operator_woken`, clears on `operator_emitted`/`operator_done`/`run_finished`; node state for the operator id becomes `waiting` on woken and `idle` on emitted/done; `operator_woken`/`operator_emitted`/`operator_done`/`workflow_applied` add timeline rows with status `done` and `note` `woke on <port>` / `emitted <port>` / `done` / `graph applied (rev n)`; actions `emit(port, value)` and `done()` call the api.
- `OperatorBody` (rendered by `BaseNode` below the ports when `node.type === 'operator'`): a state pill (`stopped`/`starting`/`idle`/`busy`), `Start operator` / `Stop operator` button, `Open terminal` button (toggles the pane), the mode switch as two toggle buttons `edit` | `monitor` with the current one pressed and the sentence under it `Operator may change and run the graph.` or `Operator may only watch and report.`; `pending wakes: n` when > 0; while a run has `openWakes`: one row per open wake (`port · iteration`), one input per output port with an `Emit` button, and a `Done` button; in `monitor` the inputs are still shown (the owner answers), with the caption `Answering as owner`.
- `flow.ts`: `deletable: node.type !== 'goal' && node.type !== 'operator'`.

- [ ] **Step 1: Failing tests**: store: `start` calls the api and reloads status; `setMode` to `monitor` updates `status.mode`; polling calls `api.operator` on an interval (fake timers). Component: renders `Start operator` when `stopped`; clicking `monitor` calls `setMode(slug,'monitor')`; with one open wake and output `answer`, typing `yes` and clicking `Emit` calls `emit('answer','yes')`; `Done` calls `done()`. Run store: `operator_woken` adds to `openWakes` and sets the node `waiting`; `operator_done` clears.
- [ ] **Step 2: Run to verify they fail.**
- [ ] **Step 3: Implement**; CSS `.opnode-*` classes; `node-waiting` pulse already exists.
- [ ] **Step 4: Run `scripts/test-web.sh`** → pass; tsc and lint clean.
- [ ] **Step 5: Commit**: `git commit -m "feat(web): operator node body with state, mode switch, start/stop and wake answers"`
- [ ] **Step 6: File eyeball tasks** (feature `operator-2a`, one page each, path `/?workflow=example-loop`): "Operator node cannot be deleted with the Delete key"; "Mode switch shows monitor after clicking it and the pane's title bar agrees"; "A wired input shows an open wake on the operator node and the run chip reads waiting"; "Emit from the node's input completes the run".

### Task 14: Frontend: terminal pane

**Files:**
- Create: `frontend/src/components/TerminalPane.tsx`, `frontend/src/test/TerminalPane.test.tsx`
- Modify: `frontend/package.json` (add `@xterm/xterm` `^5.5.0`, `@xterm/addon-fit` `^0.10.0`), `frontend/src/App.tsx`, `frontend/src/api/ws.ts`, `frontend/src/theme.css`

**Interfaces:**
- `api/ws.ts`: `terminalSocketUrl(slug: string): string` → `/ws/operator/{slug}/terminal`.
- `TerminalPane({ slug, popout }: { slug: string; popout: boolean })`: a `.termpane` floating window (default 720×420 at the bottom-right of `.canvas`, draggable by its title bar with pointer events, resizable by a bottom-right grip), title bar text `Operator · {slug} · {mode}` with buttons `Pop out` (opens `/?workflow={slug}&pane=terminal` in a new tab) and `Close` (toggles `paneOpen`); body is an xterm `Terminal({ convertEol: false, fontSize: 12, theme: { background: '#15171c' } })` with `FitAddon`; binary WS frames → `term.write(new Uint8Array(data))`; `term.onData` → WS binary; `fit()` on mount and on resize → sends `{"resize": [cols, rows]}`; keyboard events inside the pane do not reach the canvas (`stopPropagation` on `keydown` at the pane root, and `isEditable` in `Canvas.tsx` treats `.termpane` as editable).
- `App.tsx`: when `pane=terminal` is in the URL, render only `<TerminalPane slug popout/>` filling the viewport.

- [ ] **Step 1: Failing test** (xterm mocked with `vi.mock('@xterm/xterm', …)` to a stub recording `write`/`onData`; WebSocket mocked): mount opens a socket to `/ws/operator/example-loop/terminal`; an incoming binary frame is written to the terminal; typing (the stub's `onData` callback) sends a binary frame; `Close` calls `togglePane`.
- [ ] **Step 2: Run to verify it fails.**
- [ ] **Step 3: Implement** (`npm i @xterm/xterm@5.5.0 @xterm/addon-fit@0.10.0`).
- [ ] **Step 4: Run `scripts/test-web.sh`** → pass; tsc and lint clean; `npm run build` succeeds.
- [ ] **Step 5: Commit**: `git commit -m "feat(web): floating terminal pane for the operator session"`
- [ ] **Step 6: File eyeball tasks** (feature `operator-2a`): "Operator terminal pane shows the Claude Code session and accepts typing"; "Pop out opens the terminal alone in a new tab"; "Typing in the pane does not trigger canvas shortcuts (Delete, B)".

### Task 15: Frontend: apply-to-run button and operator rows in the run panel

**Files:**
- Modify: `frontend/src/components/RunPanel.tsx`, `frontend/src/components/runpanel/TimelineTab.tsx`, `frontend/src/store/run.ts`, `frontend/src/test/runStore.test.ts`

**Interfaces:**
- `useRun.apply()` → `api.applyToRun(run.id)`; errors to `error`.
- RunPanel head gains the button `Apply current graph to this run`, enabled only when the run is live and the workflow `revision` is greater than `run.workflow_snapshot.revision`; after a `workflow_applied` event the snapshot revision in state is updated so the button disables.
- TimelineTab renders the Task 13 operator rows with their `note` in the Status column.

- [ ] **Step 1: Failing tests**: `workflow_applied` updates `run.workflow_snapshot.revision`; `apply` calls the api with the run id.
- [ ] **Step 2: Run to verify they fail.** **Step 3: Implement.** **Step 4: Run `scripts/test-web.sh`** → pass.
- [ ] **Step 5: Commit**: `git commit -m "feat(web): apply current graph to a live run; operator rows in the timeline"`
- [ ] **Step 6: File eyeball task**: "Apply button enables after editing a prompt during a run and the next iteration uses the new prompt" (steps on the example loop with the operator removed from the path; expected outcome in bold).

### Task 16: End-to-end pass, docs, and the 2a acceptance

**Files:**
- Modify: `README.md`, `.eyeball/services.json` only if a command changed (it has not), `docs/superpowers/plans/2026-10-26-harness-canvas-stage2a-operator-core.md` (tick boxes)

- [ ] **Step 1: Full suites**: `scripts/test.sh -q` and `scripts/test-web.sh` pass; `npx tsc -b --noEmit`, `npx oxlint src`, `npm run build` clean.
- [ ] **Step 2: Spec §17 item 1 walk-through by the implementer**, recorded as a numbered transcript in the commit body: sign in with the printed URL; start the operator from the node; in the pane ask it to add a Text node titled `hello` and connect it to the operator's `brief` input (after setting `inputs: ["brief"]` through the inspector); the node appears with a toast; click Run; the run chip shows `waiting`; the operator pane receives the wake; the operator calls `done`; the run completes. Switch to `monitor`; ask the operator to remove the node; it reports the refusal text verbatim.
- [ ] **Step 3: File the acceptance eyeball task** (feature `operator-2a`): "First session: operator adds a node, a wired value wakes it, and the run waits until it answers", with the walk-through as steps and the final chip state in bold.
- [ ] **Step 4: Commit**: `git commit -m "docs: stage 2a walk-through and README"`

---

## Self-review notes

- Spec coverage for §17 item 1: identity and owner token (Task 1), revision and live sync (Tasks 2, 12), mode and 403 table (Task 3), operator node (Tasks 4, 13), launcher and pane (Tasks 7, 14), MCP tools and channel (Task 9), skill (Task 10), wake queue and delivery (Task 8), waiting-on-operator run status and emit/done (Task 5), apply-to-run (Tasks 6, 15). The §7.5 fallback "typing the wake into the PTY when the channel is down" is deliberately deferred to 2b: in 2a a down channel reconnects every 2 s and replays, which the spec's requirement "nothing is dropped" already satisfies; the plan for 2b decides whether the PTY fallback is still needed.
- `notify` and `relay` tools, Guards, Telegram, remote token and the `harness-operator` OS user are 2b and absent here on purpose.
- Review Focus items map to Tasks 1, 12, 5/8, 7/8, 6, each with a named test.
- Names used across tasks: `TokenStore`, `Principal`, `require_write`, `require_write_for_run`, `Bus`, `WakeService`, `OperatorService`, `PtyProcess`, `SpawnSpec`, `emit_output`, `operator_done`, `apply`, `update_snapshot`, `mergeWorkflows`, `applyRemote`, `connectWorkflow`, `useOperator`, `openWakes`. Later tasks use exactly these.

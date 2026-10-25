# Harness Canvas Stage 1 (Skeleton) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A running app where a user draws a Goal → nodes → edges graph (including a loop) on a React Flow canvas, edits prompts and code in the inspector, runs it against Anthropic or any OpenAI-compatible endpoint, and watches node status, timeline, log, and outputs live.

**Architecture:** Python FastAPI backend owns a node registry, a dataflow scheduler that supports cycles, a SQLite run store, and a WebSocket that streams run events. A Vite/React frontend renders nodes and inspector forms from the registry's JSON Schema export and mirrors run events into canvas state. Workflows are JSON files on disk.

**Tech Stack:** Python 3.13 (pyenv 3.13.13), FastAPI, uvicorn, pydantic v2, jinja2, httpx, anthropic SDK, aiosqlite, pytest + pytest-asyncio + pytest-xdist. Node 24 (nvm), Vite, React 18, TypeScript, @xyflow/react 12, zustand, @monaco-editor/react, vitest + @testing-library/react.

**Spec:** `docs/superpowers/specs/2026-10-25-agentic-harness-canvas-design.md` (sections 5–13 define every contract below; section 14 stage 1 is this plan's scope. Stages 2–3 get their own plans.)

## Global Constraints

- Tests are run **only** through `scripts/test.sh` (backend) and `scripts/test-web.sh` (frontend). Both cap memory at **3 GB** and workers at **4**. Never run `pytest` or `vitest` bare. The owner's machine crashed on an uncapped suite.
- Python interpreter: `~/.pyenv/versions/3.13.13/bin/python`; venv at `backend/.venv`. Node via `source ~/.nvm/nvm.sh`.
- Backend port **7440**; Vite dev port **7441** proxying `/api` and `/ws` to 7440. Port 8000 is taken on the owner's machine.
- Default Anthropic model `claude-opus-5-5`. Anthropic requests never send `temperature`; depth is `output_config.effort` (default `medium`). Catalog prices (USD per 1M in/out): `claude-opus-5-5` 4.00/20.00, `claude-sonnet-5-5` 2.00/10.00, `claude-haiku-5-5` 0.10/0.50.
- API keys only from `.env` at repo root (gitignored): `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `DEEPINFRA_API_KEY`, `TOGETHER_API_KEY`, `OPENROUTER_API_KEY`.
- Code nodes run directly on the machine (no sandbox) but in a **subprocess**, so Stop can kill them.
- Run-wide defaults: `concurrency = 4`, `max_iterations_per_node = 20`. Values larger than **4096 bytes** on an edge are stored as blobs and passed by reference `{"$blob": id, "preview": str, "size": int}`.
- Workflow JSON `version: 1`. Commit after every task with the message given in that task.
- UI work is verified with eyeball tasks (the `eyeball` skill), filed after the commit, one claim per task; the implementer never claims a UI works.

## Review Focus

1. A saved workflow whose edge targets a port that no longer exists (config changed, type removed) must load with a warning and the edge dropped, never a 500. → Task 3.
2. An LLM provider returning HTTP 4xx/5xx or timing out must fail that node with a readable error and finish the run as `failed`, never hang. → Task 10 and 11.
3. Stop during a long-running Python node must kill the subprocess within 2 s and mark the run `stopped`. → Task 9.
4. A WebSocket client connecting after the run finished must receive the full event history then close cleanly. → Task 12.
5. Saving the workflow while it runs must not change the running run; the run uses the snapshot it started with. → Task 12.

---

## File structure

```
scripts/test.sh, scripts/test-web.sh, scripts/dev.sh
config/models.yaml
workflows/example-loop.json
backend/pyproject.toml
backend/app/__init__.py
backend/app/main.py              FastAPI app factory, routers, static mount
backend/app/config.py            Settings (ports, paths, env)
backend/app/nodes/base.py        Port, NodeType, RunContext, NodeError
backend/app/nodes/registry.py    Registry: register/get/export/ports_for
backend/app/nodes/builtin/{goal,text,condition,loop,human_input,python_code,llm_call}.py
backend/app/nodes/expressions.py eval_expr()
backend/app/templating.py        render()
backend/app/engine/graph.py      Workflow, Node, Edge models, validate()
backend/app/engine/events.py     RunEvent, EventType, Emitter
backend/app/engine/scheduler.py  Scheduler
backend/app/engine/runner.py     RunManager
backend/app/providers/base.py    ProviderRequest, ProviderEvent, Usage
backend/app/providers/fake.py    FakeProvider (tests + offline demo)
backend/app/providers/openai_compat.py
backend/app/providers/anthropic_provider.py
backend/app/providers/catalog.py Catalog (models.yaml, cost)
backend/app/providers/registry.py  get_provider()
backend/app/store/workflows.py   WorkflowStore (JSON files)
backend/app/store/runs.py        RunStore (SQLite)
backend/app/api/{nodes,models,workflows,runs,ws}.py
backend/tests/...
frontend/{package.json,vite.config.ts,tsconfig.json,index.html,vitest.config.ts}
frontend/src/main.tsx, App.tsx, theme.css, types.ts
frontend/src/api/client.ts, ws.ts
frontend/src/store/workflow.ts, run.ts
frontend/src/components/{TopBar,Library,Canvas,Inspector,SchemaForm,CodeEditor,RunPanel,HumanInputDialog}.tsx
frontend/src/components/nodes/BaseNode.tsx
frontend/src/test/...
```

---

### Task 1: Backend scaffold, settings, health, capped test runner

**Files:**
- Create: `backend/pyproject.toml`, `backend/app/__init__.py`, `backend/app/main.py`, `backend/app/config.py`, `scripts/test.sh`, `.gitignore`, `.env.example`
- Test: `backend/tests/test_health.py`, `backend/tests/conftest.py`

**Interfaces:**
- Produces: `create_app(settings: Settings | None = None) -> FastAPI` in `app/main.py`; `Settings` (pydantic-settings) in `app/config.py` with fields `port: int = 7440`, `workflows_dir: Path = REPO/workflows`, `data_dir: Path = REPO/data`, `models_yaml: Path = REPO/config/models.yaml`, `env_file = REPO/.env`; `get_settings() -> Settings`.
- `conftest.py` provides fixture `client` (`fastapi.testclient.TestClient` over `create_app(Settings(workflows_dir=tmp_path/"wf", data_dir=tmp_path/"data"))`).

- [ ] **Step 1: Create the venv and pyproject**

`~/.pyenv/versions/3.13.13/bin/python -m venv backend/.venv`. `pyproject.toml` deps: `fastapi`, `uvicorn[standard]`, `pydantic>=2`, `pydantic-settings`, `jinja2`, `httpx`, `anthropic`, `aiosqlite`, `pyyaml`, `python-dotenv`; dev: `pytest`, `pytest-asyncio`, `pytest-xdist`, `respx`. `[tool.pytest.ini_options] asyncio_mode = "auto"`, `testpaths = ["tests"]`. Install with `backend/.venv/bin/pip install -e "backend[dev]"`.

- [ ] **Step 2: Write `scripts/test.sh`**

```bash
#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../backend"
WORKERS="${WORKERS:-4}"; [ "$WORKERS" -gt 4 ] && WORKERS=4
CMD=(.venv/bin/python -m pytest -n "$WORKERS" --dist loadfile "$@")
if command -v systemd-run >/dev/null && systemd-run --user --scope -p MemoryMax=3G -p MemorySwapMax=0 true 2>/dev/null; then
  exec systemd-run --user --scope -q -p MemoryMax=3G -p MemorySwapMax=0 "${CMD[@]}"
else
  ulimit -v 3145728; exec "${CMD[@]}"
fi
```

- [ ] **Step 3: Write the failing test**

```python
def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"ok": True}
```

- [ ] **Step 4: Run `scripts/test.sh backend/tests/test_health.py -v`** → FAIL (import error).

- [ ] **Step 5: Implement `Settings`, `create_app`** with `GET /healthz`; `main.py` also exposes `app = create_app()` for uvicorn. `.gitignore`: `backend/.venv/`, `data/`, `.env`, `node_modules/`, `frontend/dist/`, `__pycache__/`.

- [ ] **Step 6: Run the test** → PASS. Verify the cap: `scripts/test.sh` prints the systemd scope or falls back; confirm `WORKERS=9 scripts/test.sh` runs with `-n 4`.

- [ ] **Step 7: Commit** `feat: backend scaffold with capped test runner`

---

### Task 2: Node contract and registry

**Files:**
- Create: `backend/app/nodes/base.py`, `backend/app/nodes/registry.py`
- Test: `backend/tests/nodes/test_registry.py`

**Interfaces (Produces):**
```python
PortType = Literal["text","json","list","documents","messages","number","boolean","any"]
@dataclass(frozen=True) class Port: name: str; type: PortType; required: bool = True; many: bool = False
class NodeError(Exception): ...
class RunContext(Protocol):
    run_id: str; node_id: str; iteration: int; goal: dict | None
    def log(self, msg: str, level: str = "info") -> None
    def chunk(self, text: str) -> None                       # streamed partial output
    async def provider(self, name: str) -> "Provider"
    async def wait_input(self, prompt: str, schema: dict | None) -> Any
    def cancelled(self) -> bool
    async def memory_get(self, key: str) -> Any; async def memory_set(self, key: str, value: Any) -> None
class NodeType:
    family: str; name: str; title: str; description: str = ""
    inputs: list[Port] = []; outputs: list[Port] = []
    Config: type[BaseModel]
    ui: dict = {}                                            # {"color": "#..", "widgets": {"prompt": "prompt"}}
    def ports(self, config: BaseModel | None) -> tuple[list[Port], list[Port]]   # default: (inputs, outputs)
    async def run(self, ctx: RunContext, inputs: dict[str, Any], config: BaseModel) -> dict[str, Any]
class Registry:
    def register(self, node_type: NodeType) -> None          # raises on duplicate name
    def get(self, name: str) -> NodeType                     # KeyError if missing
    def export(self) -> list[dict]   # per type: name,family,title,description,inputs,outputs,config_schema (model_json_schema), ui
    def ports_for(self, name: str, config: dict) -> tuple[list[Port], list[Port]]  # validates config, calls ports()
    def parse_config(self, name: str, config: dict) -> BaseModel
```
Port serialization: `{"name","type","required","many"}`.

- [ ] **Step 1: Write failing tests** `test_register_and_export_includes_schema_and_ports`, `test_duplicate_name_raises`, `test_ports_for_uses_override` (a dummy type whose `ports()` returns one output per `config.labels`), `test_parse_config_validation_error` (raises `pydantic.ValidationError`).
- [ ] **Step 2: Run** `scripts/test.sh backend/tests/nodes -v` → FAIL.
- [ ] **Step 3: Implement** `base.py` and `registry.py` per the interfaces.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: node contract and registry`

---

### Task 3: Workflow model and validation

**Files:**
- Create: `backend/app/engine/graph.py`
- Test: `backend/tests/engine/test_graph.py`

**Interfaces (Produces):**
```python
class Position(BaseModel): x: float; y: float
class Node(BaseModel): id: str; type: str; title: str = ""; position: Position = Position(x=0,y=0); config: dict = {}
class Edge(BaseModel): id: str; source: str; source_port: str; target: str; target_port: str; kind: Literal["data","tool"] = "data"; back: bool = False
class Settings_(BaseModel): concurrency: int = 4; max_iterations_per_node: int = 20   # named RunSettings
class Workflow(BaseModel): version: int = 1; name: str; slug: str; nodes: list[Node]; edges: list[Edge]; settings: RunSettings = RunSettings()
class ValidationIssue(BaseModel): level: Literal["error","warning"]; message: str; node_id: str | None = None; edge_id: str | None = None
def validate(wf: Workflow, registry: Registry) -> tuple[Workflow, list[ValidationIssue]]
def goal_node(wf: Workflow) -> Node          # raises ValueError if 0 or >1 nodes of type "goal"
def back_edge_ports(wf: Workflow, registry: Registry) -> set[tuple[str, str]]   # (target_node, target_port) fed only by back-edges
def slugify(name: str) -> str
```
`validate` rules: unknown node type → error; duplicate node id → error; edge referencing missing node → error; edge referencing a port that `ports_for(node.type, node.config)` does not list → **warning and the edge is removed from the returned Workflow** (Review Focus 1); type mismatch (neither side `any`, types differ) → error; exactly one `goal` node → else error. An edge is a back-edge when `edge.back` or its source port is `retry` on a node whose type name is `loop`.

- [ ] **Step 1: Write failing tests**: `test_valid_workflow_no_issues`, `test_unknown_type_is_error`, `test_edge_to_missing_port_is_warning_and_dropped` (returned workflow has the edge removed), `test_type_mismatch_is_error`, `test_any_matches_everything`, `test_goal_required_exactly_once`, `test_back_edge_ports_detects_loop_retry`, `test_slugify("My Flow!") == "my-flow"`. Use a tiny registry fixture with types `goal`(out `goal:json`), `src`(out `text`), `sink`(in `text` required, in `fb` optional), `loop`(in `value:any`; out `done:any`, `retry:any`), `num`(out `n:number`).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: workflow model and validation`

---

### Task 4: Workflow store and workflows/nodes/models API

**Files:**
- Create: `backend/app/store/workflows.py`, `backend/app/api/workflows.py`, `backend/app/api/nodes.py`, `backend/app/api/models.py`, `backend/app/providers/catalog.py`, `config/models.yaml`
- Modify: `backend/app/main.py` (include routers; app.state.registry, app.state.workflow_store, app.state.catalog)
- Test: `backend/tests/store/test_workflows.py`, `backend/tests/api/test_workflows_api.py`, `backend/tests/providers/test_catalog.py`

**Interfaces (Produces):**
```python
class WorkflowStore:
    def __init__(self, directory: Path)
    def list(self) -> list[dict]                     # [{slug,name,updated_at}]
    def load(self, slug: str) -> Workflow            # FileNotFoundError
    def save(self, wf: Workflow) -> None             # atomic write to <slug>.json, indent=2, sorted keys
    def create(self, name: str) -> Workflow          # slug=slugify(name); seeds one node {"id":"goal","type":"goal","title":"Goal","position":{x:40,y:40}}
    def delete(self, slug: str) -> None
class Catalog:
    def __init__(self, path: Path); providers: dict[str, ProviderConfig]; models: list[ModelInfo]
    def cost(self, model_id: str, tokens_in: int, tokens_out: int) -> float   # 0.0 if unknown model
class ProviderConfig(BaseModel): name: str; kind: Literal["anthropic","openai_compat","fake"]; base_url: str | None = None; api_key_env: str | None = None
class ModelInfo(BaseModel): id: str; provider: str; input_per_m: float = 0; output_per_m: float = 0; context: int | None = None
```
REST: `GET /api/nodes` → `registry.export()`; `POST /api/nodes/{type}/ports` body `{config}` → `{inputs, outputs}` (422 on invalid config, 404 unknown type); `GET /api/models` → `{providers:[...], models:[...]}`; `GET /api/workflows`; `POST /api/workflows {name}` → 201 workflow; `GET /api/workflows/{slug}` → `{workflow, issues}` (validated, warnings applied); `PUT /api/workflows/{slug}` body workflow → `{workflow, issues}` (400 if any `error` issue, still not saved); `DELETE` → 204.

`config/models.yaml` content: providers `anthropic` (kind anthropic, `ANTHROPIC_API_KEY`), `openai` (openai_compat, `https://api.openai.com/v1`, `OPENAI_API_KEY`), `deepinfra` (`https://api.deepinfra.com/v1/openai`, `DEEPINFRA_API_KEY`), `together` (`https://api.together.xyz/v1`, `TOGETHER_API_KEY`), `openrouter` (`https://openrouter.ai/api/v1`, `OPENROUTER_API_KEY`), `local` (`http://localhost:8001/v1`, no key), `fake` (kind fake). Models: the three Claude ids with the Global Constraints prices, provider `anthropic`; `gpt-5.5`→openai (prices 0, owner fills in); `fake-echo`→fake.

- [ ] **Step 1: Write failing tests**: store `test_create_seeds_goal_node`, `test_save_load_roundtrip`, `test_list_sorted_by_updated`; catalog `test_cost_opus("claude-opus-5-5", 1_000_000, 1_000_000) == 24.0`, `test_unknown_model_cost_zero`; API `test_get_nodes_lists_registered_types`, `test_ports_endpoint_422_on_bad_config`, `test_put_workflow_with_error_issue_returns_400_and_does_not_save`, `test_put_drops_dangling_edge_with_warning`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: workflow store, catalog, and workflows/nodes/models API`

---

### Task 5: Run events and SQLite run store

**Files:**
- Create: `backend/app/engine/events.py`, `backend/app/store/runs.py`
- Test: `backend/tests/store/test_runs.py`

**Interfaces (Produces):**
```python
EventType = Literal["run_started","run_finished","node_started","node_chunk","node_finished","node_failed","node_waiting_input","node_input_received","log","usage"]
class RunEvent(BaseModel): seq: int; run_id: str; ts: float; type: EventType; node_id: str | None = None; iteration: int | None = None; payload: dict = {}
RunStatus = Literal["running","waiting","paused","completed","failed","stopped","interrupted"]
class RunRecord(BaseModel): id: str; workflow_slug: str; parent_run_id: str | None; status: RunStatus; started_at: float; finished_at: float | None; goal_result: Any = None; cost: float = 0; tokens_in: int = 0; tokens_out: int = 0; workflow_snapshot: dict
class RunStore:
    async def open(self) -> None                      # creates tables runs, events, blobs, node_io, memory
    async def create_run(self, workflow: Workflow, parent_run_id: str | None = None) -> RunRecord   # id = uuid4 hex[:12]
    async def append(self, event: RunEvent) -> None
    async def events(self, run_id: str, after_seq: int = -1) -> list[RunEvent]
    async def set_status(self, run_id: str, status: RunStatus, goal_result: Any = None) -> None
    async def add_usage(self, run_id: str, tokens_in: int, tokens_out: int, cost: float) -> None
    async def put_blob(self, run_id: str, node_id: str, iteration: int, port: str, value: Any) -> dict   # returns {"$blob","preview","size"}
    async def get_blob(self, blob_id: str) -> Any
    async def record_node_io(self, run_id, node_id, iteration, inputs: dict, outputs: dict | None, status: str, error: str | None, started_at, finished_at, usage: dict | None) -> None
    async def node_history(self, workflow_slug: str, node_id: str) -> list[dict]
    async def last_inputs(self, run_id: str, node_id: str) -> dict | None
    async def list_runs(self, workflow_slug: str | None = None) -> list[RunRecord]
    async def get_run(self, run_id: str) -> RunRecord
    async def mark_interrupted(self) -> int          # running/waiting/paused → interrupted; returns count
    async def memory_get(self, workflow_slug, key) / memory_set(...)
def deref(value: Any) -> bool   # True when value is a blob ref dict
```
`events.seq` is per run, assigned by the store (`MAX(seq)+1`), and `append` returns nothing. Values are JSON text; blob threshold 4096 bytes of `json.dumps`.

- [ ] **Step 1: Write failing tests**: `test_create_and_get_run_snapshot`, `test_append_assigns_increasing_seq_and_events_after`, `test_put_blob_over_threshold_returns_ref_and_get_blob_roundtrip`, `test_mark_interrupted_only_touches_live_runs`, `test_node_history_across_runs`, `test_usage_accumulates`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** with `aiosqlite`, WAL mode. **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: run events and SQLite run store`

---

### Task 6: Dataflow scheduler with cycles

**Files:**
- Create: `backend/app/engine/scheduler.py`
- Test: `backend/tests/engine/test_scheduler.py`

**Interfaces (Produces):**
```python
class Scheduler:
    def __init__(self, workflow: Workflow, registry: Registry, make_ctx: Callable[[str, int], RunContext], emit: Callable[[EventType, dict, str | None, int | None], Awaitable[None]], *, concurrency: int = 4, max_iterations_per_node: int = 20, store_value: Callable[[str, int, str, Any], Awaitable[Any]] | None = None)
    async def run(self, seed: dict[str, dict[str, Any]] | None = None, start_node: str | None = None) -> RunStatus
    def stop(self) -> None
    def provide_input(self, node_id: str, value: Any) -> None       # resolves the pending wait_input future
    def set_step_mode(self, on: bool) -> None; def step(self) -> None  # Task 7 fills these; stubs here
    goal_result: Any
```
Rules (spec §6): held values per `(node, port)`; a node is ready when all required connected inputs have a value and ≥1 connected input is dirty (new since last fire); ports in `back_edge_ports()` are optional for the first fire; nodes with no connected inputs fire once at start (`goal` first, then the others); a node emitting only some output ports delivers only those; emission marks every downstream node's port dirty; firing beyond `max_iterations_per_node` → `node_failed` with message `"max iterations (20) exceeded"` and run `failed`; a `NodeError`/exception → `node_failed` and run `failed` (other in-flight nodes are cancelled); run completes when nothing is running and nothing is ready. Values arriving on the goal node's inputs are stored in `goal_result` and never re-fire the goal. `store_value` is applied to each output before delivery (RunStore.put_blob wrapper; identity in tests). `seed` pre-populates held values (for run-from-here); `start_node` fires that node first instead of the sources.

- [ ] **Step 1: Write failing tests** with dummy node types recorded in a `calls: list[tuple[node_id, iteration, inputs]]`:
  - `test_linear_chain_runs_each_node_once_in_order`
  - `test_fan_in_waits_for_required_and_ignores_missing_optional`
  - `test_partial_emission_only_triggers_connected_branch` (a `cond` node emits `true` only)
  - `test_loop_refires_upstream_until_done` (`src → worker → loop`; loop emits `retry` twice then `done`; worker fires 3 times with iterations 1,2,3; worker's `fb` port is back-edge-only and optional on iteration 1)
  - `test_max_iterations_guard_fails_run` (loop always retries; run status `failed`, a `node_failed` event payload `error` contains `"max iterations"`)
  - `test_concurrency_limit` (6 parallel sleeps, `concurrency=2`, peak concurrent ≤ 2)
  - `test_stop_cancels_inflight_and_status_stopped`
  - `test_node_exception_fails_run_and_emits_node_failed`
  - `test_goal_result_captured_without_refiring_goal`
  - `test_seed_and_start_node_skip_sources`
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** (`asyncio.Semaphore`, task set, readiness recomputed after each completion). **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: dataflow scheduler with cycles and iteration caps`

---

### Task 7: Human input waits and step mode

**Files:**
- Modify: `backend/app/engine/scheduler.py`
- Test: `backend/tests/engine/test_scheduler_control.py`

**Interfaces:** `make_ctx` contexts call `scheduler.wait_input(node_id, prompt, schema) -> Awaitable[Any]` (new public coroutine) which emits `node_waiting_input {prompt, schema}`, sets run status `waiting`, and resolves on `provide_input` (emits `node_input_received`). Step mode: `set_step_mode(True)` makes the scheduler pause (status `paused`) after each node finishes, until `step()`; `run()` returns `paused`-aware: it blocks, not returns, while paused. Stop while waiting/paused → `stopped`.

- [ ] **Step 1: Write failing tests**: `test_wait_input_blocks_until_provided_and_emits_events`, `test_step_mode_pauses_after_each_node` (3-node chain: after `step()` called twice, exactly 2 nodes finished), `test_stop_while_waiting_returns_stopped`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS (also rerun Task 6 tests).
- [ ] **Step 5: Commit** `feat: scheduler human-input waits and step mode`

---

### Task 8: Templating, expressions, and Goal/Text/Condition/Loop/Human-input nodes

**Files:**
- Create: `backend/app/templating.py`, `backend/app/nodes/expressions.py`, `backend/app/nodes/builtin/__init__.py` (`register_builtin(registry)`), `backend/app/nodes/builtin/goal.py`, `text.py`, `condition.py`, `loop.py`, `human_input.py`
- Test: `backend/tests/nodes/test_basic_nodes.py`, `backend/tests/test_templating.py`

**Interfaces (Produces):**
```python
def render(template: str, variables: dict) -> str   # jinja2 StrictUndefined-free: undefined → "", autoescape off
def eval_expr(expr: str, variables: dict) -> Any      # eval with builtins {abs,min,max,len,round,str,int,float,bool,any,all}; raises NodeError(f"expression error: {e}")
# goal: family "goal"; Config(objective: str, criteria: list[str] = [], context: str = ""); inputs [Port("result","any",required=False)]; outputs [Port("goal","json")]; run → {"goal": {"objective","criteria","context"}}
# text: family "context"; Config(text: str); outputs [Port("text","text")]; run renders text with {"goal": ctx.goal}
# condition: family "control"; Config(expression: str = "value"); inputs [Port("value","any")]; outputs [Port("true","any"), Port("false","any")]; emits only one port with the input value
# loop: family "control"; Config(until: str = "False", max: int = 5); inputs [Port("value","any"), Port("score","number",required=False), Port("critique","text",required=False)]; outputs [Port("done","any"), Port("retry","any"), Port("feedback","text"), Port("iteration","number")]
#   emits done when eval_expr(until, {value,score,critique,iteration}) is truthy or iteration >= max; else retry (+ feedback=critique or "", iteration)
# human_input: family "control"; Config(prompt: str, input_type: Literal["text","json","boolean"]="text"); inputs [Port("context","any",required=False)]; outputs [Port("value","any")]; run awaits ctx.wait_input(rendered prompt, schema by input_type)
```
`ui.color` per family: goal `#ffffff`, context `#7c9cff`, inference `#c58cff`, classify `#5ad1c9`, code `#4cc38a`, external `#ff7eb6`, control `#f5b942`, evaluate `#e8e05a`.

- [ ] **Step 1: Write failing tests**: `test_render_missing_var_is_empty`, `test_render_goal_fields`, `test_eval_expr_score_compare`, `test_eval_expr_blocks_import` (`"__import__('os')"` raises NodeError), `test_goal_outputs_dict`, `test_condition_emits_only_true`, `test_loop_retries_then_done_by_until` (iteration 1 score 6 → retry; iteration 2 score 9 → done), `test_loop_done_at_max`, `test_human_input_awaits_ctx` (fake ctx returns "yes"), `test_register_builtin_registers_all_names` (`{"goal","text","condition","loop","human_input"}` ⊆ names; python_code and llm_call added later).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: templating, expressions, and basic nodes`

---

### Task 9: Python code node in a killable subprocess

**Files:**
- Create: `backend/app/nodes/builtin/python_code.py`, `backend/app/nodes/subprocess_runner.py`
- Modify: `backend/app/nodes/builtin/__init__.py`
- Test: `backend/tests/nodes/test_python_code.py`

**Interfaces (Produces):**
```python
# python_code: family "code"; Config(code: str = "result = inputs['input']", inputs: list[str] = ["input"], outputs: list[str] = ["result"], timeout_s: int = 300)
# ports(config): inputs → [Port(n,"any") for n in config.inputs], outputs → [Port(n,"any") for n in config.outputs]
async def run_python(code: str, inputs: dict, outputs: list[str], timeout_s: int, on_log: Callable[[str], None], cancelled: Callable[[], bool]) -> dict
```
`run_python` spawns `sys.executable -I -c <bootstrap>` via `asyncio.create_subprocess_exec`, sends `{"code","inputs","outputs"}` as JSON on stdin; the bootstrap execs the code with `inputs` bound and a `goal` name, prints user stdout lines prefixed `LOG ` and a final `RESULT {json}` line with the requested output names; non-zero exit or missing output → `NodeError` with the traceback text. Polls `cancelled()` every 100 ms and kills the process (`terminate`, then `kill` after 1 s). Timeout → `NodeError("timed out after Ns")`.

- [ ] **Step 1: Write failing tests**: `test_returns_declared_outputs`, `test_stdout_forwarded_to_log`, `test_exception_becomes_node_error_with_traceback`, `test_missing_output_is_error`, `test_cancel_kills_sleeping_process_within_2s` (code `import time; time.sleep(30)`, cancelled() flips after 0.2 s; assert elapsed < 2 s and NodeError), `test_ports_derived_from_config`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: python code node running in a killable subprocess`

---

### Task 10: Provider interface, fake, OpenAI-compatible, Anthropic

**Files:**
- Create: `backend/app/providers/base.py`, `fake.py`, `openai_compat.py`, `anthropic_provider.py`, `registry.py`
- Test: `backend/tests/providers/test_openai_compat.py`, `test_anthropic_provider.py`, `test_provider_registry.py`

**Interfaces (Produces):**
```python
class Message(BaseModel): role: Literal["system","user","assistant"]; content: str
class ProviderRequest(BaseModel): model: str; messages: list[Message]; max_tokens: int = 16000; temperature: float | None = None; effort: Literal["low","medium","high","xhigh","max"] | None = None; json_schema: dict | None = None
class Usage(BaseModel): input_tokens: int = 0; output_tokens: int = 0
class TextDelta(BaseModel): text: str
class Done(BaseModel): text: str; usage: Usage; stop_reason: str | None = None; model: str
ProviderEvent = TextDelta | Done
class ProviderError(Exception): status: int | None
class Provider(Protocol):
    name: str
    def stream(self, req: ProviderRequest) -> AsyncIterator[ProviderEvent]
class FakeProvider: name="fake"; def __init__(self, reply: str | Callable[[ProviderRequest], str] = None)  # default: echoes last user message; yields 3 deltas then Done(usage 10/5)
class OpenAICompatProvider: def __init__(self, name: str, base_url: str, api_key: str | None, http: httpx.AsyncClient | None = None)  # POST {base_url}/chat/completions stream=True, SSE parse, temperature forwarded, json_schema → response_format {"type":"json_schema","json_schema":{"name":"out","schema":...}}; stream_options include_usage
class AnthropicProvider: def __init__(self, api_key: str | None = None, client: anthropic.AsyncAnthropic | None = None, fallbacks: bool = True)
def get_provider(name: str, catalog: Catalog, env: Mapping[str, str]) -> Provider  # caches instances; ProviderError if api_key_env set but missing in env
```
Anthropic: `client.beta.messages.stream(model=, max_tokens=, system=<joined system messages or omitted>, messages=[user/assistant only], output_config={"effort": req.effort or "medium", **({"format": {"type":"json_schema","schema": req.json_schema}} if req.json_schema else {})}, betas=["server-side-fallback-2026-07-01"], fallbacks="default")` when `fallbacks` else without those two kwargs; **never pass `temperature` or `thinking`**. Iterate `stream.text_stream` → `TextDelta`; `final = await stream.get_final_message()` → `Done(text, Usage(final.usage.input_tokens, final.usage.output_tokens), final.stop_reason, final.model)`. `stop_reason == "refusal"` → raise `ProviderError("refused: <stop_details.category>")`. Map `anthropic.APIStatusError` → `ProviderError(status=e.status_code)`, `anthropic.APIConnectionError` → `ProviderError(status=None)`.

- [ ] **Step 1: Write failing tests**: openai_compat with `httpx.MockTransport` serving an SSE body of 2 deltas + usage chunk: `test_streams_deltas_and_done_usage`, `test_http_500_raises_provider_error_with_status`, `test_json_schema_sets_response_format`; anthropic with `AsyncAnthropic(http_client=httpx.AsyncClient(transport=MockTransport))` replaying a recorded SSE message stream: `test_request_has_no_temperature_and_has_effort` (inspect captured request JSON), `test_refusal_raises_provider_error`; registry `test_missing_key_raises`, `test_fake_provider_from_catalog`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: provider interface with fake, OpenAI-compatible, and Anthropic`

---

### Task 11: LLM call node

**Files:**
- Create: `backend/app/nodes/builtin/llm_call.py`
- Modify: `backend/app/nodes/builtin/__init__.py`
- Test: `backend/tests/nodes/test_llm_call.py`

**Interfaces (Produces):**
```python
# llm_call: family "inference"; Config(provider: str = "anthropic", model: str = "claude-opus-5-5", system: str = "", prompt: str = "{{input}}", inputs: list[str] = ["input"], output_format: Literal["text","json"] = "text", json_schema: dict | None = None, max_tokens: int = 16000, effort: Literal["low","medium","high","xhigh","max"] = "medium", temperature: float = 0.7, include_goal: bool = True, retries: int = 2)
# ports(config): inputs [Port(n,"any") for n in config.inputs]; outputs [Port("text","text")] + ([Port("json","json")] if output_format=="json")
# ui.widgets: {"system":"prompt","prompt":"prompt","json_schema":"code:json","model":"model"}
```
Run: variables = inputs ∪ `{"goal": ctx.goal}`; system = (goal block `"Goal: {objective}\nSuccess criteria:\n- ...\n{context}"` if include_goal and ctx.goal) + rendered `system`; user = rendered `prompt`; `provider = await ctx.provider(config.provider)`; stream deltas → `ctx.chunk`; retries on `ProviderError` with status None or ≥500 (sleep 1 s × attempt); emit usage via `ctx.log`-independent hook: `ctx.usage(tokens_in, tokens_out, model)` (add `usage` to `RunContext` Protocol in base.py); outputs `{"text": text}` plus `{"json": json.loads(text)}` when json (parse failure → NodeError). Final failure → NodeError with provider message (Review Focus 2).

- [ ] **Step 1: Write failing tests** using FakeProvider via a fake ctx: `test_prompt_rendered_with_inputs_and_goal_in_system`, `test_include_goal_false_omits_goal`, `test_streams_chunks`, `test_json_output_parsed`, `test_retries_then_fails_with_provider_message` (provider raises status 503 three times; NodeError message contains "503"), `test_no_retry_on_400`, `test_ports_follow_inputs_and_format`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat: LLM call node with goal injection and streaming`

---

### Task 12: RunManager, runs API, WebSocket

**Files:**
- Create: `backend/app/engine/runner.py`, `backend/app/api/runs.py`, `backend/app/api/ws.py`
- Modify: `backend/app/main.py` (lifespan: open RunStore, `mark_interrupted()`, register builtin nodes; app.state.run_manager)
- Test: `backend/tests/api/test_runs_api.py`, `backend/tests/api/test_ws.py`

**Interfaces (Produces):**
```python
class RunManager:
    def __init__(self, registry: Registry, run_store: RunStore, catalog: Catalog, env: Mapping[str,str])
    async def start(self, workflow: Workflow, *, step: bool = False, from_node: str | None = None, continue_downstream: bool = True, parent_run_id: str | None = None) -> RunRecord
    async def stop(self, run_id: str) -> None; async def step(self, run_id: str) -> None
    async def provide_input(self, run_id: str, node_id: str, value: Any) -> None
    def subscribe(self, run_id: str) -> asyncio.Queue[RunEvent]; def unsubscribe(self, run_id: str, q: Queue) -> None
    def is_live(self, run_id: str) -> bool
```
`start` snapshots the workflow into the run record (Review Focus 5), builds the real `RunContext` (log/chunk → events; provider → `get_provider`; usage → `run_store.add_usage` with `catalog.cost` and a `usage` event; wait_input → `scheduler.wait_input`; memory → run_store), wires `store_value` to `put_blob`, persists every event then fans out to subscribers, and sets final status. `from_node`: seed = `last_inputs(parent_run_id, from_node)` (400 if none), `start_node=from_node`; when `continue_downstream` is False the scheduler stops after that node (pass `only_node=True`; add that kw to `Scheduler.run`).
REST: `POST /api/workflows/{slug}/runs {step?, from_node?, continue_downstream?, parent_run_id?}` → 201 run; `GET /api/runs?workflow=`; `GET /api/runs/{id}` → `{run, events}`; `POST /api/runs/{id}/stop|step` → 202; `POST /api/runs/{id}/input {node_id, value}` → 202; `GET /api/runs/{id}/blobs/{blob_id}` → value; `GET /api/workflows/{slug}/nodes/{node_id}/history`. WS `/ws/runs/{id}?after=<seq>`: send stored events after seq, then live events as JSON; when the run is not live after replay, send `{"type":"eof"}` and close (Review Focus 4). Client text `"ping"` → `"pong"`.

- [ ] **Step 1: Write failing tests** (workflow: goal → text → python_code → loop(back to python) with `until: "iteration >= 2"`; and goal → text → llm_call(provider fake)): `test_start_run_completes_and_persists_events`, `test_ws_replays_then_eof_after_finish`, `test_ws_live_stream_receives_node_finished`, `test_stop_endpoint_marks_stopped` (python node sleeps), `test_human_input_roundtrip_via_api` (status waiting → POST input → completed), `test_run_from_here_creates_child_run_with_parent_id`, `test_workflow_save_during_run_does_not_change_snapshot`, `test_startup_marks_stale_runs_interrupted`, `test_two_concurrent_runs_isolated`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat: run manager, runs API, and run event websocket`

---

### Task 13: Frontend scaffold, API client, types, capped test runner

**Files:**
- Create: `frontend/package.json`, `vite.config.ts` (proxy `/api`,`/ws`→`http://localhost:7440`, ws:true), `tsconfig.json`, `index.html`, `vitest.config.ts` (jsdom), `src/main.tsx`, `src/App.tsx` (four-region shell with placeholders), `src/theme.css` (tokens from the approved mockup: `--bg:#15171c --panel:#1d2026 --panel2:#23272f --line:#2e333d --txt:#e6e8ee --mut:#8b93a3 --acc:#5aa9ff --ok:#4cc38a --run:#f5b942 --err:#f26d6d`), `src/types.ts`, `src/api/client.ts`, `scripts/test-web.sh`, `scripts/dev.sh`
- Test: `frontend/src/test/client.test.ts`

**Interfaces (Produces):** `types.ts` mirrors backend: `NodeTypeInfo`, `PortInfo`, `Workflow`, `WfNode`, `WfEdge`, `RunRecord`, `RunEvent`, `ValidationIssue`, `ModelInfo`, `ProviderInfo`. `client.ts`: `api.nodes()`, `api.ports(type, config)`, `api.models()`, `api.workflows()`, `api.workflow(slug)`, `api.createWorkflow(name)`, `api.saveWorkflow(wf)`, `api.startRun(slug, opts)`, `api.run(id)`, `api.runs(slug)`, `api.stopRun(id)`, `api.stepRun(id)`, `api.provideInput(id, nodeId, value)`, `api.blob(runId, blobId)`, `api.nodeHistory(slug, nodeId)`; all `fetch`-based, throwing `ApiError(status, detail)` on non-2xx. `scripts/test-web.sh` runs `vitest run --maxWorkers=4` under the same systemd-run/ulimit cap as Task 1. `scripts/dev.sh` starts uvicorn on 7440 and `vite` concurrently.

- [ ] **Step 1: Scaffold** with `npm create vite@latest frontend -- --template react-ts`; add deps `@xyflow/react`, `zustand`, `@monaco-editor/react`; dev deps `vitest`, `jsdom`, `@testing-library/react`, `@testing-library/user-event`.
- [ ] **Step 2: Write failing test** `client.test.ts`: `saveWorkflow throws ApiError with detail on 400` and `nodes() returns parsed list` (mock `globalThis.fetch`).
- [ ] **Step 3: Run `scripts/test-web.sh`** → FAIL. **Step 4: Implement.** **Step 5: Run** → PASS; `npm run build` succeeds.
- [ ] **Step 6: Commit** `feat: frontend scaffold with API client and capped test runner`

---

### Task 14: Workflow store, node library, canvas with schema-rendered nodes

**Files:**
- Create: `src/store/workflow.ts`, `src/components/Library.tsx`, `src/components/Canvas.tsx`, `src/components/nodes/BaseNode.tsx`, `src/components/TopBar.tsx` (name, saved chip, placeholders for run buttons)
- Modify: `src/App.tsx`
- Test: `src/test/workflowStore.test.ts`

**Interfaces (Produces):** zustand store `useWorkflow` with state `{ registry: NodeTypeInfo[]; workflow: Workflow | null; issues: ValidationIssue[]; selectedId: string | null; dirty: boolean; saving: boolean; portsByNode: Record<string,{inputs:PortInfo[],outputs:PortInfo[]}> }` and actions `loadRegistry()`, `open(slug)`, `addNode(type, position) → id`, `removeNode(id)` (refuses the goal node), `moveNode(id, position)`, `updateConfig(id, patch)` (sets dirty, debounced 500 ms `save()`, then refreshes ports via `api.ports` and prunes edges to vanished ports), `connect(edge) → boolean` (rejects type mismatch unless either side `any`; rejects duplicate target port unless `many`), `removeEdge(id)`, `select(id)`, `save()`. `isBackEdge(edge, workflow)`: source port `retry` on a `loop` node or `edge.back`.

Canvas: React Flow with `nodeTypes={{ harness: BaseNode }}`; BaseNode renders header colored by `ui.color`, title, type label, one-line summary (`model` or first 40 chars of `text`/`code`), handles per port with `data-type`, and status ring class from the run store (Task 16). Back-edges rendered with class `edge-back` (amber). Drop from Library (HTML5 drag) adds a node at the drop position; double-click canvas opens the Library search focused. Minimap + Controls + fit on load.

- [ ] **Step 1: Write failing tests** (store only, mocking `api`): `addNode assigns unique id and default config from schema defaults`, `connect rejects text→number`, `connect allows any`, `removeNode refuses goal`, `updateConfig prunes edge when port disappears` (mock `api.ports` returning fewer ports), `save is debounced to one PUT`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement store, then components.** **Step 4: Run** → PASS; `npm run build` passes.
- [ ] **Step 5: Commit** `feat: workflow store, node library, and canvas`
- [ ] **Step 6: File eyeball tasks** (feature `canvas-stage1`, path `/?workflow=example-loop` once Task 17 exists; until then path `/`): "Dragging `LLM call` from the library onto the canvas creates a node card with a purple header and `input` / `text` handles"; "Connecting a `number` output to a `text` input is refused (no edge appears)"; "The Goal node has no delete action and stays when `Delete` is pressed".

---

### Task 15: Schema form, inspector, Monaco editors, per-node ports refresh

**Files:**
- Create: `src/components/SchemaForm.tsx`, `src/components/CodeEditor.tsx`, `src/components/Inspector.tsx`
- Modify: `src/App.tsx`
- Test: `src/test/SchemaForm.test.tsx`

**Interfaces (Produces):** `SchemaForm({ schema, value, widgets, onChange, variables })`: renders from JSON Schema — `string` → input; `string` with `enum` → select; `integer|number` → number input; `boolean` → checkbox; `array` of `string` → tag list editor; `object` without properties → JSON textarea; widget hints: `prompt` → `CodeEditor` (language `jinja`, shows a `variables` chip row of available `{{names}}`), `code:python`/`code:json` → `CodeEditor` with that language, `model` → select from `api.models()` filtered by the sibling `provider` field. `CodeEditor({ value, language, onChange, height })` wraps `@monaco-editor/react` with the dark theme. Inspector: header (color dot, editable title, type chip), tabs `Config | Last output | History | Notes`, Config = `SchemaForm` bound to `updateConfig`, footer with last run stats placeholder and buttons `Run this node` / `Duplicate` (duplicate = `addNode` with the same config, offset 40 px). `variables` passed = this node's input port names + `goal`.

- [ ] **Step 1: Write failing tests**: `renders enum as select and emits change`, `renders array-of-string tag editor and adds a tag`, `boolean checkbox toggles`, `prompt widget shows variable chips` (mock monaco with a textarea stub).
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS; build passes.
- [ ] **Step 5: Commit** `feat: schema form, inspector, and code editors`
- [ ] **Step 6: File eyeball tasks** (feature `inspector-stage1`): "Selecting an `LLM call` node shows provider and model selects, and changing provider to `fake` narrows the model list to `fake-echo`"; "Adding `documents` to the `inputs` list on a `Python` node makes a new `documents` handle appear on the card within a second"; "The prompt editor shows chips for `input` and `goal`".

---

### Task 16: Run store, WebSocket client, run controls, canvas status, run panel, human input dialog

**Files:**
- Create: `src/store/run.ts`, `src/api/ws.ts`, `src/components/RunPanel.tsx`, `src/components/HumanInputDialog.tsx`
- Modify: `src/components/TopBar.tsx` (Run / Step / Stop / Runs ▾ / status chip), `src/components/nodes/BaseNode.tsx` (status ring, iteration badge, output preview), `src/components/Inspector.tsx` (Last output + History tabs, footer stats, Run this node → `api.startRun(slug,{from_node,parent_run_id:lastRunId})`), `src/App.tsx`
- Test: `src/test/runStore.test.ts`

**Interfaces (Produces):** `useRun` state `{ run: RunRecord | null; status: RunStatus | null; nodes: Record<string,{status:'idle'|'running'|'done'|'failed'|'waiting'; iteration:number; preview?:string; chunks:string; error?:string; durationMs?:number}>; timeline: TimelineRow[]; log: LogLine[]; outputs: Record<string,Record<number,any>>; cost:number; tokensIn:number; tokensOut:number; pendingInput: {nodeId,prompt,schema} | null; runs: RunRecord[] }`, actions `start(slug, opts)`, `stop()`, `step()`, `provideInput(value)`, `attach(runId)` (opens `ws.ts` `connectRun(runId, afterSeq, onEvent, onClose)` with reconnect + `after=seq`), `applyEvent(e: RunEvent)` (pure reducer, exported for tests), `loadRuns(slug)`. `TimelineRow = {nodeId,title,iteration,status,durationMs,cost?,note?}`.
RunPanel: tabs Timeline | Log | Outputs | Cost; collapsible to a 30 px bar; Outputs tab shows the selected node's outputs per iteration with blob refs fetched on expand. HumanInputDialog: modal when `pendingInput` is set; text/json/boolean input by schema; submit → `provideInput`.

- [ ] **Step 1: Write failing tests** for `applyEvent`: `node_started sets running and iteration`, `node_chunk appends preview`, `node_finished sets done, duration and timeline row`, `node_failed sets failed with error`, `node_waiting_input sets pendingInput`, `usage accumulates cost`, `run_finished sets status`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** → PASS; build passes.
- [ ] **Step 5: Commit** `feat: run store, live run controls, and run panel`
- [ ] **Step 6: File eyeball tasks** (feature `run-stage1`, path `/?workflow=example-loop`): "Clicking `Run` turns the `Draft` node's ring amber while it runs and green when done, and the Timeline lists `Draft` three times with iterations 1, 2, 3"; "Clicking `Stop` during a run changes the status chip to `stopped` within two seconds and no node stays amber"; "The `Human input` node opens a dialog, and submitting `ok` lets the run finish with status `completed`"; "Collapsing the run panel leaves a single status line at the bottom and the canvas grows to fill the space".

---

### Task 17: Example workflow, production static serving, README, services proposal

**Files:**
- Create: `workflows/example-loop.json`, `README.md`
- Modify: `backend/app/main.py` (mount `frontend/dist` at `/` when present, SPA fallback), `scripts/dev.sh`
- Test: `backend/tests/test_example_workflow.py`

Example workflow (provider `fake` so it runs with no keys): `goal` ("Write a two-sentence product blurb"; criteria ["mentions the price", "under 60 words"]) → `text` (brief) → `llm_call` "Draft" (inputs `["brief","feedback"]`, prompt uses both) → `python_code` "Score" (inputs `["draft","feedback"]`, outputs `["score","critique"]`, code: `fb = inputs['feedback'] or ''; score = 9 if fb else 6; critique = '' if fb else 'mention the price'`) → `loop` "Until score ≥ 8" (`until: "score >= 8"`, `max: 3`; `retry`→Draft.`feedback` as back-edge, `done`→ `human_input` "Approve?" → `python_code` "Save" writes `data/out/blurb.md`) and loop `done` also → goal.`result`.

- [ ] **Step 1: Write failing test** `test_example_workflow_runs_to_completion_with_fake_provider`: load `workflows/example-loop.json` through the API, start a run, feed the human input `"ok"` when `waiting`, assert status `completed`, Draft ran ≥ 2 iterations, `goal_result` is set.
- [ ] **Step 2: Run** → FAIL. **Step 3: Write the workflow JSON and static mount.** **Step 4: Run full backend + frontend suites** → PASS; `npm run build` then `uvicorn app.main:app --port 7440` serves the UI at `http://localhost:7440`.
- [ ] **Step 5: README** with: prerequisites, `.env` keys, `scripts/dev.sh`, the two test scripts and the 3 GB / 4 worker rule, how to add a node type (one file + `register_builtin`).
- [ ] **Step 6: Commit** `feat: example loop workflow, static serving, README`
- [ ] **Step 7: Propose eyeball services** to the owner in chat (do not write `.eyeball/services.json` without a yes): service `api` cwd `backend` start `.venv/bin/uvicorn app.main:app --port 7440`, health `http://localhost:7440/healthz`; service `web` cwd `frontend` start `bash -lc 'source ~/.nvm/nvm.sh && npm run dev'`, url `http://localhost:7441`.
- [ ] **Step 8: Re-file or reopen** the eyeball tasks from Tasks 14–16 with path `/?workflow=example-loop` where they were filed against `/`.

---

## Self-review notes

- Spec coverage: §5 Goal/Node/Edge/Run → Tasks 3, 5; §6 all nine rules + sub-workflow note (sub-workflow/parallel map are stage 2, not here) → Tasks 6, 7, 12; §7 stage-1 node set → Tasks 8, 9, 11; §8 → Task 8; §9 providers (Anthropic, OpenAI-compatible, catalog, .env) → Tasks 4, 10; local in-process transformers is stage 3; §10 ports/paths → Tasks 1, 13; §11 UI regions → Tasks 14–16 (overlay inspector mode explicitly deferred); §12 persistence → Tasks 4, 5; §13 contract incl. `ports(config)` and port types → Task 2; §14 stage 1 → all.
- Type consistency: `RunContext.usage(tokens_in, tokens_out, model)` is introduced in Task 11 and consumed in Task 12; `Scheduler.run(..., only_node=False)` is introduced in Task 12. Both are noted in their Interfaces blocks. `RunSettings` is the name used for workflow settings (the `Settings_` line in Task 3 is that class; `Settings` without suffix is the app config in Task 1).
- Review Focus items each have a named test: 1 → Task 3 `test_edge_to_missing_port_is_warning_and_dropped`; 2 → Task 10 `test_http_500_raises_provider_error_with_status` + Task 11 `test_retries_then_fails_with_provider_message`; 3 → Task 9 `test_cancel_kills_sleeping_process_within_2s` + Task 12 `test_stop_endpoint_marks_stopped`; 4 → Task 12 `test_ws_replays_then_eof_after_finish`; 5 → Task 12 `test_workflow_save_during_run_does_not_change_snapshot`.

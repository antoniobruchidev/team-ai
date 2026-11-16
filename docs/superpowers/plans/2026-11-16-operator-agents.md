# Operator Agents (Claude Code and OpenCode) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Each workflow's Operator can be Claude Code (unchanged) or OpenCode on any provider, behind one agent adapter interface.

**Architecture:**
- A new package `backend/app/operator/agents/` defines the `OperatorAgent` interface and two adapters.
- `OperatorService` keeps everything agent-neutral: locks, session rows, the PTY pump, the terminal bus,
  status assembly and stop. It asks the adapter for everything else.
- Claude Code keeps pulling wakes through the MCP channel. For OpenCode, the service pushes wakes to
  OpenCode's HTTP server, and an adapter poll loop reports busy/idle, turn replies and stray permission
  requests.

**Tech Stack:** Python 3.13, FastAPI, httpx, aiosqlite; React + TypeScript + zustand; OpenCode v2.3.0 (`@opencode/cli`).

**Spec:** `docs/superpowers/specs/2026-11-16-operator-agents-design.md`

## Global Constraints

- **Tests:** run only through `scripts/test.sh` (backend) and `scripts/test-web.sh` (frontend). Never bare `pytest` or `vitest`.
- **No real agents in tests:** the automated tests never start a real `opencode` and never make a paid API call. The fake from Task 6 stands in.
- **Claude Code unchanged:** an existing Claude Code Operator behaves exactly as today. Existing operator tests pass unchanged, except for edits that only follow moved code.
- **Defaults:** `operator_agent` is `"claude_code"`, so every existing workflow is unchanged. Rows created before this change count as `claude_code`.
- **Provider keys:** never in argv, never in a file in the repo, never logged. Only the key of the chosen model's provider is passed, and only to the OpenCode server process.
- **No asking:** an OpenCode Operator never stops to ask a permission question. The permission list contains no `ask` rule, and any request raised anyway is answered `reject`.
- **Monitor mode:** the backend's monitor-mode 403 stays the real guard. Nothing here weakens it.
- **Files:** go in the per-workflow operator dir with the existing modes, 0640 with an OS user and 0600 without (`files.file_mode`).
- **Version pin:** OpenCode `@opencode/cli@2.3.0`. Endpoint shapes are those of that version's `GET /openapi.json`.
- **Ports:** backend 7440, Vite 7441, and 8000 is taken. OpenCode servers take a free loopback port picked per Start.
- **No secrets in commits:** no real hostnames, IPs or secrets in commits (the repo is public).
- **Commits:** after every task, with the message the task gives. End each with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- **Eyeball tasks:** filed only after the commit. A filed task is never a claim that the change works.

## Review Focus

1. **Wake arrives while the OpenCode server is still starting or briefly unreachable.** The wake stays undelivered and is pushed again, never lost and never marked delivered early. Test: `test_push_retries_until_server_accepts` (Task 8).
2. **Switching agent, then switching back.** Each agent resumes its own last conversation, and a Claude UUID is never passed to OpenCode or the reverse. Test: `test_switch_back_resumes_each_agents_own_session` (Task 7).
3. **Model whose provider has no key in `.env`, or is not in `models.yaml`.** Start is refused with a 409 naming the variable, and no process is left running. Tests: `test_start_refused_without_provider_key`, `test_start_refused_for_unknown_provider` (Task 7).
4. **Stop in setup 2b, where `sudo` is the direct child.** Both the pane process and the server die, and the forced kill targets the real OpenCode pids under sudo. Test: `test_opencode_stop_kills_both_under_fake_sudo` (Task 7).
5. **An OpenCode turn that ends while no wake caused it** (the owner typed in the pane). Its reply is still recorded, with cause `owner` and no stale wake causes. Test: `test_reply_without_wake_has_owner_cause` (Task 8).

---

### Task 1: Agent and model per workflow, agent per session row

**Files:**
- Modify: `backend/app/store/runs.py`:
  - `_SCHEMA` (`workflow_settings` and `operator_sessions`);
  - `_migrate`;
  - `get_workflow_settings`;
  - `operator_session_start`;
  - `last_operator_session`.
- Modify: `backend/app/api/operator.py` (a new route).
- Modify: `backend/app/operator/service.py`: `status()` reports `agent` and `model`.
- Test: `backend/tests/store/test_operator_settings.py` (new), `backend/tests/api/test_operator_api.py`.

**Interfaces:**
- Produces:
  - `RunStore.get_workflow_settings(slug)` also returns `"operator_agent": str` (default `"claude_code"`) and `"operator_model": str` (default `""`).
  - `RunStore.set_operator_agent(slug: str, agent: str, model: str, by: str) -> None`. It raises `ValueError` for an agent not in `AGENTS = ("claude_code", "opencode")`.
  - `RunStore.operator_session_start(slug, pid, mode, by, os_user=None, agent="claude_code") -> int`
  - `RunStore.last_operator_session(slug, agent: str | None = None) -> dict | None`. With `agent`, this is the newest row of that agent. Rows written before the migration read as `claude_code`.
  - Route `PUT /api/workflows/{slug}/operator/agent` (owner only), body `{"agent": "claude_code"|"opencode", "model": str}`. It returns the status. It answers 409 `"stop the Operator first"` while running.
  - The status dict gains `"agent"` and `"model"`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_agent_defaults_to_claude_code(store):
    s = await store.get_workflow_settings("wf")
    assert s["operator_agent"] == "claude_code" and s["operator_model"] == ""

async def test_set_operator_agent_round_trips(store):
    await store.set_operator_agent("wf", "opencode", "openai/gpt-5.4-mini", "owner")
    s = await store.get_workflow_settings("wf")
    assert (s["operator_agent"], s["operator_model"]) == ("opencode", "openai/gpt-5.4-mini")
    assert s["operator_mode"] == "edit"  # untouched

async def test_set_operator_agent_rejects_unknown(store):
    with pytest.raises(ValueError):
        await store.set_operator_agent("wf", "codex", "", "owner")

async def test_last_session_per_agent(store):
    a = await store.operator_session_start("wf", 10, "edit", "owner", agent="claude_code")
    b = await store.operator_session_start("wf", 11, "edit", "owner", agent="opencode")
    assert (await store.last_operator_session("wf", "claude_code"))["id"] == a
    assert (await store.last_operator_session("wf", "opencode"))["id"] == b
    assert (await store.last_operator_session("wf"))["id"] == b

async def test_rows_before_migration_read_as_claude_code(legacy_db_store):
    # legacy_db_store: a database created with the old operator_sessions schema holding one row
    row = await legacy_db_store.last_operator_session("wf", "claude_code")
    assert row is not None and row["agent"] == "claude_code"
```

The API test, in `test_operator_api.py`:

```python
async def test_set_agent_refused_while_running(client_running_operator):
    r = await client_running_operator.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": ""})
    assert r.status_code == 409 and "stop the Operator first" in r.text

async def test_status_reports_agent_and_model(client):
    await client.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": "openai/gpt-5.4-mini"})
    st = (await client.get("/api/workflows/wf/operator")).json()
    assert st["agent"] == "opencode" and st["model"] == "openai/gpt-5.4-mini"
```

Use the existing fixtures in these files for a running operator (`FAKE_CLAUDE`). Make the `legacy_db_store` fixture by creating the old table DDL before `RunStore` opens the file.

- [ ] **Step 2: Run them to confirm they fail.** Run `scripts/test.sh tests/store/test_operator_settings.py tests/api/test_operator_api.py -k "agent"`. Expected: FAIL, because `operator_agent` and `set_operator_agent` don't exist yet.

- [ ] **Step 3: Implement it.**
  - Schema: add `operator_agent TEXT NOT NULL DEFAULT 'claude_code'` and `operator_model TEXT NOT NULL DEFAULT ''` to `workflow_settings`, and `agent TEXT NOT NULL DEFAULT 'claude_code'` to `operator_sessions`.
  - Add all three to `_migrate`, which now covers both tables.
  - Write `set_operator_agent` as an upsert, the same shape as `set_operator_mode`.
  - The route checks `request.app.state.operator.is_running(slug)` before writing.

- [ ] **Step 4: Run them to confirm they pass.** Same command, then the whole `scripts/test.sh`. Expected: PASS, and the suite is green.

- [ ] **Step 5: Commit**

```bash
git add backend/app/store/runs.py backend/app/api/operator.py backend/app/operator/service.py backend/tests/store/test_operator_settings.py backend/tests/api/test_operator_api.py
git commit -m "feat(operator): per-workflow Operator agent and model, agent per session row"
```

### Task 2: The adapter interface, with Claude Code moved behind it

**Files:**
- Create: `backend/app/operator/agents/__init__.py`, which holds `get_agent(name, settings) -> OperatorAgent`.
- Create: `backend/app/operator/agents/base.py`, the interface and dataclasses.
- Create: `backend/app/operator/agents/claude_code.py`.
- Modify: `backend/app/operator/service.py` (`_start`, `_pump`, `_resumable`, `report`, `status`, `_stop`, `_killer`).
- Modify: `backend/app/api/voice.py` (voice and key go through the adapter).
- Test: `backend/tests/operator/test_agents.py` (new). The existing `tests/api/test_operator_api.py`, `tests/api/test_voice_api.py` and `tests/operator/*` are the regression gate.

**Interfaces:**
- Consumes: Task 1's `last_operator_session(slug, agent)` and `operator_session_start(..., agent=)`.
- Produces (in `agents/base.py`):

```python
@dataclass
class LaunchContext:
    slug: str
    mode: str            # "edit" | "monitor"
    model: str           # operator_model; "" for the agent's default
    token: str           # this Start's operator token
    resume: str | None   # a session id that passed valid_session_id and resumable
    os_user: str | None
    work: Path           # the per-workflow operator dir
    perm: int            # files.file_mode(settings)

@dataclass
class Launched:
    proc: PtyProcess              # the process shown in the pane
    session_id: str | None        # known at launch (OpenCode); None until reported (Claude Code)
    files: list[Path]             # deleted when the session closes (Claude Code: mcp.json)
    state: Any = None             # adapter-private per-session state

class OperatorAgent(Protocol):
    name: str                     # "claude_code" | "opencode"
    pushes_wakes: bool            # True: the service pushes wakes through deliver()
    has_menus: bool               # True: the owner's menu keys and the phone's choice buttons apply
    def valid_session_id(self, sid: str) -> bool: ...
    def resumable(self, sid: str, recorded: bool) -> bool: ...
    async def launch(self, ctx: LaunchContext) -> Launched: ...
    def on_output(self, launched: Launched, scrollback: bytes) -> bytes | None: ...   # bytes to write back
    async def deliver(self, launched: Launched, wake: dict, busy: bool) -> bool: ...   # push agents only
    def state(self, launched: Launched) -> str | None: ...   # "idle"|"busy"|"disconnected"|None (unknown)
    async def send_text(self, launched: Launched, proc: PtyProcess, text: str) -> None: ...
    def kill_pids(self, launched: Launched, reported_pid: int | None) -> list[int]: ...
    async def close(self, launched: Launched) -> None: ...   # stop helpers and loops; idempotent
```

- `ClaudeCodeAgent` (`name="claude_code"`, `pushes_wakes=False`, `has_menus=True`). It holds what is in `service.py` and `files.py` today:
  - `valid_session_id` is the UUID regex;
  - `resumable` is the current `_resumable`;
  - `launch` writes `mcp.json` and settings and spawns `files.argv(...)`;
  - `on_output` is the channel-prompt auto-confirm, writing `b"\r"` once;
  - `state` returns None, because the service keeps its report and session-file logic for Claude Code;
  - `send_text` is the bracketed paste, 0.15 s, then `\r`, moved from `voice.py`;
  - `kill_pids` returns `[reported_pid]` when it is set.
- `OperatorService.__init__` gains `agents: Callable[[str], OperatorAgent] | None = None`, defaulting to `lambda name: get_agent(name, settings)`, so tests can inject one.
- `_Session` gains `agent: OperatorAgent` and `launched: Launched`.

- [ ] **Step 1: Write the failing tests**

```python
def test_get_agent_names():
    s = Settings()
    assert get_agent("claude_code", s).name == "claude_code"
    with pytest.raises(KeyError):
        get_agent("codex", s)

def test_claude_session_id_rule():
    a = get_agent("claude_code", Settings())
    assert a.valid_session_id("0b7c2f4e-1d2a-4c3b-9e8f-112233445566")
    assert not a.valid_session_id("ses_e1bcd11e6ffeo78XCegfUbyJU4")

def test_claude_on_output_confirms_once():
    a = get_agent("claude_code", Settings())
    launched = Launched(proc=None, session_id=None, files=[])
    prompt = b"Loading development channels ... Enter to confirm"
    assert a.on_output(launched, prompt) == b"\r"
    assert a.on_output(launched, prompt) is None

async def test_service_uses_injected_agent(tmp_settings, run_store, tokens):
    calls = []
    class Probe(ClaudeCodeAgent):
        async def launch(self, ctx):
            calls.append(ctx.slug)
            return await super().launch(ctx)
    svc = OperatorService(tmp_settings, tokens, run_store, Launcher(), agents=lambda n: Probe(tmp_settings))
    await svc.start("wf", "owner")
    assert calls == ["wf"]
    await svc.stop("wf")
```

Use `FAKE_CLAUDE` as `claude_command` in `tmp_settings`, as `test_operator_api.py` does.

- [ ] **Step 2: Run them to confirm they fail.** Run `scripts/test.sh tests/operator/test_agents.py`. Expected: FAIL with `ModuleNotFoundError: app.operator.agents`.

- [ ] **Step 3: Implement it.** Move the code; don't rewrite it.
  - `service._start`:
    - reads `operator_agent` and `operator_model`;
    - takes `last_operator_session(slug, agent.name)`;
    - applies the same-OS-user rule, `valid_session_id` and `resumable`;
    - calls `agent.launch(ctx)`;
    - records the row with `agent=agent.name`;
    - when `launched.session_id` is set, stores it and marks it resumable.
  - `_pump` writes whatever `agent.on_output` returns.
  - `_close` calls `agent.close(launched)` and deletes `launched.files`.
  - `_killer` uses `agent.kill_pids(launched, reported_pid)` and kills each pid through the sudo rule.
  - `report()` uses `agent.valid_session_id` in place of `_UUID`.
  - `voice.py`:
    - voice calls `session.agent.send_text(...)`;
    - `send_key` answers 409 `"this Operator has no menus"` when `not agent.has_menus`.
  - The service gets a small accessor `session_for(slug)` so `voice.py` can reach `agent` and `launched`.

- [ ] **Step 4: Run them to confirm they pass.** Run `scripts/test.sh tests/operator tests/api`, then the whole `scripts/test.sh`. Expected: PASS. Every pre-existing operator, voice and API test passes without edits to its assertions.

- [ ] **Step 5: Commit**

```bash
git add backend/app/operator/agents backend/app/operator/service.py backend/app/api/voice.py backend/tests/operator/test_agents.py
git commit -m "refactor(operator): agent adapter interface; Claude Code moved behind it unchanged"
```

### Task 3: The harness MCP server without Claude Code's extras

**Files:**
- Modify: `backend/app/operator/mcp_server.py`:
  - the `HarnessMcp.__init__` signature;
  - `_dispatch("initialize")`;
  - the `INSTRUCTIONS` constant;
  - `_main`.
- Test: `backend/tests/operator/test_mcp_server.py`.

**Interfaces:**
- Produces:
  - `HarnessMcp(api, slug, channel, ..., claude: bool = True)`.
  - `_main` reads `HARNESS_AGENT` (default `"claude_code"`). For any other value it passes `channel=None` and `claude=False`.
  - With `claude=False`, `initialize` answers the client's `protocolVersion` as given, with capabilities `{"tools": {}}` only, and `instructions` set to `INSTRUCTIONS_PLAIN`. That text describes the tools and says wakes arrive as messages starting with `[harness wake]`, with no `<channel>` wording.

- [ ] **Step 1: Write the failing tests**

```python
async def test_plain_initialize_has_no_claude_channel():
    s = HarnessMcp(FakeApi(), "wf", None, claude=False)
    r = await s._dispatch("initialize", {"protocolVersion": "2025-11-25"})
    assert r["protocolVersion"] == "2025-11-25"
    assert r["capabilities"] == {"tools": {}}
    assert "channel" not in r["instructions"] and "[harness wake]" in r["instructions"]

async def test_claude_initialize_unchanged():
    s = HarnessMcp(FakeApi(), "wf", None)
    r = await s._dispatch("initialize", {"protocolVersion": "2025-11-25"})
    assert "claude/channel" in r["capabilities"]["experimental"]

def test_main_picks_plain_mode_for_opencode(monkeypatch):
    # _harness_kwargs(env) is the small pure helper _main uses to choose channel/claude
    assert _harness_kwargs({"HARNESS_AGENT": "opencode"}) == {"claude": False, "channel": False}
    assert _harness_kwargs({}) == {"claude": True, "channel": True}
```

Use the file's existing fake HTTP client. If there isn't one, an `httpx.AsyncClient` with a `MockTransport` returning 200.

- [ ] **Step 2: Run them to confirm they fail.** Run `scripts/test.sh tests/operator/test_mcp_server.py -k "plain or claude_initialize or main_picks"`. Expected: FAIL, because the `claude` keyword and `_harness_kwargs` don't exist yet.

- [ ] **Step 3: Implement it.** Add `_harness_kwargs(env: Mapping[str, str]) -> dict` and use it in `_main`. Skip the `WsChannel` and the `HARNESS_CLAUDE_DIR` walk when `channel` is False.

- [ ] **Step 4: Run them to confirm they pass.** Run the whole `scripts/test.sh`. Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/operator/mcp_server.py backend/tests/operator/test_mcp_server.py
git commit -m "feat(operator): harness MCP server runs without Claude Code's channel for other agents"
```

### Task 4: OpenCode configuration and the provider key

**Files:**
- Create: `backend/app/operator/agents/opencode_config.py` (pure functions, no I/O apart from reading `.env`).
- Test: `backend/tests/operator/test_opencode_config.py`.

**Interfaces:**
- Consumes: `app.providers.catalog.Catalog` (`config/models.yaml`), and `files.BACKEND` and `files.python`.
- Produces:
  - `class ProviderKeyError(Exception)`. Its message is the text shown to the owner.
  - `provider_key(model: str, catalog: Catalog, env_file: Path) -> tuple[str, str] | None`.
    - It returns `(variable_name, value)`. It returns None for a provider with no `api_key_env` (`local`), and for an empty model.
    - It raises `ProviderKeyError("<provider> is not in config/models.yaml")` for an unknown provider.
    - It raises `ProviderKeyError("set <NAME> in .env")` for a missing or empty key.
    - It reads with `dotenv_values`.
  - `config(mode: str, model: str, catalog: Catalog, harness_env: dict[str, str], python: Path, tokens_dir: Path, tickets_dir: Path, prompt_file: Path, skills_dir: Path) -> dict`. That is the JSON passed as `OPENCODE_CONFIG_CONTENT`:
    - `model` when `model` is set;
    - `mcp.servers.harness = {"type": "local", "command": [str(python), "-P", "-m", "app.operator.mcp_server"], "environment": {**harness_env, "HARNESS_AGENT": "opencode", "PYTHONPATH": str(BACKEND)}}`;
    - `permissions`, see the test below;
    - `instructions = [str(prompt_file)]` and `skills = [str(skills_dir)]`;
    - for a catalog provider of kind `openai_compat` whose name is not one of OpenCode's built-ins (`openai`, `anthropic`, `openrouter`), a `providers.<name>` entry: `{"package": "@opencode/ai/providers/openai-compatible", "settings": {"baseURL": <base_url>}, "env": [<api_key_env>]}`.
  - `OPENCODE_BUILTIN_PROVIDERS = ("openai", "anthropic", "openrouter")`

- [ ] **Step 1: Write the failing tests**

```python
def test_permissions_edit_mode(cat, tmp_path):
    c = config("edit", "openai/gpt-5.4-mini", cat, {"HARNESS_SLUG": "wf"}, Path("/py"), tmp_path / "tok", tmp_path / "tix",
               tmp_path / "p.md", tmp_path / "skills")
    rules = c["permissions"]
    assert rules[0] == {"action": "*", "resource": "*", "effect": "allow"}
    assert all(r["effect"] != "ask" for r in rules)
    for res in ("workflows/**", "data/**", "config/**", ".env"):
        assert {"action": "edit", "resource": res, "effect": "deny"} in rules
    tok = str((tmp_path / "tok").resolve())
    assert {"action": "read", "resource": f"{tok}/**", "effect": "deny"} in rules
    assert {"action": "edit", "resource": f"{tok}/**", "effect": "deny"} in rules
    assert {"action": "shell", "resource": "*", "effect": "deny"} not in rules

def test_permissions_monitor_denies_shell(cat, tmp_path):
    c = config("monitor", "", cat, {}, Path("/py"), tmp_path, tmp_path, tmp_path / "p.md", tmp_path)
    assert {"action": "shell", "resource": "*", "effect": "deny"} in c["permissions"]
    assert "model" not in c

def test_harness_server_entry(cat, tmp_path):
    c = config("edit", "", cat, {"HARNESS_SLUG": "wf"}, Path("/py"), tmp_path, tmp_path, tmp_path / "p.md", tmp_path)
    h = c["mcp"]["servers"]["harness"]
    assert h["command"] == ["/py", "-P", "-m", "app.operator.mcp_server"]
    assert h["environment"]["HARNESS_AGENT"] == "opencode" and h["environment"]["HARNESS_SLUG"] == "wf"

def test_deepinfra_becomes_custom_provider(cat, tmp_path):
    c = config("edit", "deepinfra/meta-llama/x", cat, {}, Path("/py"), tmp_path, tmp_path, tmp_path / "p.md", tmp_path)
    p = c["providers"]["deepinfra"]
    assert p["settings"]["baseURL"] == "https://api.deepinfra.com/v1/openai" and p["env"] == ["DEEPINFRA_API_KEY"]

def test_provider_key(cat, tmp_path):
    env = tmp_path / ".env"; env.write_text("OPENAI_API_KEY=sk-test\n")
    assert provider_key("openai/gpt-5.4-mini", cat, env) == ("OPENAI_API_KEY", "sk-test")
    assert provider_key("local/qwen", cat, env) is None
    with pytest.raises(ProviderKeyError, match="set DEEPINFRA_API_KEY in .env"):
        provider_key("deepinfra/x", cat, env)
    with pytest.raises(ProviderKeyError, match="nope is not in config/models.yaml"):
        provider_key("nope/x", cat, env)

def test_config_never_contains_the_key(cat, tmp_path):
    c = config("edit", "openai/gpt-5.4-mini", cat, {}, Path("/py"), tmp_path, tmp_path, tmp_path / "p.md", tmp_path)
    assert "sk-" not in json.dumps(c)
```

`cat` is a `Catalog` built from the repo's `config/models.yaml`.

- [ ] **Step 2: Run them to confirm they fail.** Run `scripts/test.sh tests/operator/test_opencode_config.py`. Expected: FAIL on import.

- [ ] **Step 3: Implement it.** Write the two functions as specified. The read and edit denies are the same set as `files.write_settings`, in OpenCode's rule form. The tokens and tickets dirs use absolute resolved paths.

- [ ] **Step 4: Run them to confirm they pass.** Same command. Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/operator/agents/opencode_config.py backend/tests/operator/test_opencode_config.py
git commit -m "feat(operator): OpenCode config and provider-key resolution for the Operator"
```

### Task 5: OpenCode HTTP client

**Files:**
- Create: `backend/app/operator/agents/opencode_client.py`
- Test: `backend/tests/operator/test_opencode_client.py`, using `httpx.MockTransport`.

**Interfaces:**
- Produces `class OpenCodeClient` and `class OpenCodeError(Exception)`. Endpoints, as in v2.3.0's `openapi.json`:

```python
class OpenCodeClient:
    def __init__(self, base_url: str, password: str, http: httpx.AsyncClient | None = None): ...  # Basic auth user "opencode"
    async def healthy(self) -> bool: ...                                      # GET /api/session -> 200
    async def create_session(self, directory: Path, title: str) -> str: ...   # POST /api/session {"title", "location": {"directory"}} -> data.id
    async def session_exists(self, sid: str) -> bool: ...                     # GET /api/session/{sid}: 200 True, 404 False
    async def synthetic(self, sid: str, text: str, description: str, delivery: str, metadata: dict) -> None: ...  # POST .../synthetic
    async def prompt(self, sid: str, text: str) -> None: ...                  # POST .../prompt {"text", "delivery": "queue"}
    async def active(self) -> set[str]: ...                                   # GET /api/session/active -> keys of data
    async def last_assistant_text(self, sid: str) -> tuple[str, str] | None: ...  # GET .../message?type=assistant&order=desc&limit=1 -> (message id, joined "text" parts)
    async def pending_permissions(self, sid: str) -> list[str]: ...           # GET .../permission -> data[].id
    async def reject_permission(self, sid: str, request_id: str) -> None: ... # POST .../permission/{id}/reply {"decision": "reject"}
```

- Any non-2xx response, or a connection error, raises `OpenCodeError`, except `session_exists` 404 and `healthy`, which return False.
- `last_assistant_text` joins the `text` of the items in `content` whose `type == "text"`, skipping `reasoning`. It returns None when there is no assistant message.

- [ ] **Step 1: Write the failing tests.** One per method. Each asserts the request method, path, JSON body and the Basic auth header (`opencode:<password>`), using `MockTransport` handlers. They also cover:

```python
async def test_last_assistant_text_skips_reasoning():
    body = {"data": [{"id": "msg_1", "type": "assistant", "content": [
        {"type": "reasoning", "text": "thinking"}, {"type": "text", "text": "Spike ticket — status: live."}]}]}
    c = client_returning(200, body)
    assert await c.last_assistant_text("ses_x") == ("msg_1", "Spike ticket — status: live.")

async def test_synthetic_error_raises():
    c = client_returning(503, {})
    with pytest.raises(OpenCodeError):
        await c.synthetic("ses_x", "t", "d", "queue", {})

async def test_session_exists_404_is_false():
    assert await client_returning(404, {}).session_exists("ses_x") is False
```

`client_returning(status, body)` is a test helper whose `MockTransport` answers every request with that status and body. For a list endpoint, the helper wraps the list the way the real API does: `{"data": [...]}`. The page form `{"data": {"items": [...]}}` must be accepted too, because the spike saw both shapes.

- [ ] **Step 2: Run them to confirm they fail.** Run `scripts/test.sh tests/operator/test_opencode_client.py`. Expected: FAIL on import.

- [ ] **Step 3: Implement it** with one shared `httpx.AsyncClient`: timeout 10 s, `base_url`, and `auth=("opencode", password)`.

- [ ] **Step 4: Run them to confirm they pass.** Same command. Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/operator/agents/opencode_client.py backend/tests/operator/test_opencode_client.py
git commit -m "feat(operator): OpenCode v2 HTTP client for sessions, wakes, replies and permissions"
```

### Task 6: A fake `opencode` for tests

**Files:**
- Create: `backend/tests/operator/fake_opencode.py`, an executable Python script with no third-party imports.
- Test: `backend/tests/operator/test_fake_opencode.py`.

**Interfaces:**
- Produces the script `fake_opencode.py`, which behaves like the real binary in the two forms the adapter runs:
  - **`fake_opencode.py serve --hostname H --port P`:**
    - It serves Basic auth with user `opencode` and password `$OPENCODE_PASSWORD`, answering 401 otherwise.
    - It implements the eight endpoints of Task 5 in memory.
    - It appends each request as a JSON line `{"method", "path", "body"}` to `$FAKE_OPENCODE_LOG`.
    - When `$FAKE_OPENCODE_LOG` names a file, it also writes `{"env": {...}}` once at start. That records `OPENCODE_CONFIG_CONTENT`, the `XDG_*` variables and every `*_API_KEY` variable's **name only**, never the value.
    - A `synthetic` or `prompt` request makes the session "active" for `$FAKE_OPENCODE_TURN_S` seconds (default 0.3). It then stores the assistant message `{"type": "assistant", "content": [{"type": "text", "text": "reply to: <text>"}]}`.
    - With `$FAKE_OPENCODE_DOWN_FOR_S` set, `synthetic` answers 503 for that many seconds after start.
  - **`fake_opencode.py --server URL --session SID DIR`** (the pane): prints `fake-opencode tui <SID>`, then echoes stdin, like `FAKE_CLAUDE`.
  - Signals: SIGTERM exits. `$FAKE_OPENCODE_STUBBORN=1` ignores SIGTERM, for the kill-fallback tests.

- [ ] **Step 1: Write the failing test.** Start `serve` on a free port with a password. Then:
  - check that an `OpenCodeClient` (Task 5) can create a session, send a synthetic, see it in `active()`;
  - after 0.5 s, check that `last_assistant_text` returns `"reply to: …"`;
  - check that a wrong password gets 401;
  - check that the log has the `env` line with no key values.

- [ ] **Step 2: Run it to confirm it fails.** Run `scripts/test.sh tests/operator/test_fake_opencode.py`. Expected: FAIL, because the script doesn't exist yet.

- [ ] **Step 3: Implement the script** with `http.server.ThreadingHTTPServer`.

- [ ] **Step 4: Run it to confirm it passes.** Same command. Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/tests/operator/fake_opencode.py backend/tests/operator/test_fake_opencode.py
git commit -m "test(operator): fake opencode server and pane for adapter tests"
```

### Task 7: The OpenCode adapter: launch, resume and stop

**Files:**
- Create: `backend/app/operator/agents/opencode.py`
- Modify: `backend/app/config.py`. New settings:
  - `opencode_command: list[str] = ["opencode"]`;
  - `operator_opencode: Path | None = None` (in 2b this defaults to `<that user's home>/.local/bin/opencode`);
  - `opencode_poll_s: float = 1.0`.
- Modify: `backend/app/operator/agents/__init__.py` (register `"opencode"`).
- Modify: `backend/app/api/operator.py`. `start_operator` already maps `RuntimeError` to 409; `ProviderKeyError` must also become 409.
- Test: `backend/tests/api/test_operator_opencode_api.py` (new).

**Interfaces:**
- Consumes:
  - Task 2's interface;
  - Task 4's `config` and `provider_key`;
  - Task 5's `OpenCodeClient`;
  - Task 6's fake, set as `opencode_command = [sys.executable, fake_opencode.py]`.
- Produces: `OpenCodeAgent(settings, catalog)` with `name="opencode"`, `pushes_wakes=True` and `has_menus=False`.
  - `valid_session_id(sid)` is `re.fullmatch(r"ses_[A-Za-z0-9]+", sid)`.
  - **`resumable(sid, recorded)`** returns `recorded`. Existence is checked at launch with `session_exists`, and a missing session gets a fresh one.
  - **`launch(ctx)`:**
    1. Resolve the key with `provider_key`; a `ProviderKeyError` propagates.
    2. Pick a free loopback port and a random password (`secrets.token_urlsafe(24)`).
    3. Write `operator-prompt.md` into `ctx.work`. Its text is `files.system_prompt(...)`, with "operator" skill wording that holds for OpenCode.
    4. Build the env:
       - the backend env minus `HARNESS_*`;
       - `TERM`;
       - `OPENCODE_PASSWORD`;
       - `OPENCODE_CONFIG_CONTENT=json.dumps(config(...))`;
       - `XDG_{CONFIG,DATA,STATE,CACHE}_HOME=<work>/opencode/{config,data,state,cache}`;
       - the key variable when there is one.
    5. Spawn the server, `[*cmd, "serve", "--hostname", "127.0.0.1", "--port", str(port)]`, with `asyncio.create_subprocess_exec`. Its stdout and stderr go to `<work>/opencode/server.log`. cwd is REPO.
    6. Wait for `healthy()`, up to 30 s, then raise `RuntimeError("OpenCode server did not start")`.
    7. Use `ctx.resume` if `session_exists`, else `create_session(REPO, f"Operator · {slug}")`.
    8. Spawn the pane through `launcher.spawn` with `[*cmd, "--server", url, "--session", sid, str(REPO)]`. The pane's env has only `OPENCODE_PASSWORD`, the `XDG_*` variables and `TERM` added, never the key or `OPENCODE_CONFIG_CONTENT`.
    9. Return a `Launched` whose `state` is an `_OcState` holding the client, the server process, the password and the poll task (Task 8).
  - **`cmd` in 2b** is `[*settings.operator_sudo, f"--preserve-env={names}", "-u", user, "--", opencode]`. `names` is the comma-joined env names the process needs:
    - the server: `OPENCODE_PASSWORD`, `OPENCODE_CONFIG_CONTENT`, the four `XDG_*` variables and the key name;
    - the pane: `OPENCODE_PASSWORD` and the four `XDG_*` variables.
  - **In 2a**, `cmd` is `settings.opencode_command`.
  - **`kill_pids(launched, reported_pid)`** returns the server's and the pane's real pids. Under sudo those are the direct children of each sudo process, read from `/proc/<pid>/task/<pid>/children`.
  - **`close(launched)`** cancels the poll task, sends SIGTERM to the server (in 2b through the hang-up and kill path), waits up to 5 s, then closes the client.
  - `send_text` is defined in Task 9; until then it raises `NotImplementedError`.
- The service, unchanged from Task 2, records `launched.session_id` and resumable=True at launch.

- [ ] **Step 1: Write the failing tests.** Set the workflow to `opencode` with model `openai/gpt-5.4-mini`. Use `.env` `OPENAI_API_KEY=sk-test` in a tmp env file (`settings.env_file`) and the fake.

```python
async def test_opencode_start_runs_server_and_pane(client, fake_log):
    r = await client.post("/api/workflows/wf/operator/start")
    assert r.status_code == 202
    st = (await client.get("/api/workflows/wf/operator")).json()
    assert st["agent"] == "opencode" and st["session_id"].startswith("ses_")
    env = first_env_line(fake_log)
    assert "OPENAI_API_KEY" in env["key_names"] and "sk-test" not in fake_log.read_text()
    cfg = json.loads(env["OPENCODE_CONFIG_CONTENT"])
    assert cfg["mcp"]["servers"]["harness"]["environment"]["HARNESS_AGENT"] == "opencode"

async def test_opencode_pane_argv_has_no_key(client, captured_spawns):
    await client.post("/api/workflows/wf/operator/start")
    pane = captured_spawns[-1]
    assert pane.argv[pane.argv.index("--server") + 1].startswith("http://127.0.0.1:")
    assert pane.argv[pane.argv.index("--session") + 1].startswith("ses_")
    assert all("sk-test" not in a for a in pane.argv) and "OPENAI_API_KEY" not in pane.env
    assert "OPENCODE_CONFIG_CONTENT" not in pane.env

async def test_start_refused_without_provider_key(client_no_key):
    r = await client_no_key.post("/api/workflows/wf/operator/start")
    assert r.status_code == 409 and "set OPENAI_API_KEY in .env" in r.text
    assert (await client_no_key.get("/api/workflows/wf/operator")).json()["state"] == "stopped"

async def test_start_refused_for_unknown_provider(client):
    await client.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": "nope/x"})
    r = await client.post("/api/workflows/wf/operator/start")
    assert r.status_code == 409 and "nope is not in config/models.yaml" in r.text

async def test_opencode_resumes_after_stop(client):
    await client.post("/api/workflows/wf/operator/start")
    sid = (await client.get("/api/workflows/wf/operator")).json()["session_id"]
    await client.post("/api/workflows/wf/operator/stop")
    await client.post("/api/workflows/wf/operator/start")
    assert (await client.get("/api/workflows/wf/operator")).json()["session_id"] == sid

async def test_switch_back_resumes_each_agents_own_session(client):
    # Claude first (FAKE_CLAUDE plus a fake session report giving a UUID), then OpenCode, then Claude again
    claude_sid = await start_claude_with_reported_session(client)
    await client.post("/api/workflows/wf/operator/stop")
    await client.put("/api/workflows/wf/operator/agent", json={"agent": "opencode", "model": "openai/gpt-5.4-mini"})
    await client.post("/api/workflows/wf/operator/start")
    oc_sid = (await client.get("/api/workflows/wf/operator")).json()["session_id"]
    assert oc_sid.startswith("ses_") and oc_sid != claude_sid
    await client.post("/api/workflows/wf/operator/stop")
    await client.put("/api/workflows/wf/operator/agent", json={"agent": "claude_code", "model": ""})
    argv = await start_claude_capture_argv(client)
    assert argv[argv.index("--resume") + 1] == claude_sid

async def test_opencode_stop_kills_both_under_fake_sudo(client_2b_stubborn):
    await client_2b_stubborn.post("/api/workflows/wf/operator/start")
    pids = opencode_pids(client_2b_stubborn)          # server and pane, real children of the fake sudo
    await client_2b_stubborn.post("/api/workflows/wf/operator/stop")
    assert all(not pid_alive(p) for p in pids)
```

Reuse the 2b pattern from `test_operator_api.py`: `fake_sudo.py` and `STUBBORN_CLAUDE`. The `STUBBORN` analogue here is `FAKE_OPENCODE_STUBBORN=1`. The helpers `start_claude_with_reported_session` and `start_claude_capture_argv` post a session report the way the existing tests do.

- [ ] **Step 2: Run them to confirm they fail.** Run `scripts/test.sh tests/api/test_operator_opencode_api.py`. Expected: FAIL with `KeyError: 'opencode'` from `get_agent`.

- [ ] **Step 3: Implement `OpenCodeAgent`** as specified. Choose the free port by binding a socket to `127.0.0.1:0`, reading the port and closing the socket.

- [ ] **Step 4: Run them to confirm they pass.** Run the same command, then the whole `scripts/test.sh`. Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/operator/agents/opencode.py backend/app/operator/agents/__init__.py backend/app/config.py backend/app/api/operator.py backend/tests/api/test_operator_opencode_api.py
git commit -m "feat(operator): OpenCode adapter: server plus pane, per-workflow state, resume, stop in 2a and 2b"
```

### Task 8: Pushed wakes, status, replies and stray permission requests

**Files:**
- Modify: `backend/app/operator/service.py`. New `_push_wakes(slug, session)` task, started for agents with `pushes_wakes`. `status()` uses `agent.state(launched)` when it is not None.
- Modify: `backend/app/operator/agents/opencode.py`: `deliver`, `state`, and the poll loop.
- Modify: `backend/app/main.py`: pass `wake` and `replies` to `OperatorService`.
- Test: `backend/tests/api/test_operator_opencode_api.py`.

**Interfaces:**
- Consumes:
  - `WakeService.replay(slug) -> list[dict]` (frames `{"type": "wake", "id", "content", "meta"}`);
  - `wake.bus` with `bus_key(slug)`;
  - `WakeService.mark_delivered(id, slug=)`;
  - `run_store.wake_get(id)`;
  - `Replies.note_wake(slug, port, value)`, `Replies.note_cause(slug, cause)` and `Replies.add(slug, text)`.
- Produces:
  - `OperatorService(..., wake=None, replies=None)`.
  - **`_push_wakes`** does what the `/ws/operator/{slug}/channel` route does: subscribe first, replay, skip doubles, then stream. For each frame it calls `agent.deliver(launched, frame, busy=(agent.state(launched) == "busy"))`.
    - On True: `mark_delivered`, then `note_wake` with the row's port and value, exactly as `_channel_acks` does.
    - On False: retry the same frame every 2 s, in order, until True or the session closes.
  - **`OpenCodeAgent.deliver`** calls `client.synthetic(sid, text=frame["content"], description=f"harness wake: {summary}", delivery="steer" if busy else "queue", metadata={"wake_id": str(id), **frame["meta"]})`. It returns False on `OpenCodeError`. `summary` is the first line of `content`, cut at 80 characters.
  - **The poll loop**, every `opencode_poll_s`:
    - `active()` sets busy or idle;
    - an `OpenCodeError` sets `disconnected`;
    - on a busy→idle edge, `last_assistant_text` is fetched. If the message id differs from the last one recorded, the text goes to `replies.add(slug, text)`;
    - every pending permission id is rejected.
  - **`state()`** returns the last polled value. It returns None before the first poll, so the status shows `starting`.
  - Typed input in the pane (an OpenCode turn with no wake) still produces a reply. `Replies.add` attributes causes from the noted wakes; when none were noted since the last reply, the poll loop first calls `note_cause(slug, "owner")`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_wake_pushed_as_synthetic_and_marked_delivered(client, fake_log, enqueue_wake):
    await client.post("/api/workflows/wf/operator/start")
    wid = await enqueue_wake("wf", port="ticket", value={"id": 26, "event": "live", "pr_title": "x", "commit": "abc"})
    req = await wait_for_request(fake_log, "/synthetic")
    assert req["body"]["delivery"] == "queue" and req["body"]["metadata"]["wake_id"] == str(wid)
    assert req["body"]["description"].startswith("harness wake: ")
    assert await wake_delivered(wid)

async def test_open_wakes_replayed_on_start(client, fake_log, enqueue_wake):
    wid = await enqueue_wake("wf", port="ticket", value={"id": 1, "event": "live", "pr_title": "x", "commit": "c"})
    await client.post("/api/workflows/wf/operator/start")
    assert (await wait_for_request(fake_log, "/synthetic"))["body"]["metadata"]["wake_id"] == str(wid)

async def test_wake_while_busy_is_steered(client, fake_log, enqueue_wake, slow_turns):  # FAKE_OPENCODE_TURN_S=3
    await client.post("/api/workflows/wf/operator/start")
    await enqueue_wake("wf", port="ticket", value={"id": 1, "event": "live", "pr_title": "x", "commit": "c"})
    await wait_state(client, "busy")
    await enqueue_wake("wf", port="ticket", value={"id": 2, "event": "live", "pr_title": "y", "commit": "d"})
    reqs = await wait_for_requests(fake_log, "/synthetic", 2)
    assert reqs[1]["body"]["delivery"] == "steer"

async def test_push_retries_until_server_accepts(client_down_2s, fake_log, enqueue_wake):
    await client_down_2s.post("/api/workflows/wf/operator/start")
    wid = await enqueue_wake("wf", port="ticket", value={"id": 3, "event": "live", "pr_title": "x", "commit": "c"})
    await asyncio.sleep(0.5)
    assert not await wake_delivered(wid)
    await wait_for_request(fake_log, "/synthetic", status=200, timeout=8)
    assert await wake_delivered(wid)

async def test_reply_recorded_with_wake_cause(client, enqueue_wake):
    await client.post("/api/workflows/wf/operator/start")
    await enqueue_wake("wf", port="ticket", value={"id": 26, "event": "live", "pr_title": "x", "commit": "c"})
    replies = await wait_replies(client, 1)
    assert replies[0]["text"].startswith("reply to: ") and "ticket_live" in replies[0]["causes"]

async def test_reply_without_wake_has_owner_cause(client, fake_prompt_direct):
    await client.post("/api/workflows/wf/operator/start")
    await fake_prompt_direct("hello")   # POST /prompt straight to the fake, as if typed in the pane
    replies = await wait_replies(client, 1)
    assert replies[0]["causes"] == ["owner"]

async def test_stray_permission_request_rejected(client, fake_log, fake_add_permission):
    await client.post("/api/workflows/wf/operator/start")
    rid = await fake_add_permission()
    req = await wait_for_request(fake_log, f"/permission/{rid}/reply")
    assert req["body"] == {"decision": "reject"}

async def test_status_starting_then_idle(client):
    r = await client.post("/api/workflows/wf/operator/start")
    assert r.json()["state"] in ("starting", "idle")
    await wait_state(client, "idle")
```

The fake (Task 6) needs a test-only endpoint `POST /test/permission` that adds a pending permission request and returns its id. Add it in this task. Check the `replies` causes field name and the `ticket_live` cause against `replies.py` before relying on them.

- [ ] **Step 2: Run them to confirm they fail.** Run `scripts/test.sh tests/api/test_operator_opencode_api.py -k "wake or reply or permission or status"`. Expected: FAIL. No `/synthetic` request is ever logged.

- [ ] **Step 3: Implement it** as specified. `_push_wakes` is cancelled in `_close`.

- [ ] **Step 4: Run them to confirm they pass.** Run the same command, then the whole `scripts/test.sh`. Expected: PASS. The Claude Code channel tests are unchanged.

- [ ] **Step 5: Commit**

```bash
git add backend/app/operator/service.py backend/app/operator/agents/opencode.py backend/app/main.py backend/tests/operator/fake_opencode.py backend/tests/api/test_operator_opencode_api.py
git commit -m "feat(operator): push wakes to OpenCode, poll its state and replies, reject stray permission asks"
```

### Task 9: Owner input for OpenCode

**Files:**
- Modify: `backend/app/operator/agents/opencode.py` (`send_text`).
- Test: `backend/tests/api/test_voice_api.py`.

**Interfaces:**
- Consumes: Task 2's `voice.py` routing through `agent.send_text`, and the 409 from `send_key` for `has_menus=False`.
- Produces: `OpenCodeAgent.send_text(launched, proc, text)`, which calls `client.prompt(sid, text)` and never writes to the PTY.

- [ ] **Step 1: Write the failing tests**

```python
async def test_voice_goes_to_opencode_as_prompt(opencode_client_with_transcriber, fake_log):
    await opencode_client_with_transcriber.post("/api/workflows/wf/operator/start")
    r = await opencode_client_with_transcriber.post("/api/workflows/wf/operator/voice", files={"audio": ("a.webm", b"x", "audio/webm")})
    assert r.json()["text"] == "hello from the fake transcriber"
    req = await wait_for_request(fake_log, "/prompt")
    assert req["body"]["text"] == "hello from the fake transcriber"

async def test_menu_keys_refused_for_opencode(opencode_client):
    await opencode_client.post("/api/workflows/wf/operator/start")
    r = await opencode_client.post("/api/workflows/wf/operator/key", json={"key": "1"})
    assert r.status_code == 409 and "this Operator has no menus" in r.text
```

Reuse the fake transcriber that `test_voice_api.py` already uses.

- [ ] **Step 2: Run them to confirm they fail.** Run `scripts/test.sh tests/api/test_voice_api.py -k opencode`. Expected: FAIL with `NotImplementedError`.

- [ ] **Step 3: Implement it.** Also call `replies.note_cause(slug, "owner")`, as the Claude path does. That call already sits in `voice.py` after `send_text`, so keep it there.

- [ ] **Step 4: Run them to confirm they pass.** Run the whole `scripts/test.sh`. Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/operator/agents/opencode.py backend/tests/api/test_voice_api.py
git commit -m "feat(operator): owner voice reaches an OpenCode Operator as a message"
```

### Task 10: UI: agent and model choice, badge, phone

**Files:**
- Modify: `frontend/src/types.ts` (`OperatorStatus` gains `agent: 'claude_code' | 'opencode'`, `model: string` and `has_menus: boolean`).
- Modify: `frontend/src/api/client.ts` (`setOperatorAgent(slug, agent, model)` and `operatorModels()`).
- Modify: `frontend/src/store/operator.ts` (`setAgent`).
- Modify: `frontend/src/components/nodes/OperatorBody.tsx`.
- Modify: `frontend/src/components/phone/PhoneView.tsx` (Choices only when `has_menus`).
- Modify: `frontend/src/components/TerminalPane.tsx` (the title names the agent).
- Modify, backend: `backend/app/api/operator.py`. New `GET /api/operator/models`. The status gains `has_menus` from the workflow's chosen agent.
- Test: `frontend/src/test/OperatorBody.test.tsx`, `frontend/src/test/PhoneView.test.tsx`, `frontend/src/test/operatorStore.test.ts`, `backend/tests/api/test_operator_api.py`.

**Interfaces:**
- Consumes: Task 1's route and status fields.
- Produces:
  - **`GET /api/operator/models`** (owner) returns `list[str]`, `provider/id` for each `models.yaml` model whose provider is not `fake` and has an `api_key_env` or a `base_url` on `localhost`/`127.0.0.1`.
  - **OperatorBody while stopped:**
    - a select labelled `Agent`, with options `Claude Code` and `OpenCode`;
    - for OpenCode, a text input labelled `Model` with a `<datalist>` of `operatorModels()`, saved on blur or Enter through `setAgent`;
    - when `os_user` is set and the agent is OpenCode, the line `This Operator can read its provider's API key. Set a spending cap on it.`
    - *Plan note on the spec:* the spec puts this notice on the Secrets page. The key lives in `.env`, not in the Secrets store, so the notice goes where the agent is chosen, plus the guide (Task 11).
  - **While running:** the agent select is disabled, and the badge reads `<state> · Claude Code` or `<state> · OpenCode`.
  - **Phone:** the choice buttons are hidden when `has_menus` is false.

- [ ] **Step 1: Write the failing tests**

```tsx
it('picks OpenCode and a model while stopped', async () => {
  mockStatus({ state: 'stopped', agent: 'claude_code', model: '', has_menus: true })
  render(<OperatorBody slug="wf" />)
  await user.selectOptions(screen.getByLabelText('Agent'), 'opencode')
  await user.type(screen.getByLabelText('Model'), 'openai/gpt-5.4-mini{Enter}')
  expect(api.setOperatorAgent).toHaveBeenLastCalledWith('wf', 'opencode', 'openai/gpt-5.4-mini')
})
it('locks the agent while running and names it in the badge', () => {
  mockStatus({ state: 'idle', agent: 'opencode', model: 'openai/gpt-5.4-mini', has_menus: false })
  render(<OperatorBody slug="wf" />)
  expect(screen.getByLabelText('Agent')).toBeDisabled()
  expect(screen.getByText(/idle · OpenCode/)).toBeInTheDocument()
})
it('warns about the key in 2b for OpenCode', () => {
  mockStatus({ state: 'stopped', agent: 'opencode', model: '', has_menus: false, os_user: 'harness-operator' })
  render(<OperatorBody slug="wf" />)
  expect(screen.getByText("This Operator can read its provider's API key. Set a spending cap on it.")).toBeInTheDocument()
})
```

The PhoneView test: with `has_menus: false` and a screen showing a `❯ 1.` menu, no choice buttons render.

The backend test:

```python
async def test_operator_models_lists_keyed_providers(client):
    models = (await client.get("/api/operator/models")).json()
    assert "anthropic/claude-haiku-5-5" in models and not any(m.startswith("fake/") for m in models)
```

- [ ] **Step 2: Run them to confirm they fail.** Run `scripts/test-web.sh src/test/OperatorBody.test.tsx src/test/PhoneView.test.tsx src/test/operatorStore.test.ts` and `scripts/test.sh tests/api/test_operator_api.py -k models`. Expected: FAIL, because there is no `Agent` control and no route yet.

- [ ] **Step 3: Implement it.** Use the existing button and select styles in `OperatorBody`. The model field keeps local state, and it saves only on blur or Enter.

- [ ] **Step 4: Run them to confirm they pass.** Run the whole `scripts/test-web.sh` and `scripts/test.sh`. Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add frontend/src backend/app/api/operator.py backend/tests/api/test_operator_api.py
git commit -m "feat(canvas): choose the Operator agent and model; badge and phone follow the agent"
```

### Task 11: Skill, guide, 2b setup and wording

**Files:**
- Modify: `.claude/skills/operator/SKILL.md`:
  - "the resident Claude Code session" becomes "the resident Operator";
  - the wake section describes both forms: a `<channel source="harness">` block for Claude Code, and a message starting `[harness wake]` for OpenCode;
  - nothing else changes.
- Modify: `backend/app/operator/wake.py` (`_message`). For a pushed wake, the rendered `content` starts with `[harness wake] `. Add a keyword `prefix: str = ""` passed by the push path, so the Claude Code channel text is unchanged.
- Modify: `docs/guide/operator.md`. A new section "Choosing the agent" covers:
  - OpenCode;
  - `operator_model`;
  - the key in `.env`;
  - that pushed wakes need no startup wait;
  - the 2b key exposure and spending-cap advice;
  - that a cheaper model may follow the skill less well.
- Modify: `scripts/setup-operator-user.sh`. A new optional step, `--opencode PATH_TO_OPENCODE`:
  - copies the binary to `<home>/.local/bin/opencode`;
  - adds it to the sudoers `NOPASSWD` list;
  - adds `Defaults!<home>/.local/bin/opencode env_keep += "OPENCODE_PASSWORD OPENCODE_CONFIG_CONTENT XDG_CONFIG_HOME XDG_DATA_HOME XDG_STATE_HOME XDG_CACHE_HOME <every api_key_env in config/models.yaml>"`, with the names read from `config/models.yaml` at setup time.
- Modify: `frontend/src/components/TerminalPane.tsx:82` and `phone/menu.ts:6`, comment wording only.
- Test: `backend/tests/operator/test_wake.py` (prefix), `backend/tests/operator/test_setup_script.py` (new: run the script in dry-run mode, if it has one; otherwise test the sudoers text it generates through a `--print-sudoers` flag added here).

- [ ] **Step 1: Write the failing tests**

```python
def test_pushed_wake_has_prefix():
    msg = _message(ticket_live_row(), "edit", 0, prefix="[harness wake] ")
    assert msg["content"].startswith("[harness wake] Ticket ")

def test_channel_wake_unchanged():
    assert not _message(ticket_live_row(), "edit", 0)["content"].startswith("[harness wake]")

def test_setup_sudoers_includes_opencode(tmp_path):
    out = run_setup(["--print-sudoers", "--opencode", "/usr/bin/true"])
    assert "/.local/bin/opencode" in out and "env_keep" in out and "OPENAI_API_KEY" in out
```

Also update Task 8's `_push_wakes` to pass `prefix="[harness wake] "` (through `WakeService.replay(slug, prefix=)` and the published frames). The test `test_wake_pushed_as_synthetic_and_marked_delivered` gains `assert req["body"]["text"].startswith("[harness wake] ")`.

- [ ] **Step 2: Run them to confirm they fail.** Run `scripts/test.sh tests/operator/test_wake.py tests/operator/test_setup_script.py tests/api/test_operator_opencode_api.py`. Expected: FAIL.

- [ ] **Step 3: Implement it.**

- [ ] **Step 4: Run them to confirm they pass.** Run the whole `scripts/test.sh` and `scripts/test-web.sh`. Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add .claude/skills/operator/SKILL.md backend/app/operator/wake.py backend/app/operator/service.py docs/guide/operator.md scripts/setup-operator-user.sh frontend/src/components/TerminalPane.tsx frontend/src/components/phone/menu.ts backend/tests
git commit -m "docs(operator): skill and guide cover both agents; 2b setup can add OpenCode"
```

- [ ] **Step 6: File the eyeball tasks** (after the commit; local sessions only). File one task per claim, each on `/?workflow=example-loop`:
  1. **"OpenCode Operator starts in the pane":**
     - Steps: set Agent `OpenCode` and Model `openai/gpt-5.4-mini`, then Start.
     - Expected: **the pane shows OpenCode with `harness — Connected`, and the badge reads `idle · OpenCode`.**
  2. **"A wake reaches the OpenCode Operator":**
     - Steps: trigger a wake, for example by running the workflow so a `run_end` wakes it.
     - Expected: **a `◈ harness wake: …` line appears in the pane and the Operator answers it.**
  3. **"OpenCode reply shows in the replies list":**
     - Expected: **after the answer, the replies list shows the Operator's text.**
  4. **"Switching back to Claude Code resumes the old conversation":**
     - Steps: Stop, set Agent `Claude Code`, then Start.
     - Expected: **the Claude terminal shows the earlier Claude conversation.**
  5. **"Agent picker is locked while running":**
     - Expected: **the Agent select is disabled while the Operator runs.**

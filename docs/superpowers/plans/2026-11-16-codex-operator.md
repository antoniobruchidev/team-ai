# Codex Operator Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A workflow can choose Codex as its Operator agent. Codex runs as `harness-operator` on the
owner's ChatGPT login, in the terminal pane, woken by pushed wakes, with replies, resume and modes
like the other agents.

**Architecture:**
- **Processes.** A `codex app-server`, run as `harness-operator` through sudo, listens on loopback
  behind a per-Start capability token. The backend holds one JSON-RPC WebSocket client to it for the
  life of the Start. A `codex --remote … resume <thread>` pane attaches to the same server.
- **Wakes.** They become `turn/start` (idle) or `turn/steer` (busy) through the existing
  `_push_wakes` loop.
- **Status and replies.** They come from the server's notifications for the adapter's own thread.
- **Shared code.** The process plumbing (sudo walk, leftover kill) moves out of the OpenCode adapter
  into a shared module that both use.

**Tech Stack:** Python 3.13, FastAPI, the `websockets` package (already installed through
`uvicorn[standard]`), pytest (`scripts/test.sh`), React + Vitest (`scripts/test-web.sh`), bash
(setup script).

**Spec:** `docs/superpowers/specs/2026-11-16-codex-operator-design.md`, section "Part 2: the Codex
adapter", plus "What the spike proved" and "Left to the builder".

**Branch:** `feat/codex-operator`, from `main` after Part 1 (`feat/remove-setup-2a`) is merged.
Worktree `/media/dev/team-ai-codex`.

**Runs locally only.** Task 2 needs the owner, `sudo` and a real Codex sign-in. It cannot run in a
cloud session.

## Global Constraints

- Tests run only through `scripts/test.sh` / `scripts/test-web.sh`. Never run bare `pytest` or
  `vitest`.
- Work in the worktree, never in `/media/dev/team-ai`. Commit after every task with the message the
  task gives, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- The repo is public. Commits carry no hostnames, IPs, local paths or secrets.
- No real `codex` and no paid call in the automated tests.
- **Secrets never in argv:**
  - The Operator token and the capability token never appear in argv (`/proc/*/cmdline`), a log,
    or a file anyone other than `harness-operator` and the owner can read.
  - The ChatGPT login is never read, copied or moved by the backend.
- **The agent:**
  - Its name is `codex` and its label is `Codex`.
  - Pinned version: Codex CLI `0.169`. Start refuses when the server's version has another minor
    version, with:
    `Codex <found> is not supported: install @openai/codex@0.169 (sudo scripts/setup-operator-user.sh --codex PATH).`
  - With no login, Start refuses (409) with:
    `Codex isn't signed in: run sudo -iu harness-operator /var/lib/harness-operator/.local/bin/codex login --device-auth`
  - Codex can't run in monitor mode when its sandbox doesn't work. Start refuses (409) with:
    `Codex's sandbox does not work on this machine: use edit mode or another agent.`
  - Codex not found: Start refuses (409) with:
    `codex not found: run sudo scripts/setup-operator-user.sh --codex $(command -v codex)`
- **Wakes:** the prefix is `[harness wake] `. A wake whose turn is refused for the usage limit counts
  as delivered and is logged once.
- **Approvals:** the approval policy is `never`, and any server request (approval, elicitation) is
  answered with an error at once.
- **Other threads:** events for any other thread id are ignored.
- **Unchanged:** Claude Code and OpenCode behaviour does not change, except for the code moved in
  Task 3.

## Review Focus

1. **A wake arriving in the instant a turn ends.** `turn/steer` is refused because the expected turn
   id is gone. The wake must go as a `turn/start`, not be dropped or sent twice. Pinned in Task 7
   (`test_steer_refused_as_turn_ends_retries_as_turn_start`).
2. **A backend restart while Codex runs.** The new backend must kill the leftover server (boot
   cleanup) and the next Start must resume the same thread. Pinned in Task 6
   (`test_boot_kills_a_leftover_codex_server`, `test_start_resumes_the_last_thread`).
3. **The server dying mid-Start** (bad config, version mismatch). Start must fail with the server
   log's last line in the message and leave no process or record behind. Pinned in Task 6
   (`test_server_that_exits_fails_start_cleanly`).
4. **Two workflows running Codex at once.** Each adapter must see only its own thread's events and
   replies. Pinned in Task 7 (`test_two_workflows_never_see_each_others_replies`).
5. **A turn that ends with only tool calls** (no `agentMessage`). Nothing is posted to replies, and
   the next real reply is not lost. Pinned in Task 7 (`test_tool_only_turn_posts_nothing`).

---

### Task 1: `setup-operator-user.sh --codex PATH`

**Files:**
- Modify: `scripts/setup-operator-user.sh`
- Test: `backend/tests/operator/test_setup_script.py`

**Interfaces:**
- Produces:
  - `$OP_HOME/.local/bin/codex`, executable by `harness-operator`;
  - the sudo rule listing it beside `claude` and `opencode`;
  - `--print-sudoers --codex PATH`.

- [ ] **Step 1: Write the failing tests** in `test_setup_script.py`, beside the `--opencode` ones,
  using the same `SETUP_OPERATOR_TEST_ROOT` mechanism:
  - `test_print_sudoers_with_codex_lists_it`: the output's first rule line contains
    `$OP_HOME/.local/bin/codex`, and no `env_keep` line mentions codex.
  - `test_rerun_without_codex_keeps_the_rule_while_the_copy_exists`.
  - `test_codex_missing_value_prints_usage`: exit code 2 and the usage line.
- [ ] **Step 2: Run them.** Expected: FAIL (unknown option `--codex`).
- [ ] **Step 3: Implement**, mirroring `--opencode`: `CODEX_SRC`, `with_codex()`, the rule, the copy.
  What gets copied:
  - The npm package's `bin/codex` is a Node wrapper. Copy the native binary it runs: resolve
    `PATH` with `readlink -f`. When that is the wrapper, take the platform binary from the package's
    `vendor/` dir.
  - The copy must run with no Node on `harness-operator`'s PATH.
  - Also update the header comment, the usage line, and the closing message's sign-in hint (the
    `codex login --device-auth` command from Global Constraints).
- [ ] **Step 4: Run the setup-script tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(setup): --codex installs Codex for the Operator user and adds it to the sudo rule`

### Task 2: Live spike as `harness-operator` (owner present)

This task writes no product code. It settles the open points the spec leaves to the builder,
records them, and commits the record. Every later task reads the record.

**Files:**
- Create: `docs/superpowers/spikes/2026-11-16-codex-2b.md`, with findings only and no local paths or
  hostnames.

- [ ] **Step 1: Owner runs**
  - the setup script, `sudo scripts/setup-operator-user.sh --codex $(command -v codex)`;
  - then `sudo -iu harness-operator /var/lib/harness-operator/.local/bin/codex login --device-auth`.

  Codex must be 0.169.x. Stop and ask the owner if it is not.
- [ ] **Step 2: Transport.** Start the server through sudo as `harness-operator`, as the adapter
  will:
  - listening on `ws://127.0.0.1:<port>` with `--ws-auth capability-token --ws-token-file <file>`;
  - the token file is mode 0640, in a dir under `/var/lib/harness/operator`.

  From the owner's backend venv, connect and `initialize`. Record:
  - how the client presents the token (header name and format);
  - what happens without it;
  - the `initialize` result's version field.

  If capability-token auth does not work, try a unix socket reachable by the owner. Record which
  works. If neither does, stop: that is a plan-breaking finding.
- [ ] **Step 3: Pane.** Run `codex --remote ws://127.0.0.1:<port> --remote-auth-token-env <VAR>
  resume <thread>` through sudo in a real terminal (the owner's). Send a `turn/start` from the
  backend side. Record that the turn appears in the pane, and which environment variables sudo must
  keep for the pane.
- [ ] **Step 4: Config overrides.** Find the `-c` keys and record them verbatim:
  - an MCP server named `harness` that runs `<python> -P -m app.operator.mcp_server`, gets
    `HARNESS_API`, `HARNESS_OPERATOR_TOKEN`, `HARNESS_SLUG`, `HARNESS_AGENT=codex` and `PYTHONPATH`
    **from the app-server's own environment** (no value in argv), and shows up in `mcpServerStatus/list`;
  - `approval_policy="never"`;
  - the sandbox mode and a permission profile with these denies:
    - writes to `<repo>/workflows/**`, `<repo>/data/**`, `<repo>/config/**` and `<repo>/.env`;
    - reads and writes to the tokens and tickets dirs.
  - Test one denied write and one allowed write in edit mode.
- [ ] **Step 5: Sandbox under sudo-rs.** In a `read-only` thread (monitor mode), ask Codex to write a
  file and to run `curl`. Record:
  - whether the sandbox ran (denied cleanly) or failed to start;
  - the exact error if it failed;
  - whether a profile can deny shell commands outright.
- [ ] **Step 6: Shared login.** Start two servers at once on two ports. Run a turn on each, then
  force a token refresh: delete the access token's expiry by waiting, or call `account/read` with
  `refreshToken: true` if the protocol has it. Record whether both stay signed in.
- [ ] **Step 7: Skill and instructions.** Record whether `skills/extraRoots/set` (or a `-c` key)
  makes Codex load `<repo>/.claude/skills/operator/SKILL.md`, and that `developerInstructions` on
  `thread/start` reaches the model. To check, ask it to quote its first instruction.
- [ ] **Step 8: Limits and errors.** From the schema (`codex app-server generate-json-schema`),
  record:
  - the error shape `turn/start` / `turn/completed` use for a usage-limit refusal;
  - `turn/steer`'s error when `expectedTurnId` is stale.
- [ ] **Step 9: Write the record and commit** `docs(spike): Codex app-server as harness-operator: transport, overrides, sandbox, shared login`

Any finding that contradicts the spec is a ruling for the controller to ledger, with the spec's
fallback where it names one:
- edit mode with a broken sandbox gets `danger-full-access`;
- monitor mode with a broken sandbox refuses to start;
- a shared login that fails gets a per-server `CODEX_HOME` with `auth.json` linked in.

### Task 3: Shared server-process helpers move out of the OpenCode adapter

**Files:**
- Create: `backend/app/operator/agents/server_proc.py`
- Modify:
  - `backend/app/operator/agents/opencode.py`
  - `backend/app/operator/service.py` (its import of `kill_leftover_server`)
  - the tests that monkeypatch `opencode._user_uid`, `_pid_uid`, `_pid_uids` and `_comm`, plus
    `tests/operator/op_user.py`, so they patch `server_proc`
- Test: the existing OpenCode tests, unchanged in substance.

**Interfaces:**
- Produces, in `server_proc.py`, with the same behaviour as today:
  - `free_port() -> int`
  - `children(pid) -> list[int]`
  - `user_pids(pid, os_user) -> list[int]`
  - `start_time(pid) -> int | None`
  - `is_our_server(pid, start, os_user) -> bool`
  - `async kill_leftover_server(settings, pid, start, what: str) -> bool`: `what` is `"OpenCode"` or
    `"Codex"`, used only in log lines.
  - `async stop_server(settings, server: asyncio.subprocess.Process, os_user, on_gone) -> None`: the
    SIGTERM, grace, SIGKILL, wait sequence of `OpenCodeAgent._stop_server`.
  - `set_dir_mode(path, mode)`
  - `open_log(path, perm) -> int`
  - the constants `STOP_GRACE_S` and `KILL_WAIT_S`
- The leftover cleanup is per row. Each server is verified as a sudo of ours, whatever the agent,
  so the function is agent-neutral apart from its log wording.

- [ ] **Step 1: Move the code and update the imports.** No behaviour change.
- [ ] **Step 2: Run the backend suite.** Expected: all pass, with the same count as before the task.
- [ ] **Step 3: Commit** `refactor(operator): the background-server process helpers move to server_proc for a second adapter`

### Task 4: A fake Codex app-server for tests

**Files:**
- Create:
  - `backend/tests/operator/fake_codex.py`
  - `backend/tests/operator/test_fake_codex.py`

**Interfaces:**
- Produces: a script runnable as `codex` through `as_operator_user`'s wrapper mechanism (extend that
  helper with a `codex: Path | None = None` argument and `operator_codex` in the returned settings).
  - `app-server --listen ws://127.0.0.1:PORT --ws-auth capability-token --ws-token-file F [-c …]…`
    serves JSON-RPC over WebSocket. It checks the token as Task 2 recorded, and handles:
    - `initialize` (version `FAKE_CODEX_VERSION`, default `0.169.0`);
    - `account/read` (`FAKE_CODEX_SIGNED_OUT=1` reports `account: null`);
    - `thread/start`, `thread/resume` (known ids are kept in a JSON file under `CODEX_HOME` or
      `HOME`, as the real one persists);
    - `turn/start`, `turn/steer`, `turn/interrupt`.
  - A turn emits, for its thread:
    - `thread/status/changed` active;
    - `turn/started`;
    - after `FAKE_CODEX_TURN_S` (default 0.3), `item/completed` with an `agentMessage` whose text is
      `echo: <input text>`;
    - `turn/completed`;
    - `thread/status/changed` idle.
  - The other knobs:
    - `FAKE_CODEX_TOOL_ONLY=1`: the turn has no `agentMessage`.
    - `FAKE_CODEX_LIMIT=1`: `turn/start` fails with the usage-limit error shape Task 2 recorded.
    - `FAKE_CODEX_SIDE_THREAD=1`: each turn also emits status events for a second, random thread id.
    - `FAKE_CODEX_EXIT_AT_START=1`: the server prints `fatal: bad config` to stderr and exits 1.
  - A steer whose `expectedTurnId` is not the active turn fails with the stale-turn error Task 2
    recorded.
  - Every request is logged as a JSON line to `FAKE_CODEX_LOG`: `{"method", "params"}`, plus the
    argv once at start.
  - The pane form, `--remote ADDR resume ID`, prints `pane: <ADDR> <ID>` and sleeps until signalled.

- [ ] **Step 1: Write `test_fake_codex.py`**:
  - the fake refuses a connection without the token;
  - a turn produces the event sequence above, in order;
  - a stale steer fails.
- [ ] **Step 2: Run it.** Expected: FAIL (no fake).
- [ ] **Step 3: Write the fake.** It is the venv's Python, so it may import `websockets`.
- [ ] **Step 4: Run it.** Expected: PASS.
- [ ] **Step 5: Commit** `test(operator): a fake Codex app-server`

### Task 5: The Codex JSON-RPC client and the per-mode config

**Files:**
- Create:
  - `backend/app/operator/agents/codex_client.py`
  - `backend/app/operator/agents/codex_config.py`
- Test:
  - `backend/tests/operator/test_codex_client.py`
  - `backend/tests/operator/test_codex_config.py`

**Interfaces:**
- Produces:
  - `class CodexError(Exception)`, with attributes `code: int | None`, `kind: str | None` (`"limit"`,
    `"stale_turn"` or None, mapped from the shapes Task 2 recorded), and `message: str`.
  - `class CodexClient`:
    - `async connect(url: str, token: str, timeout: float) -> CodexClient` (classmethod): connects
      and runs `initialize` / `initialized`. `version` is the server's version string.
    - `async call(method: str, params: dict) -> dict`: the `result`. Raises `CodexError` on an error
      reply and on a closed connection.
    - `events() -> asyncio.Queue[dict]`: every notification, as `{"method", "params"}`.
    - Server requests are answered with an error by the client itself, and logged.
    - `closed: asyncio.Event`.
    - `async aclose()`.
  - `codex_config.overrides(mode: str, repo: Path, python: Path, backend: Path, tokens_dir: Path, tickets_dir: Path, sandbox_ok: bool) -> list[str]`:
    the `-c key=value` arguments, as Task 2 recorded them. They never contain a secret value; the
    test asserts that.
    - Edit mode: `workspace-write` with the denies, or `danger-full-access` when `sandbox_ok` is
      False.
    - Monitor mode: `read-only`, and `sandbox_ok=False` raises `RuntimeError(<monitor refusal>)`.
  - `codex_config.supported(version: str) -> bool`: the minor version is `0.169`.

- [ ] **Step 1: Write the failing tests:**
  - **The client, against `fake_codex`:**
    - connect, then `version == "0.169.0"`;
    - `call("thread/start", …)` returns an id;
    - events arrive in order;
    - a server request is answered with an error, and the fake logs the error reply;
    - a closed server raises `CodexError` from a pending `call` and sets `closed`.
  - **The config:**
    - each mode's overrides;
    - `"HARNESS_OPERATOR_TOKEN=" not in " ".join(overrides(...))`, and no token-like value;
    - monitor with `sandbox_ok=False` raises with the Global Constraints text;
    - `supported("0.169.4")` is True;
    - `supported("0.170.0")` is False;
    - `supported("garbage")` is False.
- [ ] **Step 2: Run them.** Expected: FAIL (modules missing).
- [ ] **Step 3: Implement.** The client uses `websockets.asyncio.client.connect`, with a reader task
  that resolves pending calls by id.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit** `feat(operator): Codex app-server client and per-mode overrides`

### Task 6: `CodexAgent`: launch, resume, stop, boot cleanup

**Files:**
- Create: `backend/app/operator/agents/codex.py`
- Modify:
  - `backend/app/operator/agents/__init__.py` (`get_agent("codex")`)
  - `backend/app/config.py`:
    - `operator_codex: Path | None = None`, where None means `<home>/.local/bin/codex`;
    - `codex_start_timeout_s: float = 30.0`;
    - `codex_sandbox_ok: bool = True`, which the owner sets to false when Task 2 found the sandbox
      broken.
  - `backend/app/api/operator.py` (`AgentRequest.agent` gains `"codex"`)
  - `backend/app/operator/service.py`: `clear_leftovers` passes `what` from the row's agent
- Test:
  - `backend/tests/operator/test_agents.py`
  - `backend/tests/api/test_operator_codex_api.py` (new)

**Interfaces:**
- Consumes: Task 3's helpers, Task 5's client and config, Task 4's fake through `as_operator_user`.
- Produces: `CodexAgent`, with:
  - `name = "codex"`, `pushes_wakes = True`, `writes_to_pane = False`, `has_menus = False`;
  - `valid_session_id`: a UUID string, any version;
  - `resumable(sid, recorded) -> recorded`.
- `launch(ctx)`:
  1. Get the free port, the token, and the token file. The token file is written with
     `files.write_private_text` into `ctx.work / "codex"`, which is `set_dir_mode` 0o2770.
  2. Spawn `sudo --preserve-env=<names> -u harness-operator -- <codex> app-server --listen … <overrides>`.
     It runs with `cwd=REPO`, the harness variables in the environment (never argv), stdout and
     stderr to `codex/server.log`, and `start_new_session=True`. Record it through `ctx.on_server`
     at once.
  3. Connect, retrying until `codex_start_timeout_s` or until the server exits. An exit raises
     `RuntimeError("Codex server exited: <last line of server.log>")`.
  4. Unsupported version: raise with the Global Constraints text.
  5. `account/read`: no account raises with the sign-in text.
  6. Resume: `thread/resume` for `ctx.resume` when it is set and valid. On any error, or with no
     resume id, `thread/start` with `cwd=REPO` and `developerInstructions=files.system_prompt(…)`.
     Also add the skill as Task 2 recorded.
  7. Spawn the pane through `self.launcher`: `codex --remote … resume <thread>`, with the token in
     the environment variable Task 2 recorded.
  8. Start the event task (Task 7 fills it).
  9. Return `Launched(proc=pane, session_id=thread_id, files=[], state=_CxState(...))`.
  - Any failure after the spawn stops the server with `stop_server` and closes the client before
    re-raising, as the OpenCode adapter does.
  - `OSError` on either spawn raises `RuntimeError` with the not-found text.
- `kill_pids`: the `harness-operator` pids below the server's and the pane's sudo (`user_pids`).
- `close`: idempotent. Cancels the event task, `stop_server`, closes the client.
- `api/operator.py` already maps `RuntimeError` to 409. Check that it does.

- [ ] **Step 1: Write the failing tests** in `test_operator_codex_api.py`, with a `client_codex`
  fixture built from `as_operator_user(…, codex=FAKE_CODEX)`:
  - `test_codex_start_runs_server_and_pane_through_sudo`:
    - the status is `idle · codex` once the first idle event arrives;
    - the fake's argv has `app-server` and no token value;
    - the pane's scrollback shows `pane: ws://127.0.0.1:` and the thread id.
  - `test_codex_start_refuses_when_signed_out`: 409 with the sign-in text, and no process is left
    (`ps` for the fake's argv).
  - `test_codex_start_refuses_another_minor_version`: `FAKE_CODEX_VERSION=0.170.0`, so 409 with the
    version text.
  - `test_codex_monitor_refuses_without_sandbox`: `codex_sandbox_ok=False` and mode monitor, so 409
    with the sandbox text. Edit mode starts.
  - `test_server_that_exits_fails_start_cleanly`: `FAKE_CODEX_EXIT_AT_START=1`, so 409 containing
    `fatal: bad config`, no session row with `server_pid`, and no process left.
  - `test_start_resumes_the_last_thread`: Start, Stop, Start again. The fake log shows
    `thread/resume` with the first thread id.
  - `test_stop_kills_server_and_pane`: after Stop, no fake process is left. Run this with
    `FAKE_SUDO_FORK=1 FAKE_SUDO_MONITOR=1`, as the OpenCode stop test does.
  - `test_boot_kills_a_leftover_codex_server`: start, simulate a crash the way the OpenCode test of
    the same name does, boot a new app, and the server is gone and its record cleared.
  - `test_get_agent_codex` in `test_agents.py`.
- [ ] **Step 2: Run them.** Expected: FAIL (no agent named `codex`).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the backend suite.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(operator): Codex adapter: app-server and pane as harness-operator, resume, stop, boot cleanup`

### Task 7: Codex wakes, status, replies and voice

**Files:**
- Modify: `backend/app/operator/agents/codex.py`
- Test:
  - `backend/tests/api/test_operator_codex_api.py`
  - `backend/tests/api/test_voice_api.py`

**Interfaces:**
- Consumes: `_push_wakes` in `service.py`, which calls `deliver(launched, wake, busy)` and retries on
  False, and `replies.add` / `note_cause` / `pending_causes`, as the OpenCode adapter uses them.
- Produces, in `CodexAgent`:
  - **The event task**, which reads `client.events()`:
    - It ignores any event whose `threadId` is not the adapter's thread.
    - `thread/status/changed` sets `status` to `"busy"` or `"idle"`.
    - `turn/started` records `active_turn`; `turn/completed` clears it.
    - The last `agentMessage` text of the turn is posted with `replies.add(slug, text)`. When no
      wake caused it (`pending_causes` empty), it is noted as `owner` first.
    - A turn with no `agentMessage` posts nothing.
    - `client.closed` sets status `"disconnected"`.
  - **`deliver(launched, wake, busy) -> bool`:**
    - Idle: `turn/start` with input text `wake["content"]`.
    - Busy with an `active_turn`: `turn/steer` with `expectedTurnId=active_turn`. A `CodexError` of
      kind `stale_turn` is retried once as `turn/start`.
    - Kind `limit`: True, logged at info once per Start.
    - Any other `CodexError`: False.
    - `wake["content"]` already carries the prefix, so add none.
  - **`state(launched)`**: the status above.
  - **`send_text(launched, proc, text)`**: like `deliver` with the owner's text. It raises
    `CodexError` on failure, and `voice.py` maps it to 502, as for OpenCode.

- [ ] **Step 1: Write the failing tests:**
  - `test_wake_while_idle_starts_a_turn_and_reply_reaches_replies`: the fake log has `turn/start`
    whose text starts with `[harness wake] `, and the replies list gets `echo: [harness wake] …`.
  - `test_wake_while_busy_steers_the_active_turn`: `FAKE_CODEX_TURN_S=2`; a voice send starts a turn,
    then a wake; the fake log has `turn/steer` with that turn's id.
  - `test_steer_refused_as_turn_ends_retries_as_turn_start`: the fake's `FAKE_CODEX_STALE_ONCE=1`
    makes the next steer stale (add the knob to the fake). The log has the steer, then a
    `turn/start` with the same text, and the wake is delivered exactly once.
  - `test_limit_refusal_counts_the_wake_delivered`: `FAKE_CODEX_LIMIT=1`; the wake is closed and not
    retried (one `turn/start` in the log after 3 × `opencode_wake_retry_s`).
  - `test_two_workflows_never_see_each_others_replies`: two slugs running; a wake to one; only that
    slug's replies get the text.
  - `test_side_thread_events_are_ignored`: `FAKE_CODEX_SIDE_THREAD=1`; the status never flips
    because of the side thread.
  - `test_tool_only_turn_posts_nothing`: `FAKE_CODEX_TOOL_ONLY=1` for the first turn, then off; one
    reply is posted, for the second turn.
  - `test_codex_voice_send_reaches_the_thread` in `test_voice_api.py`.
  - `test_codex_send_key_is_409`: "this Operator has no menus".
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the backend suite.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(operator): Codex wakes as turns and steers, status and replies from its events, voice`

### Task 8: Codex in the Operator node

**Files:**
- Modify:
  - `frontend/src/types.ts` (`OperatorAgent` gains `'codex'`)
  - `frontend/src/store/operator.ts` (`AGENT_LABEL.codex = 'Codex'`)
  - `frontend/src/components/nodes/OperatorBody.tsx`
- Test: `frontend/src/test/OperatorBody.test.tsx` (or the existing Operator node test file)

**Interfaces:**
- Produces:
  - The Agent select gets a third option, `Codex`.
  - With Codex chosen, the Model field shows, with placeholder `Codex default` and no datalist
    suggestions.
  - The OpenCode key note never shows for Codex.
  - The badge reads `<state> · Codex`.

- [ ] **Step 1: Write the failing tests:**
  - the select has three options;
  - choosing Codex calls `setAgent(slug, 'codex', '')`;
  - the Model input shows with placeholder `Codex default`;
  - no `/api/operator/models` request is made for Codex;
  - the key note is absent;
  - the running badge text is `idle · Codex`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `scripts/test-web.sh`.** Expected: all pass.
- [ ] **Step 5: Commit** `feat(ui): Codex in the Operator node's agent picker`

### Task 9: Guide, skill and follow-ups

**Files:**
- Modify:
  - `docs/guide/operator.md`
  - `.claude/skills/operator/SKILL.md` (only if Codex sees wakes differently from OpenCode; it should
    not)
  - `docs/superpowers/followups.md`

- [ ] **Step 1: Guide.** In "Choosing the agent", add Codex:
  - what it uses: the ChatGPT login of `harness-operator`, made once with the sign-in command, and
    shared by every workflow;
  - that a used-up allowance shows in the pane, and its wakes are not retried;
  - the pinned version `0.169`;
  - the setup-script flag.
- [ ] **Step 2: Follow-ups.** Add:
  - showing the subscription allowance for Claude Code and Codex;
  - the Codex model list (`model/list`) as suggestions.
- [ ] **Step 3: Check** with `grep -n "Codex" docs/guide/operator.md`. Expected: the new section is
  there.
- [ ] **Step 4: Commit** `docs(operator): the Codex agent`

### After the last task

File eyeball checks after the commit, with `checkout=/media/dev/team-ai-codex`, feature
`codex-operator`, path `/?workflow=example-loop`, one claim each. They apply after merge,
`npm run build` and a backend restart in the main checkout:
1. Choosing Codex and starting shows Codex in the pane, and the badge reads `idle · Codex`.
2. Running the workflow to its end makes a `[harness wake] …` turn appear in the pane, and Codex
   answers it.
3. A wake sent while Codex is busy appears inside the running turn (steer), not after it.
4. Codex's answer shows in the replies list.
5. In monitor mode, asking Codex to edit `workflows/example-loop.json` fails without any approval
   question.
6. After `kill -9` of the backend and a restart, `ps -u harness-operator -o cmd | grep "codex app-server"`
   prints nothing.

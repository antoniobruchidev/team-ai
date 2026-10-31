# Code Sandbox and Storage Node Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every piece of workflow code (Python nodes, library nodes, package installs) runs in a
bubblewrap sandbox under systemd limits, with no network unless asked and no view of the
owner's files. Expressions stop running Python. A Storage node is the only way files reach code.

**Architecture:** A new `app/sandbox/` package owns building and running the sandbox command:
a transient systemd user service in one shared slice, wrapping `bwrap`, and `pasta` for
internet-only network. `run_python` and `LibraryEnvs` spawn through it. The Storage node is a
built-in type with a strict `storage` port type. The runner resolves the Storage nodes wired
into a code node from the graph and mounts them, never from input values. The approval of a
code node's wiring rides on the existing hash-based code gate as extra code texts.

**Tech Stack:** Python 3.13, FastAPI, asyncio subprocesses, bubblewrap 0.11, systemd 259 user
manager, passt/pasta, `ast` for expressions; React + zustand + vitest on the frontend.

**Spec:** `docs/superpowers/specs/2026-10-31-code-sandbox-design.md`

## Global Constraints

- Tests only through `scripts/test.sh` (backend) and `scripts/test-web.sh` (frontend). Never bare `pytest` or `vitest`.
- Ports: backend 7440, Vite 7441.
- Commit after every task, with the message the task gives, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- No unsandboxed fallback anywhere in `app/`. The passthrough runner exists only under `backend/tests/`, and no setting selects it.
- Per-node default limits: memory 1024 MB, no swap; CPU 1.0; tasks 64; scratch 512 MB; time = the node's timeout (300 s default).
- Per-node upper bounds: memory 8192 MB, CPU 4.0, tasks 256, scratch 4096 MB.
- Shared slice `teamai-sandbox.slice`: `HARNESS_SANDBOX_MEMORY_MAX` default `12G`, `HARNESS_SANDBOX_TASKS_MAX` default `512`, no swap.
- Error copy, exact: `out of memory (limit 1 GB)`; `out of memory (all sandboxes together, limit 12 GB)`; `too many processes (limit 64)`; `timed out after 300 s`; `scratch space full (limit 512 MB)`; `storage full (limit 10 GB)`; `sandbox unavailable: <reason>`; `sandbox unavailable: no network helper (install passt)`. The numbers come from the limits in force: MB under 1024 print as `512 MB`, whole GB print as `1 GB`.
- Storage: managed folders at `data/storage/<slug>/<node id>/`; default cap 10 GB; refuse a run when the disk holding a read-write folder has under 2 GB free; uploads up to 2 GB per file.
- Expressions: no `**`; strings and lists capped at 100,000 items or characters; integers over 10**100 are an error; source capped at 2,000 characters.
- Backward compatibility of approval hashes: a Python node with `network: false`, default limits and no Storage inputs keeps its exact current code text `effect:<effect>\n<code>`.
- The UI is verified only through eyeball tasks filed after the commit (local session only).

## Review Focus

1. **A forged Storage value.** Code node B outputs `{"storage": "<id>"}`, or any dict shaped like a Storage value, into code node C's storage port through a Python node. C must mount nothing it was not wired to directly from a Storage node. (Task 7 tests this.)
2. **A symlink to a refused path.** An existing-folder path that is a symlink to `~/.config/harness`, or a folder inside it, must be refused at save and again at run start, after `realpath`. (Task 5 tests this.)
3. **A cancelled or timed-out run.** Stopping a run while code holds `sleep` children must leave no unit or process behind. `systemctl --user list-units 'teamai-sbx-*'` is empty afterwards. (Task 1's real-sandbox test.)
4. **An approved Python node with old hashes.** After the upgrade, an existing approved node with default settings still runs without asking again. (Task 2 tests this.)
5. **Network on, localhost reached.** A node with network on must not reach `127.0.0.1:7440` or the gateway address that pasta maps to the host. (Task 1's real-sandbox network test.)

---

## File structure

- `backend/app/sandbox/__init__.py`: `get_sandbox()`, `set_sandbox()`, re-exports.
- `backend/app/sandbox/core.py`: `Limits`, `Mount`, `SandboxUnavailable`, `Spawned`, the `Sandbox` protocol, `UnavailableSandbox`.
- `backend/app/sandbox/command.py`: the pure `build_command(...)`, unit-tested without running anything.
- `backend/app/sandbox/systemd.py`: `SystemdSandbox`: start check, slice, spawn, kill, outcome, sweep.
- `backend/app/sandbox/paths.py`: `refused_reason(path, settings)` and `managed_dir(settings, slug, node_id)`.
- `backend/app/nodes/expressions.py`: rewritten as an `ast` evaluator.
- `backend/app/nodes/builtin/storage.py`: the Storage node type.
- `backend/app/engine/wiring.py`: `storage_wiring(wf, node_id, registry)` and `texts_for_node(wf, node, registry)`.
- `backend/app/api/storage.py`: listing, upload, download, delete and leftovers.
- `backend/tests/sandbox_fake.py`: `PassthroughSandbox`, `RecordingSandbox` (tests only).
- `frontend/src/components/storage/`: `StorageView.tsx` (listing, previews, upload, delete), `StorageBody.tsx` (on the node), `LeftoverStorage.tsx` (the dialog).

---

### Task 1: The sandbox core

**Files:**
- Create: `backend/app/sandbox/__init__.py`, `core.py`, `command.py`, `systemd.py`
- Create: `backend/tests/sandbox_fake.py`, `backend/tests/sandbox/test_command.py`, `backend/tests/sandbox/test_real_sandbox.py`, `backend/tests/sandbox/test_limits.py`
- Modify: `backend/app/config.py` (two settings), `backend/tests/conftest.py` (autouse fake), `backend/pyproject.toml` (register the `real_sandbox` marker)

**Interfaces:**
- Produces:
  - `Limits(memory_mb: int = 1024, cpus: float = 1.0, tasks: int = 64, scratch_mb: int = 512)`, a frozen dataclass.
    - `Limits.parse(d: dict | None) -> Limits` takes the keys `memory_mb`, `cpus`, `tasks` and `scratch_mb`. It raises `ValueError` naming the key for an unknown key, a value at or below 0, or a value over the upper bounds (8192 / 4.0 / 256 / 4096).
    - `Limits.is_default() -> bool`.
    - `Limits.text() -> str` gives `"memory_mb=1024,cpus=1.0,tasks=64,scratch_mb=512"`.
  - `Mount(host: Path, inside: str, writable: bool = False)`, a frozen dataclass.
  - `class SandboxUnavailable(Exception)`: its message is the reason.
  - `Spawned`:
    - attribute `proc: asyncio.subprocess.Process`, with stdin, stdout and stderr pipes;
    - `async kill() -> None` stops the unit, and everything in it, and is idempotent;
    - `async outcome() -> str | None`, called after `proc` exits, returns the exact limit message from Global Constraints or None.
  - Protocol `Sandbox`:
    - attributes `available: bool`, `reason: str | None`, `network: bool` (pasta works) and `memory_max_mb: int`;
    - `async spawn(argv: list[str], *, python: str, limits: Limits, network: bool, mounts: list[Mount], timeout_s: float, env: dict[str, str] | None = None) -> Spawned`, which raises `SandboxUnavailable`;
    - `async sweep() -> int`.
  - `UnavailableSandbox(reason: str)`: `spawn` always raises.
  - `get_sandbox() -> Sandbox`, which defaults to `UnavailableSandbox("not started")`, and `set_sandbox(s: Sandbox) -> None`.
  - `async def start_sandbox(settings: Settings) -> Sandbox`, in `app/sandbox/__init__.py`. It returns a started `SystemdSandbox`, or an `UnavailableSandbox` carrying the check's reason.
  - `build_command(argv, *, unit: str, slice_: str, python_paths: list[Path], limits: Limits, network: bool, mounts: list[Mount], env: dict[str, str]) -> list[str]`.
  - Settings: `sandbox_memory_max: str = "12G"`, validated against `^\d+[MG]$`, and `sandbox_tasks_max: int = 512`.

- [ ] **Step 1: Write the failing unit tests**, in `tests/sandbox/test_command.py` and `test_limits.py`:
  - `test_parse_defaults`: `Limits.parse(None) == Limits()`, and `Limits().is_default()`.
  - `test_parse_rejects_over_bound`: `Limits.parse({"memory_mb": 8193})` raises a ValueError containing `memory_mb`. The same goes for `cpus: 4.5`, `tasks: 0` and `{"disk": 1}`.
  - `test_limit_text`: `Limits().text() == "memory_mb=1024,cpus=1.0,tasks=64,scratch_mb=512"`.
  - `test_command_has_limits`: the command starts `["systemd-run", "--user", "--pipe", "--wait", "--quiet", f"--unit={unit}", f"--slice={slice_}"]` (no `--collect`: the unit's `Result` is read after it exits) and contains `-p MemoryMax=1024M`, `-p MemorySwapMax=0`, `-p CPUQuota=100%`, `-p TasksMax=64` and `-p OOMPolicy=kill`.
  - `test_command_no_network`: with `network=False`, it has `--unshare-net` and no `pasta`.
  - `test_command_network`: with `network=True`, `pasta` comes before `bwrap`, with the options `--config-net`, `--no-map-gw`, `-t none`, `-u none`, `-T none` and `-U none`. `--unshare-net` is absent.
  - `test_command_view`: the command contains:
    - `--die-with-parent`, `--unshare-pid`, `--new-session`, `--clearenv`;
    - `--size 536870912 --tmpfs /tmp`;
    - `--ro-bind` for each `python_paths` entry, at the same path;
    - `--bind` for a writable mount and `--ro-bind` for a read-only one, at `inside`.
    
    It never contains the home folder as a bind source unless that exact path is in `python_paths` or `mounts`.
  - `test_command_env`: only `PATH`, `HOME=/tmp`, `LANG=C.UTF-8`, `PYTHONDONTWRITEBYTECODE=1`, plus the `env` passed in, are set, through `--setenv`.

- [ ] **Step 2: Run them**

  Run `scripts/test.sh tests/sandbox`. Expected: FAIL with `ModuleNotFoundError: app.sandbox`.

- [ ] **Step 3: Implement `core.py`, `command.py` and `__init__.py`**
  - The unit runs as a transient service (`--pipe --wait`), not a scope, so its `Result` can still be read after it exits. **Ruling against the spec's "scope":** a scope's cgroup and result vanish with its last process. The slice and the limits are the same.
  - `/etc` is bound read-only only for these: `ssl`, `ca-certificates`, `resolv.conf`, `hosts`, `nsswitch.conf`, `localtime`, `ld.so.cache`, `alternatives`, `passwd`, `group`.
  - `/usr` is bound read-only. On a merged-usr system, `/bin`, `/lib`, `/lib64` and `/sbin` become `--symlink`s.
  - Also: `--proc /proc`, `--dev /dev`, `--chdir /tmp`.

- [ ] **Step 4: Run the unit tests**

  Run `scripts/test.sh tests/sandbox/test_command.py tests/sandbox/test_limits.py`. Expected: PASS.

- [ ] **Step 5: Write the real-sandbox tests** in `tests/sandbox/test_real_sandbox.py`, all marked `real_sandbox`. They are skipped with the start check's reason when `start_sandbox(settings)` returns an `UnavailableSandbox`, and the network tests are also skipped when `network` is False.
  - `test_memory_limit`: Python allocating 300 MB, run with `memory_mb=128`, gives `outcome() == "out of memory (limit 128 MB)"`, and the test process is still alive.
  - `test_tasks_limit`: a loop of `subprocess.Popen(["sleep","30"])`, run with `tasks=16`, gives `outcome() == "too many processes (limit 16)"`.
  - `test_kill_leaves_nothing`: spawn `sh -c 'sleep 300 & sleep 300'`, then `kill()`. Afterwards `systemctl --user list-units --all 'teamai-sbx-*' --no-legend` prints nothing.
  - `test_hidden_files`: a file written under `tmp_path` on the host can't be opened inside; `Path.home()` doesn't exist inside; `os.environ` inside has no `HARNESS_` key.
  - `test_no_network`: with `network=False`, `socket.create_connection(("1.1.1.1", 443), 3)` raises.
  - `test_network_internet_only`: with `network=True`, DNS resolution of `example.com` works, and connecting to `127.0.0.1:<a port the test listens on, on the host>` and to the default gateway fails.
  - `test_slice_limit`: a sandbox started with `sandbox_memory_max="256M"`, running two nodes of 200 MB each, gives one of them `"out of memory (all sandboxes together, limit 256 MB)"`.

- [ ] **Step 6: Implement `systemd.py`**
  - **`SystemdSandbox.start(settings)` runs these checks:**
    - `bwrap` is on PATH;
    - a test service with `bwrap --ro-bind / / true` succeeds;
    - `systemctl --user set-property --runtime teamai-sandbox.slice MemoryMax=… MemorySwapMax=0 TasksMax=…` succeeds;
    - `pasta` is on PATH and a test run of `true` through it succeeds. Only this check sets `network`.
    
    It then calls `sweep()`. The first failing check becomes the `reason`, e.g. `bubblewrap not installed`.
  - **Unit names:** `teamai-sbx-<12 hex>`.
  - **`sweep()`:** stops and resets every `teamai-sbx-*` unit.
  - **`kill()`:** runs `systemctl --user kill --signal=SIGKILL <unit>`, then `stop`.
  - **`outcome()`:**
    - While the unit runs, it watches the unit's cgroup (`ControlGroup` property) `pids.events` and `memory.events` every 0.25 s and keeps the last counts and `memory.peak`.
    - After exit, it reads `Result` (`systemctl --user show -p Result`) and runs `reset-failed`.
    - `Result=oom-kill` with a peak below 90% of the node's MemoryMax means the slice was full, and gives the "all sandboxes together" message. Otherwise it gives the node's own limit.
    - A `pids.events max` over 0 gives the tasks message.
    - Scratch-full is detected by the caller (Task 2) from `No space left on device` in stderr.
  - `spawn` raises `SandboxUnavailable("no network helper (install passt)")` when `network` is asked for and missing. It raises `SandboxUnavailable("memory limit … is above the limit of all sandboxes together (…)")` when `limits.memory_mb > memory_max_mb`.
  - `python_paths(python)` is computed once per interpreter by running `python -I -c "import sys,json;print(json.dumps([sys.prefix, sys.base_prefix]))"`, plus the resolved interpreter's directory.

- [ ] **Step 7: Add the test fakes and wire conftest**
  - In `tests/sandbox_fake.py`:
    - `PassthroughSandbox` runs `argv` directly with `asyncio.create_subprocess_exec` and pipes. It has `available=True`, `network=True`, `memory_max_mb=12288`, `kill()` → `proc.kill()`, and `outcome()` → None.
    - `RecordingSandbox(PassthroughSandbox)` keeps `calls: list[dict]` of the spawn keyword arguments.
  - In `conftest.py`, an autouse fixture monkeypatches `app.sandbox.start_sandbox` to return a `PassthroughSandbox`, unless the test has the `real_sandbox` marker.

- [ ] **Step 8: Run the sandbox tests**

  Run `scripts/test.sh tests/sandbox -v`. Expected: the unit tests PASS. The real tests PASS on the owner's machine; without passt, the network tests SKIP with `no network helper (install passt)`. The owner installs passt once with `sudo apt install passt`. Ask them; do not run sudo.

- [ ] **Step 9: Commit**

  ```bash
  git add backend/app/sandbox backend/app/config.py backend/tests/sandbox backend/tests/sandbox_fake.py backend/tests/conftest.py backend/pyproject.toml
  git commit -m "feat(sandbox): bwrap under a systemd slice, with limits and internet-only network"
  ```

### Task 2: Code nodes run in the sandbox

**Files:**
- Modify: `backend/app/nodes/subprocess_runner.py`, `backend/app/nodes/builtin/python_code.py`, `backend/app/library/spec.py`, `backend/app/library/node.py`, `backend/app/operator/mcp_server.py` (the propose tool schema gains `network` and `limits`)
- Test: `backend/tests/nodes/test_subprocess_runner.py`, `backend/tests/nodes/test_python_code.py`, `backend/tests/library/test_library_node.py` (create if missing)

**Interfaces:**
- Consumes: Task 1's `get_sandbox`, `Limits`, `Mount`, `SandboxUnavailable` and `Spawned`.
- Produces:
  - `run_python(code, inputs, outputs, timeout_s, on_log, cancelled, *, goal=None, python=sys.executable, extra=None, secrets=None, limits: Limits = Limits(), network: bool = False, mounts: list[Mount] = [])`. It spawns through `get_sandbox().spawn([python, "-I", "-c", BOOTSTRAP], ...)`.
  - `PythonCodeConfig` gains `network: bool = False`, `limits: dict = {}` (validated with `Limits.parse`, so an over-bound value makes the config invalid) and `storage: list[str] = []` (the names of storage input ports).
  - `LibrarySpec` gains `network: bool = False` and `limits: dict = {}`, both validated with `Limits.parse`.

- [ ] **Step 1: Write the failing tests**
  - `test_runs_in_sandbox`: with a `RecordingSandbox` set, `run_python("result = 1", {}, ["result"], 10, ...)` returns `{"result": 1}`. The recorded call has `network=False`, `limits=Limits()`, `mounts=[]`.
  - `test_unavailable_is_node_error`: with `set_sandbox(UnavailableSandbox("bubblewrap not installed"))`, the call raises `NodeError("sandbox unavailable: bubblewrap not installed")`.
  - `test_limit_message`: with a fake whose `outcome()` returns `"out of memory (limit 1 GB)"` and whose process exits with -9, `NodeError` has exactly that message.
  - `test_timeout_message`: `while True: pass`, with `timeout_s=1`, raises `NodeError("timed out after 1 s")`, and the fake's `kill` was awaited.
  - `test_scratch_full`: stderr containing `No space left on device` gives `NodeError("scratch space full (limit 512 MB)")`.
  - `test_old_hash_kept`: `PythonCode().code_texts(PythonCodeConfig(code="x=1", effect="read")) == ["effect:read\nx=1"]`.
  - `test_network_and_limits_in_text`: with `network=True` and `limits={"memory_mb": 2048}`, the text is `"effect:read\nnetwork:on\nlimits:memory_mb=2048,cpus=1.0,tasks=64,scratch_mb=512\nx=1"`.
  - `test_storage_ports`: `PythonCode().ports(PythonCodeConfig(inputs=["a"], storage=["media"]))[0]` holds `Port("a","any")` and `Port("media","storage")`. A storage name that is also in `inputs` makes the config invalid.
  - `test_library_spec_network`: `LibrarySpec(..., network=True, limits={"tasks": 300})` raises ValidationError; with `tasks: 100` it parses. The library node passes `network` and `Limits.parse(spec.limits)` to `run_python`, which is checked with `RecordingSandbox`.

- [ ] **Step 2: Run them**

  Run `scripts/test.sh tests/nodes tests/library`. Expected: the new tests FAIL.

- [ ] **Step 3: Implement**
  - `run_python` replaces `create_subprocess_exec` and `_kill` with `Spawned`. A cancel, a timeout or the end always awaits `kill()`.
  - Error precedence: `outcome()` message, then timeout, then scratch-full, then the traceback as today.
  - `PythonCode.description = "Runs Python code in a sandbox"`.
  - `code_texts` inserts the `network:on` and `limits:` lines only when they aren't the defaults, in that order.
  - The `storage` names become ports of type `storage` (`PortType` gains `"storage"`). This is the only change to `app/nodes/base.py`.

- [ ] **Step 4: Run the whole backend suite**

  Run `scripts/test.sh`. Expected: PASS. Existing run_python tests pass through `PassthroughSandbox`.

- [ ] **Step 5: Commit**: `feat(nodes): Python and library code run in the sandbox; network and limits are approved code`

### Task 3: Package installs in the sandbox

**Files:**
- Modify: `backend/app/library/envs.py`
- Test: `backend/tests/library/test_envs.py`

**Interfaces:**
- Consumes: Task 1's `get_sandbox`, `Limits` and `Mount`.
- Produces: the default `_run(cmd)` of `LibraryEnvs` spawns `cmd` through `get_sandbox().spawn(cmd, python=base_python, limits=Limits(memory_mb=2048, tasks=128, scratch_mb=2048), network=True, mounts=[Mount(env_dir, str(env_dir), writable=True)], timeout_s=self.timeout)`, with the env folder mounted at its own path, because a venv records absolute paths.

- [ ] **Step 1: Write the failing tests**
  - `test_install_spawns_sandboxed`: with a `RecordingSandbox`, `ensure(["six==1.16.0"])`, using a stub command that only touches files, records `network=True` and one writable mount equal to the env folder.
  - `test_install_unavailable`: with an `UnavailableSandbox`, `ensure` raises `EnvError("sandbox unavailable: no network helper (install passt)")` when that is the reason.

- [ ] **Step 2: Run them**

  Run `scripts/test.sh tests/library/test_envs.py`. Expected: FAIL.

- [ ] **Step 3: Implement** `_run` as a method that uses the sandbox, keeping the injectable `run` hook. It takes an `env_dir` argument so it knows the mount.

- [ ] **Step 4: Run the library tests**

  Run `scripts/test.sh tests/library`. Expected: PASS.

- [ ] **Step 5: Commit**: `feat(library): package installs run in the sandbox with internet-only network`

### Task 4: Expressions without eval

**Files:**
- Modify: `backend/app/nodes/expressions.py`, `backend/app/nodes/base.py` (`problems`), `backend/app/nodes/builtin/condition.py`, `loop.py`, `guard.py`, `backend/app/engine/graph.py` (`validate` calls `problems`)
- Test: `backend/tests/nodes/test_expressions.py`, `backend/tests/engine/test_validate.py`

**Interfaces:**
- Produces:
  - `eval_expr(expr: str, variables: dict) -> Any` (same signature).
  - `check_expr(expr: str) -> str | None`, the grammar error or None.
  - `NodeType.problems(self, config) -> list[str]`, which defaults to `[]`. Condition, Loop and Guard return `check_expr` errors, prefixed with the field name.
  - `validate` adds `ValidationIssue(level="error", message=..., node_id=n.id)` for each problem.

- [ ] **Step 1: Write the failing tests**
  - `test_allowed`:
    - `eval_expr("score >= 8", {"score": 9}) is True`;
    - `eval_expr("value['a'] + 1", {"value": {"a": 1}}) == 2`;
    - `eval_expr("value.get('a', 0)", {"value": {}}) == 0`;
    - `eval_expr("len(value) > 2 and 'x' in value", {"value": "xyz"}) is True`;
    - `eval_expr("max(1, 2)", {}) == 2`.
  - `test_refused` (each raises `NodeError` starting `expression error:`):
    - `"9**9"`;
    - `"().__class__"`;
    - `"value.upper()"`;
    - `"__import__('os')"`;
    - `"[x for x in value]"`;
    - `"lambda: 1"`;
    - `"'x' * 100001"`;
    - `"10**101"`, refused as `**` (the integer cap covers products: `"10000000000*" * 11` past the cap fails).
  - `test_source_cap`: a 2,001-character expression is refused.
  - `test_unknown_name`: `eval_expr("nope > 1", {})` gives `expression error: unknown name nope`.
  - `test_validate_reports`: a workflow with a Condition whose `expression="().__class__"` gets an error issue on that node id.

- [ ] **Step 2: Run them**

  Run `scripts/test.sh tests/nodes/test_expressions.py tests/engine/test_validate.py`. Expected: FAIL.

- [ ] **Step 3: Implement** a node-whitelist evaluator over `ast.parse(expr, mode="eval")`. It checks sizes after each `+` or `*` on strings, lists and ints. The allowed functions stay the current 11. `.get` is the only attribute allowed, and only on dicts.

- [ ] **Step 4: Run the whole suite**

  Run `scripts/test.sh`. Expected: PASS. The example's `score >= 8` still works.

- [ ] **Step 5: Commit**: `feat(nodes): expressions run through a strict parser, never eval`

### Task 4b: Home network on request, and the memory-limit message

Added 2026-10-31 after passt was installed: the owner decided the LAN is off by default and open on request; the real tests showed a flaky limit message.

**Files:**
- Modify: `backend/app/sandbox/command.py`, `backend/app/sandbox/systemd.py`, `backend/app/sandbox/core.py` (spawn gains `lan`), `backend/app/nodes/subprocess_runner.py`, `backend/app/nodes/builtin/python_code.py`, `backend/app/library/spec.py`, `backend/app/library/node.py`, `backend/app/operator/mcp_server.py` (propose tool gains `lan`)
- Test: `backend/tests/sandbox/test_command.py`, `backend/tests/sandbox/test_real_sandbox.py`, `backend/tests/nodes/test_python_code.py`, `backend/tests/library/test_spec.py`

**Interfaces:**
- Produces:
  - `Sandbox.spawn(..., network: bool, lan: bool = False, ...)`. `lan=True` with `network=False` raises `ValueError`.
  - `run_python(..., lan: bool = False)`.
  - `PythonCodeConfig.lan: bool = False`, which is invalid without `network`.
  - `LibrarySpec.lan: bool = False`, with the same rule.
  - The code text gains a `lan:on` line after `network:on`, only when it's on.

- [ ] **Step 1: Write the failing tests**
  - `test_command_lan_blocked_by_default`: with network on and `lan=False`, the in-namespace wrapper drops `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `100.64.0.0/10`, `169.254.0.0/16`, `fc00::/7` and `fe80::/10`. pasta's DNS forwarder address stays reachable. The host's own addresses are blocked as before.
  - `test_command_lan_on`: with `lan=True`, the private ranges aren't dropped, and the host's own addresses still are.
  - `test_lan_text`: with `network=True` and `lan=True`, the text is `"effect:read\nnetwork:on\nlan:on\nx=1"`. `lan=True` without `network` makes the config invalid, and the same holds for `LibrarySpec`.
  - The real test `test_network_lan_blocked` (real_sandbox): with network on, a connection to the default gateway's LAN address on port 53 or 80, or to any private address the host routes, fails. DNS lookup of `example.com` still works. With `lan=True`, the gateway is reachable when it answers on the host.
  - `test_memory_limit_message_is_own`, real: run the 128 MB test 10 times in a row, and every one reports `out of memory (limit 128 MB)`.
- [ ] **Step 2: Run them**

  Run `scripts/test.sh tests/sandbox tests/nodes tests/library`. Expected: the new tests FAIL. The memory test fails at least once in 10.
- [ ] **Step 3: Implement**
  - **The LAN drop:** the drop must beat the connected route that pasta copies into the namespace, which is more specific than a /16 blackhole. So the drop uses `nft` inside the namespace (an output-chain drop on destination ranges, with an accept for the DNS forwarder first), or an equivalent that a test proves.
  - **The memory message:** the own-limit vs. all-sandboxes decision reads the unit's own `memory.events` (`max`/`oom_kill`), or the slice's `memory.events.local`, never the slice's hierarchical `memory.events`.
- [ ] **Step 4: Run the whole suite**

  Run `scripts/test.sh`. Expected: PASS, with the real network tests passing now that passt is installed.
- [ ] **Step 5: Commit**: `feat(sandbox): the home network only on request; the memory message names the right limit`

### Task 5: The Storage node type and path rules

**Files:**
- Create: `backend/app/nodes/builtin/storage.py`, `backend/app/sandbox/paths.py`
- Modify: `backend/app/nodes/builtin/__init__.py`, `backend/app/engine/graph.py` (strict `storage` type), `backend/app/operator/mcp_server.py` (`_PORT_TYPE` enum gains `storage`), `frontend/src/store/workflow.ts:543` (the same strictness)
- Test: `backend/tests/nodes/test_storage_node.py`, `backend/tests/sandbox/test_paths.py`, `backend/tests/engine/test_validate.py`, `frontend/src/test/workflowStore.test.ts`

**Interfaces:**
- Consumes: Task 4's `NodeType.problems`.
- Produces:
  - `StorageConfig(kind: Literal["managed","folder"] = "managed", path: str = "", access: Literal["read","read-write"] = "read", cap_gb: float = 10)`.
  - `Storage` node type: name `storage`, title `Storage`, family `io`, no inputs, outputs `[Port("files","storage")]`. Its `run()` returns `{"files": {"storage": ctx.node_id}}`.
  - `code_texts`:
    - managed: `[f"storage:managed\ncap_gb:{cap_gb:g}"]`;
    - folder: `[f"storage:folder\npath:{realpath}\naccess:{access}\ncap_gb:{cap_gb:g}"]`.
  - `refused_reason(path: Path, settings: Settings) -> str | None` works on `os.path.realpath`. Its rules, from the spec, are:
    - the home folder itself, and any folder that contains it;
    - `/` and the system folders: `/etc`, `/usr`, `/bin`, `/boot`, `/dev`, `/proc`, `/sys`, `/var`, `/root`, `/run`;
    - `settings.tokens_dir`, anything inside it, or anything containing it;
    - the repo, its `.env`, and `settings.data_dir`;
    - the Operator's home and `/var/lib/harness`.
  - `managed_dir(settings, slug, node_id) -> Path` returns `settings.data_dir / "storage" / slug / node_id`.

- [ ] **Step 1: Write the failing tests**
  - `test_managed_text_default_approved`: `approve_builtin_defaults` covers `storage:managed\ncap_gb:10`.
  - `test_folder_refused`: for each of `Path.home()`, `"/"`, `"/etc"`, `settings.tokens_dir`, `settings.tokens_dir / "x"`, `settings.data_dir`, and a symlink in `tmp_path` pointing at `settings.tokens_dir`, `refused_reason` is not None.
  - `test_folder_allowed`: `tmp_path / "media"` gives None.
  - `test_folder_problem`: `Storage().problems(StorageConfig(kind="folder", path=str(Path.home())))` is non-empty; so is `kind="folder", path=""`.
  - `test_storage_port_strict`: in `validate`, a Storage `files` port into a Python `any` input gives `type mismatch: storage -> any`. Into a Python storage port, there's no issue.
  - Frontend `canConnect`: storage→any is false, storage→storage is true, any→storage is false.

- [ ] **Step 2: Run them**

  Run `scripts/test.sh tests/nodes/test_storage_node.py tests/sandbox/test_paths.py tests/engine/test_validate.py` and `scripts/test-web.sh src/test/workflowStore.test.ts`. Expected: FAIL.

- [ ] **Step 3: Implement**
  - In `validate`, `"any"` no longer matches `storage` on either side.
  - The Operator's home is `Path(pwd.getpwnam(settings.operator_os_user).pw_dir)` when that is set, else skipped.

- [ ] **Step 4: Run both suites**

  Run `scripts/test.sh` and `scripts/test-web.sh`. Expected: PASS.

- [ ] **Step 5: Commit**: `feat(nodes): Storage node and the folders it may never point at`

### Task 6: The wiring is approved

**Files:**
- Create: `backend/app/engine/wiring.py`
- Modify: `backend/app/engine/codegate.py` (`node_texts`), `backend/app/engine/runner.py` (`_code_approved`, `_gate`, `_tool_gate`), `backend/app/library/proposals.py` (`_code_target`)
- Test: `backend/tests/engine/test_wiring.py`, `backend/tests/engine/test_codegate.py`, `backend/tests/api/test_proposals_api.py` (or wherever proposals are tested)

**Interfaces:**
- Consumes: Task 5's Storage node, `StorageConfig` and `managed_dir`, and Task 2's storage ports.
- Produces:
  - `StorageWire(port: str, storage_id: str, kind: str, path: str, access: str, cap_gb: float)`: `path` is the realpath for a folder and the managed dir for managed.
  - `storage_wiring(wf, node_id, registry, settings) -> list[StorageWire]`. It counts only data edges whose source node is of type `storage` and whose target port is a `storage` port of `node_id`.
  - `texts_for_node(wf, node, registry, settings) -> list[str]` returns the type's `code_texts(config)` plus one text per wire:
    `f"storage-wire\ncode:{code_id}\nport:{w.port}\nstorage:{wf.slug}/{w.storage_id}\nkind:{w.kind}\npath:{w.path}\naccess:{w.access}"`
    - For a Python node, `code_id` is `code_hash` of its first code text.
    - For a library node, it's `library:{type_key}`.
  - `node_texts(wf, registry)` uses `texts_for_node`. It reads settings through `get_settings()`, unless a `settings` keyword is passed.
  - `RunManager._code_approved(live, nid, node_type, config) -> bool`.

- [ ] **Step 1: Write the failing tests**
  - `test_wire_text_needs_approval`: an approved Python node, newly wired to a folder Storage with `read-write`, has one unapproved text that starts with `storage-wire`.
  - `test_rewire_asks_again`: approve all; move the edge to a second Storage node, and the new wire text is unapproved.
  - `test_access_change_asks_again`: flip the folder Storage from `read` to `read-write`, and both its own text and the wire text are unapproved.
  - `test_library_wire`: a library node wired to Storage gives a wire text with `code:library:lib:x@1`.
  - `test_runner_refuses_unapproved_wire`: a run of that workflow fails the node with `CODE_WAITS`.
  - `test_proposal_covers_wire`: an Operator proposal for that node lists the wire text among its texts, and approving it lets the run go.

- [ ] **Step 2: Run them**

  Run `scripts/test.sh tests/engine/test_wiring.py tests/engine/test_codegate.py`. Expected: FAIL.

- [ ] **Step 3: Implement**
  - Every call site that today calls `code_texts` for gating uses `texts_for_node`. That covers `codegate.node_texts`, the runner's two gates (from `live.workflow`) and `_code_target`.
  - `api/library.py:49` and `approve_builtin_defaults` stay as they are; they gate code texts only.

- [ ] **Step 4: Run the whole suite**

  Run `scripts/test.sh`. Expected: PASS.

- [ ] **Step 5: Commit**: `feat(engine): a code node's Storage wiring is approved with its code`

### Task 7: Storage is mounted into code

**Files:**
- Modify: `backend/app/engine/runner.py` (`NodeContext.storage_mounts`), `backend/app/nodes/base.py` (the `RunContext` protocol), `backend/app/nodes/builtin/python_code.py`, `backend/app/library/node.py`, `backend/app/nodes/subprocess_runner.py` (the growth watcher)
- Test: `backend/tests/engine/test_storage_mounts.py`, `backend/tests/sandbox/test_real_sandbox.py` (one more real test)

**Interfaces:**
- Consumes: Task 6's `storage_wiring`, and Task 2's `run_python(..., mounts=...)`.
- Produces:
  - `NodeContext.storage_mounts() -> list[StorageMount]`, with `StorageMount(port, host: Path, inside=f"/storage/{port}", writable: bool, cap_bytes: int)`. It resolves the mounts from `live.workflow` through `storage_wiring`. A managed folder is created on first use. A folder Storage gets `refused_reason` checked again, and a refusal raises `NodeError(f"storage {port}: {reason}")`.
  - Code nodes replace each storage input's value with `inside` before running, and pass `mounts`.

- [ ] **Step 1: Write the failing tests**
  - `test_mount_from_graph`: with `RecordingSandbox`, a Storage node (managed, read-write) wired to a Python node's `media` port means the code sees `inputs["media"] == "/storage/media"`. The recorded mount host is `data/storage/<slug>/<storage id>`, and it is writable.
  - `test_forged_value_mounts_nothing`: a Python node A outputs `{"storage": "<id of a folder Storage>"}` into Python node B's `any` input. B's recorded mounts are `[]`. (Also: wiring A into B's storage port is a validation error.)
  - `test_refused_at_run`: a folder Storage whose path becomes a symlink to `tokens_dir` after approval fails the code node with `storage media: ...`.
  - `test_low_disk`: monkeypatch `shutil.disk_usage` to report 1 GB free, and a read-write mount fails the node with `not enough free disk for storage media (under 2 GB free)`.
  - `test_storage_full` (real sandbox): with `cap_gb=0.01`, a node writing 20 MB into its mount is killed with `storage full (limit 10 MB)`.

- [ ] **Step 2: Run them**

  Run `scripts/test.sh tests/engine/test_storage_mounts.py`. Expected: FAIL.

- [ ] **Step 3: Implement**
  - The growth watcher runs only while the node runs, every 1 s.
  - It sums file sizes under each writable mount with `os.scandir`, without following symlinks.
  - For a folder Storage it compares the growth against the size at the start; for a managed one it compares the total against the cap.
  - When a mount goes over, it kills the node through `Spawned.kill()`, and the node fails with the storage message.

- [ ] **Step 4: Run the whole suite**

  Run `scripts/test.sh`. Expected: PASS.

- [ ] **Step 5: Commit**: `feat(engine): wired Storage folders are mounted into code, with a size cap`

### Task 8: The Storage API, startup and rename

**Files:**
- Create: `backend/app/api/storage.py`
- Modify:
  - `backend/app/main.py`: `start_sandbox`, `set_sandbox`, `app.state.sandbox`, the router;
  - `backend/app/api/workflows.py`: rename moves the folder; a leftover folder counts as history;
  - `backend/app/api/health.py`, or wherever `/health` lives: `GET /sandbox`.
- Test: `backend/tests/api/test_storage_api.py`, `backend/tests/api/test_rename_api.py`, `backend/tests/api/test_sandbox_status.py`

**Interfaces:**
- Consumes: Task 1's `start_sandbox`, and Task 5's `managed_dir` and `refused_reason`.
- Produces:
  - `GET /sandbox` (owner or Operator) returns `{"available": bool, "network": bool, "reason": str | null}`.
  - `GET /workflows/{slug}/storage/{node_id}/files`, for the owner or the same-slug Operator:
    - it returns `{"files": [{"name": rel_path, "size": int, "modified": float, "kind": "image"|"audio"|"video"|"text"|"other"}], "total": int, "cut": bool}`, newest first, at most 500 entries, without following symlinks;
    - it answers 404 for an unknown node, and 409 `"the folder is not approved yet"` for a folder Storage whose code text isn't approved.
  - `POST /workflows/{slug}/storage/{node_id}/files` (owner, multipart `file`):
    - managed only, otherwise 400;
    - the name is reduced to its basename, and empty or dot-leading names give 422;
    - it is streamed to disk, and over 2 GB gives 413 with the partial file removed;
    - an existing name is replaced.
  - `GET /workflows/{slug}/storage/{node_id}/files/{path:path}` (owner) returns a `FileResponse`. It answers 404 outside the folder after `realpath`.
  - `DELETE` of the same path (owner, managed only) returns 204.
  - `GET /storage/leftover` (owner) returns `[{"slug", "node_id", "size"}]` for managed folders whose workflow or node no longer exists.
  - `DELETE /storage/leftover/{slug}/{node_id}` (owner) answers 409 if it isn't a leftover, otherwise `rmtree` and 204.
  - Rename: `data/storage/<old>` moves to `<new>` as a `_move_the_rest` step, with the warning `storage files still under <old>`. If `data/storage/<new>` exists, the rename answers 409 `"a deleted workflow with that name left its history; pick another name"`.

- [ ] **Step 1: Write the failing tests.** One per bullet above: status codes, the listing shape, the 2 GB cap (set a test-only module constant `MAX_UPLOAD` low with monkeypatch), Operator access to the listing only (`OperatorClient` POST, GET of a file and DELETE give 403), leftover detection after deleting a workflow and after removing a node, and both rename cases. Plus `test_status_unavailable`: with `start_sandbox` returning `UnavailableSandbox("bubblewrap not installed")`, `GET /sandbox` gives `{"available": false, "network": false, "reason": "bubblewrap not installed"}`, and `/health` is still 200.

- [ ] **Step 2: Run them**

  Run `scripts/test.sh tests/api/test_storage_api.py tests/api/test_rename_api.py tests/api/test_sandbox_status.py`. Expected: FAIL.

- [ ] **Step 3: Implement.** The lifespan awaits `start_sandbox(settings)`, calls `set_sandbox`, and logs the reason once when it's unavailable.

- [ ] **Step 4: Run the whole suite**

  Run `scripts/test.sh`. Expected: PASS.

- [ ] **Step 5: Commit**: `feat(api): Storage files, uploads, leftovers and sandbox status; rename moves storage`

### Task 9: The Operator and the example

**Files:**
- Modify: `backend/app/operator/mcp_server.py` (`list_storage`), `.claude/skills/operator/SKILL.md`, `workflows/example-loop.json`
- Test: `backend/tests/operator/test_mcp_server.py` (or the existing tool tests), `backend/tests/test_example_workflow.py`

**Interfaces:**
- Consumes: Task 8's listing route.
- Produces:
  - The MCP tool `list_storage(node_id: str)` calls `GET /workflows/{slug}/storage/{node_id}/files`.
  - In the example, the `save` node gets `storage: ["out"]` and code that writes `os.path.join(inputs["out"], "blurb.md")`. It sets `path` to `"out/blurb.md"`, a path relative to the Storage node, not a host path. A new managed Storage node `files`, with access `read-write`, is wired into `save.out`.

- [ ] **Step 1: Write the failing tests**
  - `test_list_storage_tool`: the tool returns the listing for the Operator's slug.
  - The example test asserts that the file is at `data/storage/example-loop/files/blurb.md`, not at `data/out/blurb.md`.

- [ ] **Step 2: Run them**

  Run `scripts/test.sh tests/operator tests/test_example_workflow.py`. Expected: FAIL.

- [ ] **Step 3: Implement.** SKILL.md gains a "Storage and network" section:
  - files reach code only through wired Storage nodes;
  - existing folders, read-write access, network and limits wait for the owner's approval;
  - the always-refused folders;
  - `list_storage` lists names and sizes, not contents.

- [ ] **Step 4: Run the whole suite**

  Run `scripts/test.sh`. Expected: PASS.

- [ ] **Step 5: Commit**: `feat(operator): list_storage tool; the example saves into a Storage node`

### Task 10: The Storage node on the canvas

**Files:**
- Create: `frontend/src/components/storage/StorageView.tsx`, `StorageBody.tsx`
- Modify: `frontend/src/api/client.ts`, `frontend/src/components/nodes/BaseNode.tsx`
- Test: `frontend/src/test/StorageView.test.tsx`, `frontend/src/test/client.test.ts`

**Interfaces:**
- Consumes: Task 8's routes.
- Produces:
  - `client.ts`:
    - `listStorage(slug, nodeId): Promise<{files: StorageFile[], total: number, cut: boolean}>`;
    - `uploadStorage(slug, nodeId, file: File): Promise<void>`;
    - `deleteStorageFile(slug, nodeId, path)`;
    - `storageFileUrl(slug, nodeId, path): string`;
    - `getSandbox()`;
    - `listLeftoverStorage()`;
    - `deleteLeftoverStorage(slug, nodeId)`.
  - `<StorageView slug nodeId managed />` renders the listing, newest first.
    - Each row shows the name, a human size and the modified time.
    - Previews: an image is an `<img>` (max 96 px tall); audio is `<audio controls preload="none">`; video is `<video controls preload="metadata">`; text shows its first 5 lines, fetched with a `Range: bytes=0-2047` header and rendered as plain text.
    - Each row has a download link.
    - When `managed`, there's an `Upload` button (a hidden `<input type="file" multiple>`) and a `Delete` button per row, which asks first.
  - `BaseNode` renders `<StorageBody>`, a collapsed `StorageView` showing the 3 newest files and a count, for `node.type === 'storage'`. It refreshes on the run's `run_finished` event for the workflow on screen.

- [ ] **Step 1: Write the failing tests**
  - `StorageView` lists 2 mocked files with their sizes (`1.5 MB`).
  - An image row has an `img` whose `src` is `storageFileUrl(...)`.
  - Upload calls `uploadStorage` once per chosen file and then lists again.
  - Delete asks with `window.confirm`, then calls `deleteStorageFile`.
  - With `managed=false`, there's no Upload button.
  - A failing list shows `Could not list the files: <message>`.

- [ ] **Step 2: Run them**

  Run `scripts/test-web.sh src/test/StorageView.test.tsx src/test/client.test.ts`. Expected: FAIL.

- [ ] **Step 3: Implement**, following `DisplayWindow.tsx` and `OperatorBody.tsx` for style.

- [ ] **Step 4: Run the frontend suite**

  Run `scripts/test-web.sh`. Expected: PASS.

- [ ] **Step 5: Commit**: `feat(web): Storage node lists, previews, uploads and deletes its files`

### Task 11: Phone, leftovers and the sandbox notice

**Files:**
- Create: `frontend/src/components/storage/LeftoverStorage.tsx`, `frontend/src/components/phone/StorageButton.tsx`
- Modify: `frontend/src/components/phone/PhoneView.tsx`, `frontend/src/components/WorkflowPicker.tsx`, `frontend/src/components/CanvasMenu.tsx`, `frontend/src/components/TopBar.tsx`
- Test: `frontend/src/test/LeftoverStorage.test.tsx`, `frontend/src/test/PhoneView.test.tsx`, `frontend/src/test/WorkflowPicker.test.tsx`

**Interfaces:**
- Consumes: Task 10's `StorageView` and client functions.
- Produces:
  - **The phone:** a `Files` button in the phone top bar, shown when the workflow has Storage nodes. It opens a window like the Display button does: a list of the Storage nodes when there are several, then a `StorageView` with uploads for managed nodes.
  - **Leftover storage:** `Storage…` sits in both workflow menus, after `Rename…`. It opens `LeftoverStorage`, which lists leftover folders with their sizes and a `Delete` per row, asking first: `Delete the files of <node_id> (<size>)? This cannot be undone.` When there are none, it shows `No leftover storage.`
  - **The notice:** when `getSandbox()` says `available: false`, the TopBar shows `Code nodes cannot run: <reason>`, and `Network nodes cannot run: install passt` when only `network` is false.

- [ ] **Step 1: Write the failing tests**, one per bullet: the button's presence and absence, the list then the view, the menu item's position after `Rename…`, the confirm text, the empty text, and both notice texts.

- [ ] **Step 2: Run them**

  Run `scripts/test-web.sh src/test/LeftoverStorage.test.tsx src/test/PhoneView.test.tsx src/test/WorkflowPicker.test.tsx`. Expected: FAIL.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run the frontend suite**

  Run `scripts/test-web.sh`. Expected: PASS.

- [ ] **Step 5: Commit**: `feat(web): Storage on the phone, leftover storage, sandbox notice`

### Task 12: Docs

**Files:**
- Modify: `docs/guide/security.md`, `node-library.md`, `operator.md`, `setup-and-run.md`, `approvals.md`, `story.md`, `docs/superpowers/followups.md`, `README.md` (if it states "no sandbox")

- [ ] **Step 1: Write the docs**, with the wording the spec's Docs section asks for. `setup-and-run.md` gains a "Sandbox requirements" section: `bwrap --version`, `sudo apt install passt`, `systemctl --user status` works, and what `GET /sandbox` says. In `story.md`, the "Still open" line about code nodes becomes "the sandbox shares the kernel". `followups.md` loses "Sandbox, next stage" and gains the deferred minors from the final review.

- [ ] **Step 2: Check that no stale claims are left**

  Run `grep -rn "not sandboxed\|no sandbox\|unsandboxed" docs README.md backend/app`. Expected: only lines that describe the kernel, or the network caveat.

- [ ] **Step 3: Commit**: `docs: the code sandbox and Storage node`

### After the last task (local session only)

Rebuild `frontend/dist` (`cd frontend && npm run build`). File eyeball tasks after the commits:
- the Storage node lists and previews files on the canvas;
- Upload adds a file;
- Delete asks first;
- the phone `Files` button and window;
- `Storage…` in both menus and the leftover dialog;
- the TopBar notice `Network nodes cannot run: install passt`, checked before passt is installed; the full "Code nodes cannot run" notice is covered by its frontend test only;
- a Python node with `network` on asks for approval again.

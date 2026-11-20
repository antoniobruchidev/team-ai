# Service Nodes and Serving Runs Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a Docker node (rootless Podman) and an App node (an installed program in the code-node sandbox). Each one starts a long-running service. The run that started it stays live, as **serving**, until the service is stopped.

**Architecture:**
- **Serving runs.** The scheduler gets a *hold*: a node whose service is listening finishes its step, but holds the run open. While any hold exists, the run's status is `serving`.
- **The service manager.** A new `ServiceManager` (`backend/app/serving/`) owns the processes, in the style of `PodManager`. It kills them when the run ends or the harness stops, and reaps leftovers at startup.
- **Ports.** A service binds only on loopback. A harness TCP proxy listens on each port approved beyond the box, with the approved reach, and counts requests.
- **Events.** A service hands data downstream by printing `TEAMAI-EVENT <json>` lines on its stdout. Each line starts a new downstream round.

**Tech Stack:** Python 3.13, asyncio, FastAPI, rootless Podman 5 (through a root-owned sudo wrapper, run as `harness-operator`), the existing systemd-run + pasta + bwrap sandbox, React + zustand, vitest.

**Spec:** `docs/superpowers/specs/2026-11-20-box-agents-services-skills-design.md`, Part 1 only.

## Global Constraints

- **Tests:** run them only through `scripts/test.sh <path>` (backend) and `scripts/test-web.sh <path>` (frontend). Never run bare `pytest` or `vitest`.
- **Ports:** the backend is on 7440 and Vite on 7441. Never restart 7440. After a frontend change, run `npm run build` in `frontend/`.
- **Public repo:** no real host names, IPs, emails or home paths in code, tests or docs.
- **Commits:** every commit ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- **Containers:** they run under rootless Podman as `harness-operator`, never through the `docker` group. They get no host network. A port binds only as approved. *(spec, owner 2026-11-20)*
- **App node:** it runs inside the same sandbox as code nodes, reaches only what was approved, and reaches the owner's files only through Storage nodes. *(spec)*
- **Reach:** a port beyond the box reaches either `machine` (this machine only) or `home` (the home network). The internet is out of scope. *(spec)*
- **Lifetime:** a run with a serving service does not end until the service stops. Stopping the last service ends the run. *(spec)*
- **Harness stop:** when the harness stops, it stops every container and program its runs started. Serving runs stay stopped at the next start. *(spec)*
- **Iteration cap:** the per-node iteration cap does not apply to rounds started by service events. The spending limit and ceiling still do, and so does stopping. *(spec)*
- **Copy:**
  - status word: `serving`;
  - Stop button: `Stop service`;
  - refusal of a second run: `a run of this workflow is serving: stop it first`.

## Rulings made while planning (spec corrections, written into the spec in Task 10)

1. **Code nodes run as the backend's own user,** held by bwrap. They do not run as `harness-operator`. The App node runs exactly as code nodes do. Only Podman runs as `harness-operator`, through the existing sudoers allowlist.
2. **No second run waits behind a live run today.** A run start for a workflow with a serving run is refused instead (409), since two services would fight over ports.
3. **The Docker node has no Storage mounts in Part 1.** Storage folders belong to the backend user and a `harness-operator` container cannot read them. This is noted in `docs/superpowers/followups.md`.
4. **Container outbound network is `none` or on.** On includes the home network, and the approval text says so (`network: on, home network reachable`). The App node keeps the sandbox's lan blocking.
5. **Each service start is a write approval.** Both node types have `effect = "write"`, so each start asks the owner, with the image or program and ports in the page text. Editing the config needs code approval, because the whole config goes into `code_texts`.
6. **The proxy counts requests.** It counts connections, shown as requests. Waking an agent is Part 2's job: Part 1 exposes the count and an `on_connection` hook only.
7. **Image digest.** A Docker node's image must be pinned by digest (`name@sha256:<64 hex>`). An image without one is a validation problem.

## Review Focus

1. **A service that never listens** (wrong port, crashes at start). The node fails within `start_timeout_s` (default 60) with a message naming the port, and the process or container is gone.
2. **A service that crashes after it started serving.** Its node shows failed. If it was the last service, the run ends `failed`. No process is left behind.
3. **Ports already taken.** An approved outside port that is already in use on this machine, or two service nodes in one workflow using the same outside port, fails the start with a clear message instead of hanging.
4. **The owner stops the run while a service is still starting.** The process or container is killed, and nothing keeps listening.
5. **The backend killed with a container running.** The next start removes containers labelled with this install's id.

Each item has a test in the task that owns it, named below.

---

### Task 1: Podman for harness-operator: setup and command builder

**Files:**
- Modify: `scripts/setup-operator-user.sh`
- Create: `scripts/teamai-podman` (the wrapper, installed by the setup script to `/usr/local/libexec/teamai-podman`, owned by root, mode 755)
- Create: `backend/app/serving/__init__.py`, `backend/app/serving/podman.py`
- Test: `backend/tests/operator/test_setup_script.py`, `backend/tests/serving/test_podman.py`

**Interfaces:**
- Produces:
  - `WRAPPER = "/usr/local/libexec/teamai-podman"`
  - `def podman_argv(args: list[str]) -> list[str]`, which returns `["sudo", "-n", "-u", "harness-operator", "--", WRAPPER, *args]`
  - `@dataclass class ContainerSpec: image: str; command: list[str]; env: dict[str, str]; ports: list[int]; network: bool; memory_mb: int; cpus: float`
  - `def run_args(spec: ContainerSpec, *, name: str, install_id: str, run_id: str, host_ports: dict[int, int]) -> list[str]`. It builds the `run` arguments. `host_ports` maps a container port to the loopback port it is published on.
  - `async def podman_problem() -> str | None`. It returns None when `podman_argv(["info", "--format", "{{.Host.Security.Rootless}}"])` prints `true`, and otherwise a reason that ends `run: sudo scripts/setup-operator-user.sh --podman`.

- [ ] **Step 1: Write the failing tests.**

```python
def test_run_args_bind_loopback_only_and_drop_privileges():
    spec = ContainerSpec(image="ghcr.io/x/app@sha256:" + "a" * 64, command=["serve"], env={"MODE": "live"},
                         ports=[8080], network=False, memory_mb=512, cpus=1.0)
    args = run_args(spec, name="teamai-i1-r1-web", install_id="i1", run_id="r1", host_ports={8080: 41234})
    assert args[:2] == ["run", "-d"]
    assert "--network=none" in args and "-p" not in args          # no network: no published port
    spec.network = True
    args = run_args(spec, name="teamai-i1-r1-web", install_id="i1", run_id="r1", host_ports={8080: 41234})
    assert ["-p", "127.0.0.1:41234:8080"] == args[args.index("-p"):args.index("-p") + 2]
    for flag in ("--cap-drop=all", "--security-opt=no-new-privileges", "--memory=512m", "--cpus=1.0",
                 "--label=teamai.install=i1", "--label=teamai.run=r1", "--rm"):
        assert flag in args
    assert "--network=host" not in args
    assert args[-2:] == [spec.image, "serve"]

def test_podman_argv_goes_through_the_wrapper_as_the_operator_user():
    assert podman_argv(["ps"]) == ["sudo", "-n", "-u", "harness-operator", "--", WRAPPER, "ps"]
```

  - A container without network still needs its port reachable for the proxy. Use `--network=pasta:--no-map-gw` together with an outbound block, and spell that out in the docstring. If that is not possible with Podman 5, the ruling is that **a Docker node with ports needs `network: true`**, and `problems()` says so. Pin whichever you choose in this test.
  - In `test_setup_script.py`, add: `--print-sudoers` output contains the line `<owner> ALL=(harness-operator) NOPASSWD: /usr/local/libexec/teamai-podman`.

- [ ] **Step 2: Run them.** Run `scripts/test.sh tests/serving/test_podman.py tests/operator/test_setup_script.py -q`. Expected: FAIL, because the module and the sudoers line are missing.

- [ ] **Step 3: Implement.**
  - **The wrapper** sets `XDG_RUNTIME_DIR=/run/user/$(id -u)` and `exec /usr/bin/podman --cgroup-manager=cgroupfs --events-backend=file "$@"`.
  - **The setup script** gets a `--podman` flag. It adds a subuid and subgid range of 65536 for `harness-operator` if none exists (`usermod --add-subuids/--add-subgids`), runs `loginctl enable-linger harness-operator`, installs the wrapper, and adds the sudoers line. It refuses with a message if `/usr/bin/podman` is missing.

- [ ] **Step 4: Run the tests.** Expected: PASS.

- [ ] **Step 5: Commit.** Message: `feat(serving): rootless Podman for the Operator user, and its command builder`.

### Task 2: The scheduler holds a serving run open

**Files:**
- Modify: `backend/app/engine/scheduler.py`, `backend/app/store/runs.py:15` (`RunStatus`), `backend/app/engine/runner.py` (the live-status tuples in `live_by_slug`, `live_runs`, `live_using_type`, `overlay`), `backend/app/engine/limits.py:17` (`_LIVE`), `backend/app/engine/events.py` (new event types)
- Test: `backend/tests/engine/test_serving_hold.py`

**Interfaces:**
- Produces:
  - `RunStatus` gains `"serving"`. Every live-status tuple in the backend gains it.
  - `Scheduler.hold(node_id: str) -> None` and `Scheduler.release(node_id: str, *, failed: bool = False, error: str | None = None) -> None`. Release with `failed=True` emits `node_failed` with `error` for that node and marks the run failed.
  - `Scheduler.status()` returns `"serving"` when holds exist and nothing else is running or waiting.
  - `async Scheduler.service_event(node_id: str, port: str, value: Any) -> None`. It stores the value, emits `service_event` `{port, value}` for the node, and propagates downstream. Those downstream launches skip the iteration cap.
  - Event types: `service_started` `{addresses}`, `service_event` `{port, value}`, `service_stopped` `{reason}`.

- [ ] **Step 1: Write the failing tests** with a fake node type that calls `ctx.hold()` (added to `NodeContext`: `ctx.hold()` calls `scheduler.hold(self.node_id)`) and then returns.
  - `test_a_held_run_stays_live_as_serving_until_released`: after the node finishes, `scheduler.status() == "serving"` and `run()` has not returned. `release("svc")` makes `run()` return `"completed"`.
  - `test_a_failed_release_fails_the_run`: `release("svc", failed=True, error="exited with 1")` gives the run `"failed"`, with a `node_failed` event carrying that error.
  - `test_service_events_start_downstream_rounds_past_the_iteration_cap`: with `max_iterations_per_node=2`, 5 calls to `service_event("svc", "events", i)` run the downstream node 5 times, and the run is not failed.
  - `test_stop_releases_every_hold`: `scheduler.stop("stopped by you")` ends the run as `"stopped"`.

- [ ] **Step 2: Run them.** Run `scripts/test.sh tests/engine/test_serving_hold.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement.** Holds are a set plus an `asyncio.Event`. The exit check `if not self._tasks:` waits while holds exist, the same way it waits on `_open_wakes`. A launch caused by `service_event` passes `capped=False` to `_launch`.

- [ ] **Step 4: Run** `scripts/test.sh tests/engine -q`. Expected: PASS, with no regressions.

- [ ] **Step 5: Commit.** Message: `feat(engine): a run stays live as serving while a node holds it`.

### Task 3: The service manager

**Files:**
- Create: `backend/app/serving/manager.py`
- Modify: `backend/app/main.py`. Wire it into the `on_run_finished` chain before `run_limits.run_finished`, add `close()` in the shutdown `finally`, and call `sweep()` at startup after `sandbox.sweep()`.
- Modify: `backend/app/engine/runner.py`. Add `NodeContext.services`, injected like `ctx.pods`.
- Test: `backend/tests/serving/test_manager.py`

**Interfaces:**
- Produces:
  - `class Service(Protocol)`:
    - `addresses: dict[str, str]`
    - `async def wait_exit(self) -> int`, which gives the exit code
    - `async def stop(self) -> None`, which is idempotent
    - `def lines(self) -> AsyncIterator[str]`, the stdout lines
  - `class ServiceManager`:
    - `__init__(self, manager: RunManager, install_id: str)`
    - `async start(self, ctx: NodeContext, service: Service, *, exposed: list[Exposure]) -> dict[str, str]`. It registers the service, starts its proxies (Task 4), calls `ctx.hold()`, watches `lines()` for `TEAMAI-EVENT ` lines (each one goes to `scheduler.service_event(node_id, "events", json.loads(rest))`), and watches `wait_exit()`. An exit before a stop releases with `failed=True, error="the service exited with code N"`. It returns the addresses for the node's outputs.
    - `async stop(self, run_id: str, node_id: str, reason: str) -> None`. It stops the service and its proxies, emits `service_stopped`, and releases the hold.
    - `async on_run_finished(self, live, event) -> None`. It stops all of the run's services.
    - `async close(self) -> None`. It stops every service.
    - `async sweep(self) -> None`. It removes containers labelled `teamai.install=<install_id>` via `podman_argv(["rm", "-f", "--filter", ...])`, and logs any errors without raising.
    - `def requests(self, run_id: str, node_id: str) -> int`, the proxy count.

- [ ] **Step 1: Write the failing tests** with a fake `Service` (an asyncio queue for lines and a future for exit).
  - `test_an_event_line_reaches_the_scheduler_as_a_service_event`
  - `test_a_crash_after_start_fails_the_node_and_leaves_nothing_running` (Review Focus 2). This test asserts `stop()` was awaited.
  - `test_the_run_ending_stops_its_services`
  - `test_stop_of_one_service_keeps_the_run_live_while_another_serves`
  - `test_sweep_removes_this_installs_containers_only`, with a faked subprocess that records argv and asserts the label filter (Review Focus 5).

- [ ] **Step 2: Run them.** Run `scripts/test.sh tests/serving/test_manager.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement**, following `PodManager`'s structure for the pieces it shares: wiring, shutdown and sweep.

- [ ] **Step 4: Run** `scripts/test.sh tests/serving tests/engine -q`. Expected: PASS.

- [ ] **Step 5: Commit.** Message: `feat(serving): a manager that owns services, ends them with their run, and reaps leftovers`.

### Task 4: The reach proxy

**Files:**
- Create: `backend/app/serving/proxy.py`
- Test: `backend/tests/serving/test_proxy.py`

**Interfaces:**
- Produces:
  - `@dataclass class Exposure: port: int; reach: Literal["machine", "home"]; target: int`. `port` is the outside port and `target` the service's loopback port.
  - `def bind_hosts(reach: str, addresses: list[str]) -> list[str]`. `machine` gives `["127.0.0.1"]`. `home` gives `127.0.0.1` plus every private IPv4 address in `addresses` (10/8, 172.16/12, 192.168/16). It never returns `0.0.0.0` or a public address.
  - `class ReachProxy`:
    - `__init__(self, exposure: Exposure, hosts: list[str], on_connection: Callable[[], None])`
    - `async start()`. It raises `OSError` with the message `port N is already in use on this machine` when a bind fails (Review Focus 3).
    - `async stop()`
    - `count: int`

- [ ] **Step 1: Write the failing tests** against a local asyncio echo server.
  - `test_bytes_pass_through_both_ways_and_each_connection_is_counted`
  - `test_bind_hosts_never_opens_a_public_or_wildcard_address`. Input `["127.0.0.1", "192.168.1.5", "203.0.113.7"]` with `home` gives `["127.0.0.1", "192.168.1.5"]`.
  - `test_a_taken_port_fails_with_its_number`

- [ ] **Step 2: Run them.** Run `scripts/test.sh tests/serving/test_proxy.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement** with `asyncio.start_server` on each host, piping bytes with two copy tasks per connection.

- [ ] **Step 4: Run them.** Expected: PASS.

- [ ] **Step 5: Commit.** Message: `feat(serving): a proxy that opens an approved port only as far as approved`.

### Task 5: The sandbox takes inbound ports and runs without a time limit

**Files:**
- Modify: `backend/app/sandbox/command.py` (`build_command`), `backend/app/sandbox/systemd.py` (`spawn`), `backend/app/sandbox/core.py` (the protocol)
- Test: `backend/tests/sandbox/test_command.py` (extend the existing file)

**Interfaces:**
- Produces: `spawn(..., timeout_s: float | None, inbound_ports: list[int] | None = None)`.
  - With `timeout_s=None`, `RuntimeMaxSec` is left out.
  - With `inbound_ports`, pasta runs with `-t <p1,p2>` (forwarded from the host's loopback only), even when `network` is False.
  - When `network` is False, the block script adds an nft output rule that drops every new outbound connection (`ct state established,related accept`, then drop).

- [ ] **Step 1: Write the failing tests** on `build_command`'s argv.
  - `test_inbound_ports_forward_into_the_sandbox_and_nothing_else_is_reachable`. It asserts `-t 8501` and `-u none`, and that without network the nft script contains the drop of new outbound connections.
  - `test_no_timeout_leaves_out_runtime_max`.

- [ ] **Step 2: Run them.** Run `scripts/test.sh tests/sandbox -q`. Expected: FAIL.

- [ ] **Step 3: Implement.** pasta's `-t` forwards to the namespace. Bind it to loopback with pasta's address form (`-t 127.0.0.1/8501`), so only the harness proxy can reach it.

- [ ] **Step 4: Run** `scripts/test.sh tests/sandbox tests/nodes -q`. Expected: PASS, and code nodes are unchanged.

- [ ] **Step 5: Commit.** Message: `feat(sandbox): inbound loopback ports and no time limit, for services`.

### Task 6: The App node

**Files:**
- Create: `backend/app/nodes/builtin/app_service.py`
- Modify: `backend/app/nodes/builtin/__init__.py` (register it)
- Test: `backend/tests/nodes/test_app_service.py`

**Interfaces:**
- Consumes: `ServiceManager.start`, `Exposure`, and `spawn(..., timeout_s=None, inbound_ports=...)`.
- Produces: node type `app_service`, titled "App".
  - **Config** (`AppConfig`):
    - `program: str`, an absolute path;
    - `args: list[str] = []`, `env: dict[str, str] = {}`;
    - `port: int`, where it listens inside;
    - `expose: list[{port:int, reach:"machine"|"home"}] = []`;
    - `network: bool = False`, `lan: bool = False`;
    - `limits` as in python_code;
    - `start_timeout_s: int = 60`;
    - `mounts: list[str] = []`, absolute host directories the program needs read-only, such as its own install dir.
  - **Ports:** Storage inputs as python_code declares them. Outputs: `address` (text, `http://127.0.0.1:<loopback port>`) and `events` (any).
  - `effect()` returns `"write"`. `code_texts()` gives one JSON text holding every config field (sorted keys).
  - `problems()` refuses:
    - a relative program path;
    - two `expose` entries with one port, or an exposed port below 1024;
    - `lan` without `network`.

- [ ] **Step 1: Write the failing tests.**
  - Unit: `code_texts` changes when any field changes; `problems()` covers each refusal.
  - Run-level, using a tiny Python HTTP server script as the program, launched in the real sandbox and marked to skip when the sandbox is unavailable, as the existing sandbox tests do:
    - `test_an_app_serves_its_port_and_the_run_is_serving`
    - `test_an_app_that_never_listens_fails_within_its_timeout_and_is_killed` (Review Focus 1, `start_timeout_s=2`)
    - `test_an_event_line_starts_a_downstream_round`

- [ ] **Step 2: Run them.** Run `scripts/test.sh tests/nodes/test_app_service.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement.**
  - `run` spawns through the sandbox (mounts read-only, Storage mounts as python_code does) and polls `127.0.0.1:<loopback port>` until it accepts or `start_timeout_s` passes. On a timeout it kills the process and raises `NodeError("the app did not listen on port N within S s")`.
  - It then calls `ctx.services.start` and returns `{"address": ..., "events": None}`.
  - The loopback port comes from `server_proc.free_port()`.

- [ ] **Step 4: Run** `scripts/test.sh tests/nodes tests/serving -q`. Expected: PASS.

- [ ] **Step 5: Commit.** Message: `feat(nodes): an App node that serves an installed program from the sandbox`.

### Task 7: The Docker node

**Files:**
- Create: `backend/app/nodes/builtin/docker_service.py`
- Modify: `backend/app/nodes/builtin/__init__.py`
- Test: `backend/tests/nodes/test_docker_service.py`

**Interfaces:**
- Consumes: `ContainerSpec`, `run_args`, `podman_argv`, `podman_problem` (Task 1), and `ServiceManager.start` (Task 3).
- Produces: node type `docker_service`, titled "Docker".
  - **Config:** `image` (with digest), `command: list[str] = []`, `env: dict[str, str] = {}`, `ports: list[int]`, `expose: list[{port, reach}] = []` (each entry names one of `ports` through a `container_port` field), `network: bool = False`, `memory_mb: int = 1024`, `cpus: float = 1.0`, `start_timeout_s: int = 120`.
  - **Outputs:** `address` (the first port's loopback address), `addresses` (json, port → address) and `events`.
  - `effect()` is `"write"`. `code_texts()` gives one JSON text of every field.
  - `problems()` refuses:
    - an image without `@sha256:` and a 64-hex digest;
    - an expose entry whose port is not in `ports`;
    - a duplicated outside port;
    - Podman not set up (from a cached `podman_problem()` result).

- [ ] **Step 1: Write the failing tests.**
  - Unit: `problems()` for each refusal.
  - With a faked podman subprocess that records argv and simulates `run -d` returning an id, and a container that never listens:
    - `test_a_container_that_never_listens_is_removed_and_the_node_fails` (Review Focus 1)
    - `test_stopping_the_run_while_the_container_starts_removes_it` (Review Focus 4)
  - A real-Podman test, skipped unless `podman_problem()` is None: `test_a_real_container_serves_through_its_loopback_port`, using a tiny image the test pulls by digest.

- [ ] **Step 2: Run them.** Run `scripts/test.sh tests/nodes/test_docker_service.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement.**
  - The container name is `teamai-<install>-<run>-<node>`, cut to 63 characters.
  - `pull` runs first when the image is missing. The pull is the harness's own network use, not the container's.
  - `lines()` is `podman logs -f`, and `stop()` is `podman rm -f`.
  - The wait for listening works as in Task 6.

- [ ] **Step 4: Run** `scripts/test.sh tests/nodes tests/serving -q`. Expected: PASS.

- [ ] **Step 5: Commit.** Message: `feat(nodes): a Docker node that serves a container under rootless Podman`.

### Task 8: Serving-run rules in the API

**Files:**
- Modify: `backend/app/api/runs.py`. Make `start_run` refuse while a run of the workflow is serving, and add `POST /api/runs/{run_id}/services/{node_id}/stop` (`require_write`, Operator stop gives the reason "stopped by the Operator").
- Modify: `backend/app/library/proposals.py`, `backend/app/api/proposals.py`, `backend/app/operator/mcp_server.py`. Add the proposal kind `service_stop`: `{run_id, node_id, minutes: int (1..10080), why}`. The page reads `wants to stop <node title> in <minutes> min. Why: ...`, and approving sets a timer in the `ServiceManager` that calls `stop(..., "timed stop")`. Add the MCP tool `propose_service_stop`.
- Test: `backend/tests/api/test_serving_api.py`, `backend/tests/library/test_service_stop_proposals.py`

**Interfaces:**
- Consumes: `ServiceManager.stop` and `ServiceManager.requests`.
- Produces:
  - `ServiceManager.stop_at(run_id, node_id, delay_s: float) -> None`.
  - `GET /api/runs/{run_id}` includes `services: [{node_id, addresses, requests, exposed}]` while the run is live.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_second_run_is_refused_while_one_serves`: expects 409 with `a run of this workflow is serving: stop it first`.
  - `test_stopping_the_last_service_ends_the_run`.
  - `test_a_timed_stop_proposal_stops_the_service_after_approval`, with a fake clock or a tiny delay.
  - `test_the_operator_tool_posts_a_service_stop_proposal`.

- [ ] **Step 2: Run them.** Run `scripts/test.sh tests/api/test_serving_api.py tests/library/test_service_stop_proposals.py -q`. Expected: FAIL.

- [ ] **Step 3: Implement.** The service manager keeps its timers and cancels them when the service stops.

- [ ] **Step 4: Run** `scripts/test.sh tests/api tests/library tests/operator -q`. Expected: PASS.

- [ ] **Step 5: Commit.** Message: `feat(serving): one serving run per workflow, Stop service, and timed stops by proposal`.

### Task 9: The canvas shows serving

**Files:**
- Modify:
  - `frontend/src/types.ts`: `RunStatus` gets `'serving'`, the new events, and `services` on the run.
  - `frontend/src/store/run.ts`: `LIVE_STATUSES` gets `'serving'`, and `NodeRunStatus` gets `'serving'`.
  - Reducer cases: `service_started` sets the node to `serving` with its addresses; `service_stopped` sets it to `done`; `service_event` counts.
  - `settle()` treats `serving` like `running`.
  - `frontend/src/components/nodes/NodeNotices.tsx`: a serving node shows `serving · <address>` and `<n> requests`, plus a `Stop service` button that calls `api.stopService(runId, nodeId)`.
  - `frontend/src/api/client.ts`: `stopService`.
  - `frontend/src/theme.css`: a `node-serving` and `pill-serving` look, a steady outline with no pulse.
  - `frontend/src/components/TopBar.tsx`: the chip reads `serving`.
- Test: `frontend/src/test/serving.test.tsx`

- [ ] **Step 1: Write the failing tests.**
  - `a service_started event shows the address and a Stop service button`
  - `Stop service calls the API with the run and node`
  - `the top bar shows the run as serving and keeps Stop enabled`
  - `a run_finished event takes the node out of serving`

- [ ] **Step 2: Run them.** Run `scripts/test-web.sh src/test/serving.test.tsx`. Expected: FAIL.

- [ ] **Step 3: Implement** as listed in Files.

- [ ] **Step 4: Run** `scripts/test-web.sh`, then `npm run build` in `frontend/`. Expected: all pass, and the build succeeds.

- [ ] **Step 5: Commit.** Message: `feat(canvas): serving runs and service nodes show their address, requests and a Stop button`.

### Task 10: Docs and spec corrections

**Files:**
- Modify:
  - `docs/superpowers/specs/2026-11-20-box-agents-services-skills-design.md`. Apply rulings 1–4. Replace "as the Operator's OS user" for the App node with "as code nodes run". Replace "waits behind a serving run" with the refusal. Record that the Docker node has no Storage mounts in Part 1, and that container network on includes the home network.
  - `docs/guide/node-library.md`: a "Service nodes" section covering the two nodes, `TEAMAI-EVENT` lines, reach, Stop service, timed stops, and the setup command `sudo scripts/setup-operator-user.sh --podman`.
  - `.claude/skills/operator/SKILL.md`: a short "Services" paragraph covering serving runs, `propose_service_stop`, and that each start asks the owner.
  - `docs/superpowers/followups.md`: Storage mounts for the Docker node, and container lan blocking.
- Test: none. These are docs only. Run `scripts/test.sh tests/operator -q`, because the skill text is checked by tests there. Expected: PASS.

- [ ] **Step 1: Make the edits.**
- [ ] **Step 2: Run the check above.**
- [ ] **Step 3: Commit.** Message: `docs: service nodes, serving runs and the Part 1 spec corrections`.

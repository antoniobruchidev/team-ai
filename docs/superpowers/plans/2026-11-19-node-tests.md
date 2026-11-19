# Node Tests Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Operator runs a node on its own (draft code or an approved version) with inputs and expected outputs, sees the real result, and can only propose code that passed such a test; the owner approves the change from the test's results.

**Architecture:** A test is a one-node run through the existing `RunManager` (so budget, ceiling, pod cleanup and run history work unchanged), seeded with the Operator's inputs and flagged `kind="test"`. Draft code runs as a `DraftNodeType` (a `LibraryNodeType` over an unpublished spec) whose sandbox has **no network at all**; its only way out is a TeamAI-run HTTPS CONNECT proxy, reached over a unix socket, that allows only the sites of the services the draft declares. Paid or keyed tests wait for an owner decision (a new escalation kind `test`) before they run.

**Tech Stack:** Python 3.13, FastAPI, asyncio, aiosqlite (`RunStore`), pydantic v2, bwrap/systemd-run/pasta sandbox; React + TypeScript + Vitest.

**Spec:** `docs/superpowers/specs/2026-11-19-node-registry-design.md`, section "Piece 2: tests" (and Goals / Anti-goals).

## Global Constraints

- Tests only through `scripts/test.sh` (backend) and `scripts/test-web.sh` (frontend); never bare `pytest`/`vitest`. Type check with `npx tsc -b` in `frontend/`.
- Ports: backend 7440, Vite 7441. 7440 and 7441 stay refused to node code (`REFUSED_HOST_PORTS`).
- Draft code runs in the same sandbox, limits and view as approved nodes; it never reaches the repo, the owner's files, the keys, this machine or the home network.
- Draft code gets no secrets and no service keys unless the owner approved that test run.
- A test where nothing is paid (no declared service with a price above 0, no RunPod service) and nothing needs a key or secret runs without asking; any paid or keyed test needs the owner's approval first, covering that one run.
- Draft tests get `lan` or `host_ports` only when the owner approves that test, after seeing its code and what it asks for; drafts that do not ask stay sites-only. *(Owner's decision, 2026-11-19.)* Approved versions keep what their approved spec grants.
- A test gets network only to the allowed sites of the services it declares; a draft with `network` but no service with sites gets none. Package installs for a draft reach PyPI only (`pypi.org`, `files.pythonhosted.org`).
- A paid test counts against the workflow's budget and ceiling, shows in its run history as a test, and its pods are stopped however it ends.
- A `node` proposal must carry a passing test run on exactly the proposed spec; without one it cannot be submitted.
- No test is needed for `limits`, `registry` or `sites` proposals. `code` proposals (canvas code nodes) are unchanged in this piece (see Rulings).
- Repo is public: no hosts, IPs, emails, secrets, local paths or pod ids in commits or fixtures beyond example domains (`example.com`, `example.org`).
- One new backend dependency only: `jsonschema>=4.18` (Task 4), added to `backend/pyproject.toml` and installed into the backend's virtualenv with its own pip.
- Commit after every task with the message the task gives, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Rulings made while planning (the owner should check these)

- **Hosts-only enforcement:** draft sandboxes run with `--unshare-net`; a unix-socket CONNECT proxy in the backend is the only exit. Only `CONNECT host:443` is accepted; plain-HTTP proxying is refused. Cost if wrong: an http-only service cannot be tested until plain HTTP is added.
- **Approved versions in tests** run with their approved network grant (as in a workflow run), not hosts-only, so a test behaves like the run it predicts. Paid/keyed approval still applies to them.
- **Write-effect drafts** go through the existing write gate during a test, exactly as in a run.
- **Telegram** keeps Approve/Reject on node proposals; the message carries the test's match line (`Test #N passed: 3/3 outputs as expected`). The full record (inputs, expected, actual, match) is on the canvas/phone proposal page, where approving is the normal path.
- **`code` proposals** (code typed into a canvas node) need no test in this piece; they do not publish to the library. Revisit with master nodes.
- **Retention:** a test record is kept 30 days, and longer while a pending proposal refers to it; pruned at startup.
- **What a test reached** is recorded only for drafts (they go through the proxy). An approved version's test shows `not recorded: approved network`.
- **Caps:** at most 3 tests per workflow running or waiting for approval at once; test inputs at most 256 KB as JSON; stored actual outputs clipped to 256 KB as JSON (matching runs on the full values first); log tail of 200 lines.

## Review Focus

1. Draft code that ignores `HTTPS_PROXY` and opens a socket itself → it has no network namespace route and fails; it must never fall back to the internet. (Task 3 test `test_draft_without_proxy_env_has_no_network` pins the sandbox argv.)
2. An allowed site whose DNS answers a private, loopback, link-local or this machine's address → the proxy refuses it (DNS rebinding to the home network). (Task 2 test `test_allowed_host_resolving_to_private_address_is_refused`.)
3. The Operator proposes a spec that differs from the tested one by anything (one character of code, a package pin, `network`) → the proposal is refused naming the test. (Task 7 test `test_proposal_with_a_test_of_other_code_is_refused`.)
4. A paid test the owner never answers, or rejects → it never runs and costs nothing; a later approval tap on a rejected one does nothing. (Task 5 tests `test_rejected_test_never_runs` and `test_stale_decision_is_ignored`.)
5. A test whose node crashes, times out or is stopped by the budget → the record ends `error` with the reason, the pods are stopped, the Operator is woken once. (Task 5 test `test_node_failure_ends_the_test_as_error`.)

---

### Task 1: Allowed sites on services

**Files:**
- Modify: `backend/app/services/catalog.py` (ServiceFields)
- Create: `backend/app/services/sites.py`
- Modify: `frontend/src/types.ts` (ServiceFields), `frontend/src/components/settings/ServicesTab.tsx`, `frontend/src/components/ServiceDetails.tsx`
- Test: `backend/tests/services/test_sites.py`, `frontend/src/test/ServicesTab.test.tsx`

**Interfaces:**
- Produces: `ServiceFields.sites: list[str] = []`; `sites.site_problem(pattern: str) -> str | None`; `sites.host_allowed(host: str, patterns: Iterable[str]) -> bool`; `sites.PYPI_SITES = ("pypi.org", "files.pythonhosted.org")`; `ServiceCatalog.sites_of(service_ids: Iterable[str]) -> list[str]` (sorted, unique, unknown ids skipped).

A pattern is a lower-case DNS name (`huggingface.co`) or `*.` plus one (`*.proxy.runpod.net`). `*.x` matches any name ending in `.x` with at least one more label, never `x` itself. No IPs, ports, paths, schemes, upper case, or a bare `*`. At most 50 sites per service, each at most 253 characters.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("p", ["huggingface.co", "*.proxy.runpod.net", "a-b.example.org"])
def test_good_patterns(p): assert site_problem(p) is None

@pytest.mark.parametrize("p", ["*", "*.com.", "10.0.0.1", "[::1]", "example.com:443", "https://example.com",
                               "Example.com", "a..b", "*.*.example.com", "example.com/x", ""])
def test_bad_patterns(p): assert site_problem(p) is not None

def test_wildcard_matches_subdomains_not_apex():
    assert host_allowed("abc-8188.proxy.runpod.net", ["*.proxy.runpod.net"])
    assert not host_allowed("proxy.runpod.net", ["*.proxy.runpod.net"])
    assert not host_allowed("evilproxy.runpod.net", ["*.proxy.runpod.net"])
    assert host_allowed("HuggingFace.co.", ["huggingface.co"])  # case and a trailing dot are normalised

def test_service_fields_validate_sites():
    with pytest.raises(ValidationError): ServiceFields(charge="hour", sites=["10.0.0.1"])
    with pytest.raises(ValidationError): ServiceFields(charge="hour", sites=["a.example.com"] * 2)  # unique
    assert ServiceFields(charge="hour", price=0, sites=["example.com"]).sites == ["example.com"]

def test_catalog_sites_of(tmp_path): ...  # two services, overlapping sites → one sorted list; unknown id skipped

def test_sites_round_trip_through_the_store(tmp_path): ...  # put_service with sites, reload, catalog shows them
```

- [ ] **Step 2: Run them, expect failures** — `scripts/test.sh tests/services/test_sites.py` → FAIL, `ImportError: app.services.sites`.
- [ ] **Step 3: Implement** `sites.py`, the `sites` field with a validator calling `site_problem` (uniqueness, max 50), and `ServiceCatalog.sites_of`. Settings → Services shows a **Sites** field per service (one per line, shown under the price), saved with the service; the settings API already validates through `ServiceFields`. `ServiceDetails` lists the sites.
- [ ] **Step 4: Frontend test** `ServicesTab.test.tsx`: `edits a service's sites and saves them one per line` (types two lines, saves, asserts the PUT body has `sites: ["a.example.com", "*.b.example.org"]`).
- [ ] **Step 5: Run** `scripts/test.sh tests/services` and `scripts/test-web.sh src/test/ServicesTab.test.tsx` → PASS.
- [ ] **Step 6: Commit** `feat(services): services carry the sites a test may reach`

### Task 2: The hosts-only proxy

**Files:**
- Create: `backend/app/sandbox/hostproxy.py`
- Test: `backend/tests/sandbox/test_hostproxy.py`

**Interfaces:**
- Consumes: `sites.host_allowed`; `command.LAN_V4`, `command.LAN_V6`.
- Produces:
  ```python
  class HostProxy:
      def __init__(self, sites: list[str], *, blocked: Callable[[], Awaitable[list[str]]],
                   resolve: Callable[[str], Awaitable[list[str]]] = default_resolve,
                   connect: Callable[[str, int], Awaitable[tuple[StreamReader, StreamWriter]]] = default_connect,
                   log: Callable[[str], None] = lambda m: None) -> None
      def reached(self) -> list[dict]   # [{"host", "connections", "bytes_up", "bytes_down"}], sorted by host;
                                        # refused attempts count too, as {"host", "refused": n}
      async def start(self, folder: Path) -> Path   # binds folder/"proxy.sock" (0600 dir), returns it
      async def close(self) -> None                  # stops listening and cuts every open tunnel
  PROXY_PORT = 3128          # the loopback port code inside the sandbox talks to
  SOCKET_INSIDE = "/run/teamai-proxy/proxy.sock"
  ```

Protocol: one request line `CONNECT host:443 HTTP/1.1` plus headers up to a blank line (head at most 8 KB, 10 s to arrive). Refusals answer `HTTP/1.1 403 Forbidden` with a one-line reason and close; a malformed head answers `400`. Allowed: port 443, `host_allowed(host, sites)`, and **every** resolved address outside `LAN_V4`/`LAN_V6`, loopback (`127.0.0.0/8`, `::1`), `0.0.0.0/8`, multicast and the addresses `blocked()` returns (this machine's own). It connects to the first resolved address that passes (never re-resolving), answers `HTTP/1.1 200 Connection established`, then relays both ways until either side closes. Each refusal and each tunnel opened is passed to `log` as one line naming the host (never data).

- [ ] **Step 1: Write the failing tests** (in-process: start the proxy on `tmp_path`, talk to it with `asyncio.open_unix_connection`, inject `resolve` and `connect`; `connect` returns a local echo server's streams):

```python
async def test_allowed_host_tunnels_bytes(tmp_path): ...        # 200, then b"ping" echoes back
async def test_host_not_in_sites_is_refused(tmp_path): ...       # 403, connect never called
async def test_port_other_than_443_is_refused(tmp_path): ...     # CONNECT example.com:80 → 403
async def test_plain_http_request_is_refused(tmp_path): ...      # "GET http://example.com/ HTTP/1.1" → 403
async def test_allowed_host_resolving_to_private_address_is_refused(tmp_path): ...  # 192.168.1.5 → 403
async def test_allowed_host_resolving_to_this_machine_is_refused(tmp_path): ...     # blocked() returns it → 403
async def test_any_bad_address_refuses_the_host(tmp_path): ...    # ["93.184.215.14", "10.0.0.1"] → 403
async def test_malformed_head_is_a_400(tmp_path): ...             # b"\x00garbage\r\n\r\n"
async def test_close_cuts_open_tunnels(tmp_path): ...             # open tunnel, close(), reader gets EOF
async def test_socket_folder_is_private(tmp_path): ...            # stat mode of the folder is 0o700
async def test_reached_counts_connections_bytes_and_refusals(tmp_path): ...  # two tunnels to one host, one refused host
```

- [ ] **Step 2: Run** `scripts/test.sh tests/sandbox/test_hostproxy.py` → FAIL, module missing.
- [ ] **Step 3: Implement** with `asyncio.start_unix_server`; `default_resolve` uses `loop.getaddrinfo(host, 443, type=SOCK_STREAM)`; addresses checked with `ipaddress`.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(sandbox): a proxy that lets a test reach only its services' sites`

### Task 3: Hosts-only runs in the sandbox

**Files:**
- Modify: `backend/app/nodes/subprocess_runner.py` (`run_python`, `BOOTSTRAP`)
- Modify: `backend/app/library/envs.py` (`ensure`, `_sandboxed`)
- Test: `backend/tests/nodes/test_hosts_only.py`, `backend/tests/library/test_envs.py`

**Interfaces:**
- Consumes: `HostProxy`, `PROXY_PORT`, `SOCKET_INSIDE`, `PYPI_SITES`.
- Produces: `run_python(..., hosts: list[str] | None = None, blocked: Callable[[], Awaitable[list[str]]] | None = None, on_reach: Callable[[list[dict]], None] | None = None)` (called once with `HostProxy.reached()` before the proxy closes, also when the run fails); `LibraryEnvs.ensure(packages, *, hosts: list[str] | None = None) -> str`.

With `hosts` given (even `[]`): `network`, `lan` and `host_ports` must be false/empty (`ValueError` otherwise); the sandbox is spawned with `network=False`; a `HostProxy(hosts)` is started in a fresh `tempfile.mkdtemp()` folder and closed in `finally`; that folder is mounted read-only at `/run/teamai-proxy`; env gains `TEAMAI_PROXY_SOCKET=/run/teamai-proxy/proxy.sock`, `HTTPS_PROXY`/`https_proxy`/`HTTP_PROXY`/`http_proxy` = `http://127.0.0.1:3128`, `NO_PROXY=""`. `BOOTSTRAP`, when `TEAMAI_PROXY_SOCKET` is set, starts a daemon thread before the user code that listens on `127.0.0.1:3128` and pipes each connection to the unix socket. With `hosts=[]` the proxy is not started and nothing is mounted (no network at all). `ensure(packages, hosts=...)` runs pip the same way (pip honours `HTTPS_PROXY`).

- [ ] **Step 1: Write the failing tests** (a recording fake sandbox captures `spawn` kwargs; the forwarder is tested by running `BOOTSTRAP`'s forwarder part in a plain subprocess against a unix echo server):

```python
async def test_hosts_spawn_without_network_and_with_the_proxy_mount(): ...
    # spawn got network=False, a Mount(inside="/run/teamai-proxy", writable=False), env has the proxy vars
async def test_draft_without_proxy_env_has_no_network(): ...   # hosts=[] → network=False, no mount, no proxy vars
async def test_hosts_with_lan_or_host_ports_is_a_value_error(): ...
async def test_the_proxy_is_closed_when_the_run_ends(): ...    # also when the child fails; on_reach got the list first
def test_bootstrap_forwarder_pipes_loopback_to_the_socket(tmp_path): ...
async def test_ensure_with_hosts_runs_pip_through_the_proxy(tmp_path): ...  # in test_envs.py, fake run records env
```

- [ ] **Step 2: Run** `scripts/test.sh tests/nodes/test_hosts_only.py tests/library/test_envs.py` → the new ones FAIL.
- [ ] **Step 3: Implement.** `blocked` defaults to the sandbox's `host_addresses` when it has one, else an empty list.
- [ ] **Step 4: Run** → PASS; also `scripts/test.sh tests/nodes tests/library` → PASS.
- [ ] **Step 5: Commit** `feat(sandbox): hosts-only runs reach the internet only through the proxy`

### Task 4: Test records and matching

**Files:**
- Create: `backend/app/library/node_tests.py`
- Modify: `backend/app/store/runs.py` (table `node_tests`, column `runs.kind`, methods)
- Test: `backend/tests/library/test_node_tests.py`, `backend/tests/store/test_node_tests_store.py`

**Interfaces:**
- Produces:
  ```python
  class Expectation(BaseModel):            # exactly one of these is set
      equals: Any = None; contains: str | None = None; matches: str | None = None; present: bool | None = None
      schema_: dict | None = Field(None, alias="schema")   # a JSON Schema the actual value must satisfy
  class TestTarget(BaseModel):              # exactly one of spec / library
      spec: LibrarySpec | None = None
      library: LibraryRef | None = None     # {name: str, version: int}
  class TestRequest(BaseModel):
      target: TestTarget; inputs: dict[str, Any] = {}; expected: dict[str, Expectation] (min 1); config: dict = {}
      sites: list[str] | None = None        # the sites the Operator expects it to reach (patterns as in Task 1)
  def check_reached(sites: list[str] | None, reached: list[dict]) -> OutputCheck | None
      # None when sites is None; else a check named "(sites)" that fails when a host reached, or refused,
      # matches none of the patterns; its note names those hosts
  class OutputCheck(BaseModel): output: str; expected: Expectation; actual: Any; ok: bool; note: str = ""
  def evaluate(expected: dict[str, Expectation], actual: dict[str, Any]) -> list[OutputCheck]
  def spec_hash(spec: LibrarySpec) -> str    # sha256 of json.dumps(spec.model_dump(mode="json"), sort_keys=True)
  TEST_STATUSES = ("waiting", "rejected", "running", "passed", "failed", "error")
  ```
  RunStore: `test_add(slug, body: dict, spec_hash: str | None, status: str) -> int`, `test_get(id) -> dict | None`, `test_list(slug, limit=20) -> list[dict]`, `test_update(id, **fields)`, `test_prune(before: float, keep: set[int]) -> int`, `test_open_count(slug) -> int` (waiting + running). Row keys: `id, workflow_slug, body, spec_hash, status, run_id, outputs, checks, reached, log, error, cost, created, decided_at, via, finished_at`. `create_run(workflow, parent_run_id=None, kind="run")`; `RunRecord.kind: str = "run"`; `list_runs` returns it.

`equals` compares with `==` after a JSON round trip; `contains` needs a `str` actual; `matches` is `re.fullmatch` with the pattern compiled up front (a bad pattern is a validation error) and the actual a `str`; `present` only checks the output exists and is not `None`. `schema` is checked with `jsonschema.Draft202012Validator`: the schema itself is checked with `check_schema` at validation (a bad schema is a validation error), at most 64 KB as JSON, and no `$ref` to anything outside the schema (a remote `$ref` is a validation error); a failing value's note is the first error's message and path, at most 300 characters. A missing output fails with note `no such output`. Inputs must name the node's inputs (checked in Task 5); `expected` keys must be outputs.

- [ ] **Step 1: Write the failing tests**

```python
def test_equals_contains_matches_present(): ...    # one ok and one failing case for each
def test_missing_output_fails_with_a_note(): ...
def test_expectation_needs_exactly_one_rule(): ...  # {} and {equals:1, contains:"x"} are ValidationErrors
def test_bad_regex_is_a_validation_error(): ...
def test_schema_rule_checks_shape(): ...           # list of {id, name} passes; a missing name fails, note names the path
def test_bad_or_remote_schema_is_a_validation_error(): ...  # {"type": 5}; {"$ref": "https://example.com/s.json"}
def test_check_reached_flags_unexpected_hosts(): ...  # sites ["*.example.com"], reached example.org → fails, note names it
def test_spec_hash_changes_with_any_field(): ...    # code, packages, network each change it; key order doesn't
def test_target_needs_spec_or_library(): ...
async def test_store_round_trip_and_open_count(tmp_path): ...
async def test_prune_keeps_referenced_and_recent(tmp_path): ...
async def test_runs_have_a_kind(tmp_path): ...      # default "run", create_run(kind="test") → "test"; old db migrates
```

- [ ] **Step 2: Run** `scripts/test.sh tests/library/test_node_tests.py tests/store/test_node_tests_store.py` → FAIL.
- [ ] **Step 3: Implement**; add `jsonschema>=4.18` to `backend/pyproject.toml` and install it with `/media/dev/team-ai/backend/.venv/bin/pip install 'jsonschema>=4.18'` (worktrees link that virtualenv); store `reached` as a JSON column of `node_tests`; migrate `runs.kind` with `ALTER TABLE runs ADD COLUMN kind TEXT NOT NULL DEFAULT 'run'` in the existing migration block.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(library): test records, expected outputs and how they match`

### Task 5: Running tests

**Files:**
- Create: `backend/app/library/tester.py`
- Modify: `backend/app/library/node.py` (`DraftNodeType`), `backend/app/engine/runner.py` (`start`), `backend/app/operator/escalation.py` (kind `test`), `backend/app/operator/wake.py` (port `TEST_END`), `backend/app/main.py` (wiring, `on_decision`)
- Test: `backend/tests/library/test_tester.py`

**Interfaces:**
- Consumes: Tasks 1–4.
- Produces:
  ```python
  class DraftNodeType(LibraryNodeType):
      def __init__(self, spec: LibrarySpec, test_id: int, envs, secrets, services, *, keys: bool) -> None
      # name = f"draft:{test_id}"; keys=False → no secret or service key reaches it;
      # network → hosts = services.sites_of(spec.services) via run_python(hosts=...); lan/host_ports only
      # with grants=True (the owner approved the test): then the approved-node network path, reached None
  RunManager.start(workflow, *, ..., inputs: dict[str, dict] | None = None,
                   types: dict[str, NodeType] | None = None, kind: str = "run") -> RunRecord
      # inputs seeds those nodes and runs only them (only_node=True); types overlays the registry for this run
  class Tester:
      def __init__(self, run_store, manager, registry, library_store, envs, secrets, services, escalations, wake,
                   clock=time.time) -> None
      async def submit(self, slug: str, request: TestRequest) -> dict     # {"id", "status": "running"|"waiting"}
      def approval_needed(self, spec: LibrarySpec) -> dict | None         # {"keys": [...], "services": [...]} or None
      async def decide(self, id: int, approved: bool, via: str) -> bool   # False when not waiting (stale)
      async def get(self, id: int) -> dict
      async def prune(self) -> int
  class TestError(ValueError)                                             # refusals, shown to the Operator
  TEST_END = "test"                                                       # wake port
  ```

`submit`: refuses (TestError) a workflow with 3 open tests, inputs over 256 KB, input names the node lacks, expected names that are not outputs, a library ref that does not exist. A draft spec asking for `lan` or `host_ports` waits for the owner like a keyed test (the page names `Home network` and/or `This machine's ports: …`, never clipped); approved, it runs with exactly those grants on the approved-node network path, its `reached` is null and its `granted` field records them (amended by the owner's decision of 2026-11-19). `approval_needed` is non-None when the spec has secrets, or any declared service has a key, a price above 0, or a RunPod provider. Without approval needed the run starts at once; otherwise the record is `waiting` and an escalation `kind="test", ref=id` opens with: node title, keys (names only), each service with its price text and its sites, and `Budget and ceiling of <slug> apply.` Approving starts the run with `keys=True`; rejecting sets `rejected` and wakes the Operator.

The run: a one-node `Workflow` with the workflow's slug and settings, node id `test`, type `draft:<id>` or the library type key, config from the request; `manager.start(..., inputs={"test": inputs}, types={...}, kind="test")`. The tester subscribes to the run, waits for it to end, then reads the node's outputs (`run_store` node io, blobs dereferenced) and log events (last 200 lines), collects what the draft reached (`DraftNodeType` passes `on_reach` to `run_python` and keeps the list for the tester), sets `passed`/`failed` from `evaluate` plus `check_reached` (a failing `(sites)` check fails the test), or `error` with the run's error or stop reason when the node did not finish; stores the run's cost; wakes the Operator with `wake.enqueue(slug, run_id, TEST_END, None, {"test_id", "status"}, mode)`. A test run has no operator node, so the run-end wake does not fire for it.

- [ ] **Step 1: Write the failing tests** (real `RunManager` and `RunStore` on `tmp_path`, a fake sandbox that runs the code with the host Python as the existing library-node tests do):

```python
async def test_free_draft_runs_at_once_and_passes(tmp_path): ...       # outputs match → passed, run kind "test"
async def test_free_draft_with_wrong_output_fails_with_checks(tmp_path): ...
async def test_keyed_draft_waits_for_approval(tmp_path): ...           # secrets=["TOKEN"] → waiting, escalation open
async def test_paid_service_waits_for_approval(tmp_path): ...          # service price 0.5 → waiting
async def test_approved_test_gets_its_keys(tmp_path): ...              # after decide(True) the code sees TOKEN
async def test_rejected_test_never_runs(tmp_path): ...                 # decide(False) → rejected, no run created
async def test_stale_decision_is_ignored(tmp_path): ...                # decide again → False, nothing changes
async def test_unapproved_draft_never_sees_a_key(tmp_path): ...        # free draft; service key set in store; env lacks it
async def test_draft_with_lan_is_refused(tmp_path): ...
async def test_draft_network_gets_only_its_sites(tmp_path): ...        # run_python got hosts=[sites of its services]
async def test_reached_is_recorded_and_unexpected_site_fails(tmp_path): ...  # fake on_reach reports example.org; sites ["example.com"] → failed
async def test_node_failure_ends_the_test_as_error(tmp_path): ...      # raise in code → error, Operator woken once
async def test_fourth_open_test_is_refused(tmp_path): ...
async def test_library_version_test_runs_the_approved_type(tmp_path): ...
async def test_test_runs_show_in_history_as_tests(tmp_path): ...
```

- [ ] **Step 2: Run** `scripts/test.sh tests/library/test_tester.py` → FAIL.
- [ ] **Step 3: Implement**; `main.py` builds `app.state.tester`, calls `prune()` at startup, and `on_decision` routes kind `test` to `tester.decide(ref, approved, "telegram")`. `DECISION_PREFIX["test"] = "tst"`.
- [ ] **Step 4: Run** `scripts/test.sh tests/library tests/engine tests/operator` → PASS.
- [ ] **Step 5: Commit** `feat(library): run a node on its own with expected outputs`

### Task 6: Test API and Operator tools

**Files:**
- Create: `backend/app/api/tests.py` (router included in `main.py`)
- Modify: `backend/app/operator/mcp_server.py`
- Test: `backend/tests/api/test_tests_api.py`, `backend/tests/operator/test_mcp_tests.py`

**Interfaces:**
- Consumes: `Tester`.
- Produces routes: `POST /api/workflows/{slug}/tests` (`require_write()`; an operator token only for its own slug) → 201 `{"id","status"}`, `TestError` → 400 with the message; `GET /api/workflows/{slug}/tests` → recent rows; `GET /api/tests/{id}` → the row (operator: own slug only); `POST /api/tests/{id}/approve` and `/reject` (`require_owner`) → 409 when not waiting. MCP tools: `run_test(inputs, expected, spec=None, library=None, config=None)`, `get_test(id)`, `list_tests()`.

Tool descriptions (exact):
- `run_test`: "Run one node on its own before proposing it: spec is draft code (same fields as propose_node, never published), or library {name, version} for an approved one. inputs maps input names to values; expected maps output names to one rule each: {equals}, {contains}, {matches} (a full-match regex), {present: true} or {schema} (a JSON Schema the value must satisfy: use it to check the shape of what a service answered). sites: the sites you expect it to reach; reaching any other fails the test. Free tests start at once; a test that needs a key or calls a paid service waits for the owner. The result arrives as a test wake; read it with get_test."
- `get_test`: "A test's inputs, expected and actual outputs, each output's match, the sites it reached (connections and bytes), the node's log tail, its cost and status."
- `list_tests`: "This workflow's recent tests, newest first."

- [ ] **Step 1: Write the failing tests**: `test_operator_runs_a_test_for_its_workflow`, `test_operator_cannot_read_another_workflows_test`, `test_operator_cannot_approve`, `test_refusal_is_a_400_with_the_reason`, `test_approve_twice_is_a_409`; MCP: `test_run_test_posts_the_body` (with `sites` and a `schema` rule), `test_get_test_reads_it`.
- [ ] **Step 2: Run** `scripts/test.sh tests/api/test_tests_api.py tests/operator/test_mcp_tests.py` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `feat(operator): run_test, get_test and list_tests`

### Task 7: Proposals carry a passing test; sites proposals

**Files:**
- Modify: `backend/app/library/proposals.py`, `backend/app/api/proposals.py`, `backend/app/operator/mcp_server.py` (`propose_node` gains `test_id`, new `propose_sites`)
- Modify: existing tests that submit node proposals (`tests/library/test_proposals.py`, `tests/library/test_proposals_registry.py`, `tests/library/test_registry_api.py`, `tests/api/test_proposals_api.py`) through one helper
- Create: `backend/tests/library/passed_test.py` (imported as `from tests.library.passed_test import passed_test`)
- Test: `backend/tests/library/test_proposal_tests.py`

**Interfaces:**
- Consumes: `spec_hash`, `RunStore.test_get`.
- Produces: `NodeProposal.test_id: int` (required); `SitesProposal{service: str, sites: list[str], reason: str (1–2000)}` kind `sites`; proposal rows of kind `node` gain `"test": {id, status, inputs, expected, checks, outputs, log, cost}`; `passed_test(run_store, slug, spec) -> int` (tests only: inserts a `passed` record for that spec).

`submit` for `node`: the test must exist, belong to the slug, be `passed`, and its `spec_hash` equal `spec_hash(proposal.spec)`; otherwise `ProposalError` naming the test: `test #N is not a passing test of this code: run_test on exactly the spec you propose`. The page facts gain, after the registry name, `Test #N passed: k/k outputs as expected. ` `sites`: the service must exist; sites validated by `site_problem`; the page reads `<slug>: wants the sites of <service> to be: a, b (was: c). Why: …`; approving writes the service with its current fields plus `sites`, in the file it lives in, under `library_lock`.

- [ ] **Step 1: Write the failing tests**:

```python
async def test_node_proposal_without_a_test_is_refused(...): ...
async def test_proposal_with_a_failed_test_is_refused(...): ...
async def test_proposal_with_a_test_of_other_code_is_refused(...): ...   # one character of code differs
async def test_proposal_with_another_workflows_test_is_refused(...): ...
async def test_page_names_the_passing_test(...): ...                     # "Test #N passed: 2/2 outputs as expected"
async def test_row_carries_the_test_record(...): ...
async def test_sites_proposal_applies_the_list(...): ...
async def test_sites_proposal_for_an_unknown_service_is_refused(...): ...
```

- [ ] **Step 2: Run** `scripts/test.sh tests/library/test_proposal_tests.py` → FAIL.
- [ ] **Step 3: Implement**, then update the existing node-proposal tests to pass `test_id=await passed_test(...)`.
- [ ] **Step 4: Run** the full backend suite `scripts/test.sh` → PASS.
- [ ] **Step 5: Commit** `feat(library): a node proposal carries a passing test of its exact code`

### Task 8: The owner's pages

**Files:**
- Modify: `frontend/src/types.ts`, `frontend/src/api/client.ts`, `frontend/src/components/Proposals.tsx`, `frontend/src/components/runpanel/HistoryTab.tsx`, `frontend/src/theme.css`
- Create: `frontend/src/components/TestResults.tsx`
- Test: `frontend/src/test/TestResults.test.tsx`, `frontend/src/test/Proposals.test.tsx`, `frontend/src/test/HistoryTab.test.tsx`

**Interfaces:**
- Consumes: Task 6 routes, Task 7 row fields.
- Produces: `TestRecord` type; `api.tests(slug)`, `api.test(id)`, `api.approveTest(id)`, `api.rejectTest(id)`; `<TestResults test={TestRecord} />`.

`TestResults` shows a table with one row per expected output: output name, the rule (`equals 3`, `contains "ok"`, `matches ^v\d+$`, `present`, `schema` with the schema folded), the actual value (JSON, long values folded under `Show all`), and ✓/✗; above it the inputs (JSON, foldable) and the status line (`Passed: 2/2 outputs as expected`, or `Failed: 1/2`), below it **Reached**: each site with its connections and bytes, refused attempts marked `refused`, and a site outside the Operator's expected list marked ✗ (or `not recorded: approved network`); then the log tail folded and the cost. The node proposal view puts `TestResults` above Approve/Reject. The Proposals panel gains a section `Tests waiting for you` listing waiting tests (node title, keys, services with price and sites) with Approve and Reject. The run history marks test runs with a `test` chip.

- [ ] **Step 1: Write the failing tests**: `TestResults`: `shows each output's rule, actual value and match`, `folds a long value`, `lists the sites reached and marks an unexpected one`; Proposals: `a node proposal shows its test results above Approve`, `a waiting test can be approved from the panel`; HistoryTab: `test runs carry a test chip`.
- [ ] **Step 2: Run** `scripts/test-web.sh src/test/TestResults.test.tsx src/test/Proposals.test.tsx src/test/HistoryTab.test.tsx` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test-web.sh` and `npx tsc -b` (in `frontend/`) → PASS, clean.
- [ ] **Step 5: Commit** `feat(canvas): approve a node from its test results`

### Task 9: Docs and the Operator skill

**Files:**
- Modify: `docs/guide/node-library.md` (section "Tests"), `docs/guide/services.md` (sites), `.claude/skills/operator/SKILL.md` (section "Tests"), `docs/superpowers/followups.md`

The skill section says, in this order: test before proposing; `run_test` with a draft `spec` and `expected`; free tests start at once, keyed or paid ones wait for the owner; a draft reaches only the sites of the services it declares, over HTTPS, through the proxy that `HTTPS_PROXY` names (libraries that honour it work; raw sockets do not); read `get_test` to see what a service really answered; put the part of the answer the node relies on in an output and give it a `schema` rule; name the `sites` you expect; `propose_node` needs the `test_id` of a passing test of exactly that spec; `propose_sites` to change a service's sites. Followups: plain-HTTP proxying, tests for `code` proposals, hosts-only for workflow runs.

- [ ] **Step 1: Write the docs.**
- [ ] **Step 2: Run** `scripts/test.sh tests/operator` (the skill is copied at Start; its tests check it exists and parses) → PASS.
- [ ] **Step 3: Commit** `docs: node tests, allowed sites and the Operator's test tools`

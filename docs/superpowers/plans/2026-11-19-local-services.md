# Local Services Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The owner lists services on this machine or the home network (Redis, Qdrant, ComfyUI,
Postgres) once, in Settings → Services. A node that lists one reaches exactly that address, and
gets its settings and key. Tests get the service's test settings and test key instead.

**Architecture:** A new `local_services` section in the local services file is loaded into
`ServiceCatalog.local` as `LocalServiceInfo`. At run time a `LocalRelay` in the backend (a
sibling of `HostProxy`) listens on one unix socket per listed service and connects each
connection to that service's real `host:port`. Inside the sandbox, the existing `FORWARDER`
listens on `127.0.0.1:<LOCAL_PORT_BASE + i>` and pipes to the socket. The relay needs no network
of the node's own, so it works in no-network, hosts-only and full-network runs alike. The node's
code reads `local["<id>"] = {"host", "port", "key", "settings"}`.

**Tech Stack:** FastAPI, pydantic v2, asyncio streams, bwrap sandbox (existing), React + TS, vitest.

**Spec:** `docs/superpowers/specs/2026-11-19-local-services-design.md`

## Global Constraints

- Work in the worktree `/media/dev/team-ai-local`, branch `feat/local-services`. Never commit the
  worktree's `backend/.venv` or `frontend/node_modules` symlinks.
- Tests only through `scripts/test.sh <paths relative to backend/>` and `scripts/test-web.sh`.
  Never bare pytest or vitest. Types: `npx tsc -b` in `frontend/`.
- The repo is public: no real hosts, IPs (other than `127.0.0.1`, `::1` and RFC 1918 or
  documentation examples), keys or local paths in code, tests or docs.
- Local services live only in the local services file (`settings.local_services_yaml`, which is
  git-ignored). A `local_services` section in the shared file is an error and is ignored.
- Only the owner creates, changes or deletes local services. Proposals cannot define them.
- A key value never leaves the backend in a response, a log or argv. Local service key values
  are masked in node logs like every other key.
- A node or test reaches nothing through a local service except that service's exact
  `host:port`.
- A test never gets a local service's `settings` or `key`. A real run never gets its
  `test_settings` or `test_key`.
- Copy fixed by the spec, verbatim:
  - `"<id> has no test key: add one in Settings → Services, or mark it open"`
  - `"add a key for <id> in Settings → Services"`
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Rebuild `frontend/dist` (`npm run build`) after frontend changes.

## Review Focus

1. **Saving a paid service or provider through the store must keep the `local_services`
   section.** Today the store's `_write` writes only `providers` and `services`, so local
   services would silently vanish. Test it in Task 2.
2. **`localhost` and `[::1]` addresses.** The relay must connect to `127.0.0.1` or `::1`
   without resolving names. A name other than `localhost` is refused when the entry is saved.
   Test it in Task 1.
3. **Approved library versions tested with `run_test(library=…)`.** These must get the test
   side, not the run side the registered type would use. Test it in Task 6.
4. **A local service with no test key reached from a draft that has `secrets` or
   `host_ports` aimed at it.** The approval page must name the overlap. Test it in Task 6.
5. **A local service whose address points at TeamAI itself (`127.0.0.1:7440` or `:7441`).**
   It is refused when saved. Test it in Task 1.

---

### Task 1: The local service entry and its checks

**Files:**
- Create: `backend/app/services/local.py`
- Test: `backend/tests/services/test_local.py`

**Interfaces:**
- Produces:
  - `LOCAL_PORT_BASE = 41000`, `RESERVED_PORTS = frozenset({7440, 7441})`,
    `MAX_SETTINGS = 20`, `NOTE_MAX = 2000`, `SETTING_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,31}$")`.
  - `parse_address(text: str) -> tuple[str, int]`: raises `ValueError` with the problem.
    `localhost` becomes `127.0.0.1`. IPv6 is written `[addr]:port`.
  - `where(host: str) -> Literal["this machine", "home network"]`: loopback means this machine.
    Everything else accepted is the home network.
  - `class LocalServiceFields(BaseModel)`: `title: str = ""`, `address: str`, `note: str = ""`,
    `settings: dict[str, str | int | float | bool] = {}`, `key: str | None = None`,
    `test_settings: dict[...] = {}`, `test_key: str | None = None`,
    `tests: Literal["key", "open"] = "key"`.
    - Validators: `address` through `parse_address`. Setting names match `SETTING_NAME`, at
      most `MAX_SETTINGS` per map. `note` at most `NOTE_MAX` characters. `key` and `test_key`
      through `catalog._secret_name`.
    - Properties `host` and `port`, from `parse_address(address)`.
  - `class LocalServiceInfo(LocalServiceFields)`: `id: str`, validated with `catalog._slug`.
  - `test_problem(info: LocalServiceInfo, secret_names: set[str]) -> str | None`. Rules, in
    order:
    1. `tests == "key"` and `test_key` is None or not in `secret_names`: the spec's
       no-test-key message.
    2. `test_key is not None and test_key == key`:
       `"<id>: the test key must be a different secret from the key"`.
    3. A `settings` name missing from `test_settings`: `"<id>: no test setting for <name>"`,
       naming the first one in sorted order.
  - `run_problem(info, secret_names) -> str | None`: `key` set and not in `secret_names` gives
    `"add a key for <id> in Settings → Services"`.

- [ ] **Step 1: Write the failing tests** in `backend/tests/services/test_local.py`:

```python
def test_parse_address_takes_ipv4_ipv6_and_localhost():
    assert parse_address("127.0.0.1:6379") == ("127.0.0.1", 6379)
    assert parse_address("[::1]:6333") == ("::1", 6333)
    assert parse_address("localhost:8188") == ("127.0.0.1", 8188)
    assert parse_address("192.168.1.20:5432") == ("192.168.1.20", 5432)

@pytest.mark.parametrize("bad", ["redis:6379", "8.8.8.8:53", "127.0.0.1", "127.0.0.1:0",
                                 "127.0.0.1:70000", "http://127.0.0.1:6379", "::1:6379",
                                 "127.0.0.1:7440", "localhost:7441"])
def test_parse_address_refuses(bad):
    with pytest.raises(ValueError):
        parse_address(bad)

def test_where_says_this_machine_or_home_network():
    assert where("127.0.0.1") == "this machine" and where("::1") == "this machine"
    assert where("192.168.1.20") == "home network" and where("10.0.0.5") == "home network"

def test_a_test_needs_its_test_key_unless_open():
    info = LocalServiceInfo(id="redis", address="127.0.0.1:6379")
    assert test_problem(info, set()) == "redis has no test key: add one in Settings → Services, or mark it open"
    assert test_problem(info.model_copy(update={"tests": "open"}), set()) is None
    keyed = info.model_copy(update={"test_key": "REDIS_TEST"})
    assert test_problem(keyed, set()) is not None
    assert test_problem(keyed, {"REDIS_TEST"}) is None

def test_the_test_key_is_not_the_run_key():
    info = LocalServiceInfo(id="pg", address="127.0.0.1:5432", key="PG", test_key="PG")
    assert test_problem(info, {"PG"}) == "pg: the test key must be a different secret from the key"

def test_every_run_setting_has_a_test_setting():
    info = LocalServiceInfo(id="redis", address="127.0.0.1:6379", tests="open", settings={"db": 0, "a": 1},
                            test_settings={"db": 5})
    assert test_problem(info, set()) == "redis: no test setting for a"

def test_a_run_needs_the_key_when_one_is_named():
    info = LocalServiceInfo(id="pg", address="127.0.0.1:5432", key="PG")
    assert run_problem(info, set()) == "add a key for pg in Settings → Services"
    assert run_problem(info, {"PG"}) is None
```

Also add a test that a setting name `"Bad-Name"` and 21 settings are each refused with
`ValidationError`.

- [ ] **Step 2: Run** `scripts/test.sh tests/services/test_local.py`.
  Expected: FAIL, `ModuleNotFoundError: app.services.local`.
- [ ] **Step 3: Implement** `backend/app/services/local.py`.
  - Classify addresses with `ipaddress` against `LAN_V4`/`LAN_V6` from
    `app.sandbox.command`, plus loopback.
  - Anything that is neither loopback nor in those nets is refused:
    `"<host> is on the internet: local services are on this machine or the home network"`.
  - `RESERVED_PORTS` is refused on loopback only:
    `"port <n> on this machine is TeamAI itself"`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit**, with the message `feat(services): the local service entry and its checks`.

### Task 2: Loading and saving local services

**Files:**
- Modify: `backend/app/services/catalog.py` (`_load`, `ServiceCatalog`)
- Modify: `backend/app/services/store.py`
- Test: `backend/tests/services/test_catalog.py`, `backend/tests/services/test_store.py`

**Interfaces:**
- Consumes: `LocalServiceInfo` (Task 1).
- Produces:
  - `ServiceCatalog.local: dict[str, LocalServiceInfo]`, read only from the local file.
  - `ServiceCatalog.find_local(id) -> LocalServiceInfo | None`.
  - `ServiceCatalog.local_of(ids: Iterable[str]) -> list[LocalServiceInfo]`, in the order given,
    leaving out ids that are not local.
  - `ServiceStore.put_local_service(id, fields, create=False)` and
    `ServiceStore.delete_local_service(id) -> LocalServiceInfo`. Both always write the local
    file.

- [ ] **Step 1: Write the failing tests.**
  - `test_local_services_load_from_the_local_file`: a local file with
    `local_services: {redis: {address: "127.0.0.1:6379", tests: open}}` gives
    `cat.find_local("redis").port == 6379`, and `cat.find("redis") is None`.
  - `test_local_services_in_the_shared_file_are_an_error`: the same section in the shared file
    gives `cat.local == {}` and an `errors` entry containing
    `"local services belong in the local file"`.
  - `test_a_local_id_that_is_also_a_paid_service_is_an_error`: the entry is dropped and the
    error names the id.
  - `test_saving_a_paid_service_keeps_local_services` (Review Focus 1): put a local service,
    then `put_service(...)` of a paid one into the local file. The local service is still in
    `cat.local`, and still in the file on disk.
  - `test_put_local_service_refuses_an_id_used_by_a_paid_service` raises `CatalogEditError`
    `"<id> is a paid service already"`. The reverse, `put_service` with an existing local id,
    raises `"<id> is a local service already"`.
  - `test_delete_local_service_returns_it`.
- [ ] **Step 2: Run** `scripts/test.sh tests/services`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
  - `_load` returns a third map.
  - `Raw` and `_SECTIONS` in `store.py` gain `"local_services"`. `_write` writes every
    non-empty section.
  - The store's `_entry` works for `LocalServiceInfo`.
- [ ] **Step 4: Run** `scripts/test.sh tests/services`. Expected: PASS.
- [ ] **Step 5: Commit**, with the message `feat(services): local services load from and save to the local file`.

### Task 3: Settings API for local services

**Files:**
- Modify: `backend/app/api/settings_services.py`
- Test: `backend/tests/api/test_settings_services.py`

**Interfaces:**
- Consumes: Task 2's store methods, plus `test_problem` and `run_problem`.
- Produces (owner only, under `/api/settings/services`):
  - `GET ""` gains `"local_services"`: a list of
    `{**info.model_dump(), "host", "port", "where", "key_state", "test_key_state", "test_problem", "run_problem"}`.
    `key_state` uses the existing `_key_state`.
  - `PUT /local/{id}` takes `LocalServiceBody`, which is the fields plus `create: bool = False`.
  - `DELETE /local/{id}?forget_key=` forgets both the key and the test key, unless another
    entry uses them.
  - `PUT` and `DELETE` on `/local/{id}/key` and `/local/{id}/test-key` take a body
    `{"value": str}` (same handling as `_set_key`). They give 422 `"local service <id> has no key name"`
    or `"... no test key name"`.
  - `_key_in_use` counts local keys and test keys.

- [ ] **Step 1: Write the failing tests.**
  - `test_owner_adds_a_local_service_and_sees_it_not_ready_for_tests`: PUT with
    `{"address": "127.0.0.1:6379", "create": true}` returns a payload whose `local_services[0]`
    has `where == "this machine"` and `test_problem` equal to the spec's no-test-key message.
  - `test_setting_the_test_key_makes_it_ready`: PUT a body with `test_key` set, then PUT
    `/local/redis/test-key` with `{"value": "x"}`. `test_problem` becomes None, and no
    response body contains `"x"`.
  - `test_a_public_address_is_422`.
  - `test_an_operator_cannot_touch_local_services`: a 403 on GET and PUT with the operator
    token. Follow the existing operator-token pattern in this file.
- [ ] **Step 2: Run** `scripts/test.sh tests/api/test_settings_services.py`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** the routes.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit**, with the message `feat(api): owner edits local services and their keys in Settings`.

### Task 4: The relay: a run reaches exactly its local services

**Files:**
- Create: `backend/app/sandbox/localrelay.py`
- Modify: `backend/app/nodes/subprocess_runner.py` (`BOOTSTRAP`, `run_python`, new
  `local_relay` context manager)
- Test: `backend/tests/sandbox/test_localrelay.py`, `backend/tests/nodes/test_local_runs.py`

**Interfaces:**
- Consumes: `LOCAL_PORT_BASE` (Task 1).
- Produces:
  - `LocalRelay(targets: list[tuple[str, int]], *, log: Callable[[str], None], connect=default_connect)`.
    - `async start(folder: Path) -> list[Path]` returns one socket per target, named
      `0.sock`, `1.sock`, … in target order.
    - `async close()`.
    - At most `MAX_CONNECTIONS = 32` connections at once per relay, with
      `CONNECT_TIMEOUT_S = 10.0`.
    - A connection that fails is closed, and `log(f"local: {host}:{port} refused the connection")`
      is called once per target.
    - The relay connects to the configured address only, and never reads the client's bytes
      before connecting.
  - `LOCAL_DIR = "/run/teamai-local"`, mounted read-only.
  - The env var `TEAMAI_LOCAL` is `"41000=/run/teamai-local/0.sock,41001=/run/teamai-local/1.sock"`.
  - `BOOTSTRAP` calls `_teamai_forward(path, port)` for each entry.
  - `run_python(..., local: dict[str, dict] | None = None)`. Each value is
    `{"host": str, "port": int, "settings": dict, "key": str | None}`, where `key` is the value,
    not the name.
    - The code's namespace gets `local = {id: {"host": "127.0.0.1", "port": 41000 + i, "settings": ..., "key": ...}}`,
      with `i` the index in sorted id order.
    - Each non-None key value is added to the masked values.
    - `local` combines with any of `network`, `hosts` or neither. `check_hosts_only` is
      unchanged.

- [ ] **Step 1: Write the failing tests.**
  - `test_localrelay.py`:
    - `test_relay_pipes_to_the_configured_address`: start an asyncio echo server on
      `127.0.0.1:0` and a relay targeting it. Connect to `0.sock` over a unix socket and send
      `b"ping"`. Expect `b"ping"` back.
    - `test_relay_logs_a_refused_connection_once`: target a closed port. Connect twice. The log
      has exactly one `refused` line.
    - `test_relay_caps_connections`: with `MAX_CONNECTIONS` monkeypatched to 1, a second
      concurrent client is closed.
  - `test_local_runs.py`, using `RecordingSandbox` from `sandbox_fake` as `test_hosts_only.py`
    does:
    - `test_a_run_with_local_mounts_the_relay_and_sets_TEAMAI_LOCAL`: the recorded run has a
      read-only mount at `LOCAL_DIR` and `TEAMAI_LOCAL` in its env, and it still has
      `network=False`.
    - `test_the_code_reads_local_with_the_inside_port_and_its_key_masked`: run
      `print(local["redis"])` with `key="s3cret-value"`. The output has
      `local["redis"]["port"] == 41000` and `host == "127.0.0.1"`, and the log shows `***`, not
      the key.
    - `test_bootstrap_forwards_each_TEAMAI_LOCAL_entry`: exec `FORWARDER` and the `TEAMAI_LOCAL`
      parsing part of `BOOTSTRAP` in a subprocess, with a real unix-socket echo server. Follow
      the forwarder test pattern in `test_hosts_only.py`.
  - If `backend/tests/sandbox/test_real_sandbox.py` has a real-bwrap marker, also add
    `test_a_no_network_run_reaches_its_local_service_and_nothing_else` there, under the same
    marker. It needs a local echo server, a second server on another port, and a run with
    `local` for the first. The first is reached; connecting to the second's real port fails.
- [ ] **Step 2: Run** `scripts/test.sh tests/sandbox/test_localrelay.py tests/nodes/test_local_runs.py`.
  Expected: FAIL on the import.
- [ ] **Step 3: Implement.** Model `local_relay(local, log)` on `hosts_proxy`: a fresh temp
  folder, cleanup in `finally`, and the relay closed through `_finish`.
- [ ] **Step 4: Run** the same tests, then `tests/nodes tests/sandbox`. Expected: PASS.
- [ ] **Step 5: Commit**, with the message `feat(sandbox): a run reaches its local services through a relay, nothing else`.

### Task 5: Library and draft nodes get their local services

**Files:**
- Modify: `backend/app/library/node.py`
- Test: `backend/tests/library/test_node.py`

**Interfaces:**
- Consumes: `ServiceCatalog.local_of`, `find_local`, `test_problem` and `run_problem`, and
  `run_python(local=)`.
- Produces:
  - `LibraryNodeType.__init__(..., test: bool = False)`. `DraftNodeType` always passes
    `test=True`.
  - `LibraryNodeType._local() -> dict[str, dict]`, the `run_python` `local` argument.
    - The test side uses `test_settings` and `test_key`; the run side uses `settings` and `key`.
    - It raises `NodeError` with `test_problem` or `run_problem` when there is one.
    - On a draft it works whatever `keys` is: test keys are the owner's yes.
  - A `spec.services` id that is neither a paid service nor a local one fails the run with
    `NodeError(f"{id} is not a service in Settings → Services")`.
  - `on_spend` for a local id warns `f"{id} is a local service: nothing to spend"` and does not
    spend.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_library_run_gets_the_run_side`: catalog local `redis` with `settings={"db": 0}`,
    `key="R"`, `test_settings={"db": 5}` and `test_key="RT"`; secrets `R` and `RT`. A
    monkeypatched `run_python` sees `local["redis"]["settings"] == {"db": 0}` and key value
    of `R`.
  - `test_a_draft_gets_the_test_side_without_keys_approval`: `DraftNodeType(..., keys=False)`
    sees `{"db": 5}` and the value of `RT`, and `secrets` has no `R`.
  - `test_a_draft_without_a_test_key_fails_before_running`: a `NodeError` with the spec's
    message, and `run_python` is never called.
  - `test_an_unknown_service_id_fails_the_run`.
  - `test_spend_on_a_local_service_warns`.
- [ ] **Step 2: Run** `scripts/test.sh tests/library/test_node.py`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test.sh tests/library`. Expected: PASS.
- [ ] **Step 5: Commit**, with the message `feat(library): nodes get their local services, tests their test side`.

### Task 6: Tests of nodes that use local services

**Files:**
- Modify: `backend/app/library/tester.py`
- Test: `backend/tests/library/test_tester.py` (or the file the existing tester tests live in)

**Interfaces:**
- Consumes: Task 5.
- Produces:
  - `submit` raises `TestError(test_problem)` for the first local service of the spec that is
    not ready, before anything is stored or started.
  - For a `library` target that lists any local service, `_start` passes
    `types={type_key: LibraryNodeType(version, envs, secrets, services, test=True)}` as an
    overlay.
  - `approval_needed` is unchanged for local ids: they add nothing.
  - `_service_text` for a local id returns
    `f"{title or id}, local service on {where}, tests use its test settings"`.
  - `_approval_text` adds a sentence for each overlap:
    - for a draft `host_ports` port equal to a local service's port on this machine:
      `f"port {port} is {title or id}; this test reaches it directly, without its test settings. "`;
    - for `lan` with any home-network local service:
      `f"the home network includes {title or id}; this test reaches it directly, without its test settings. "`;
    - for a `secrets` name equal to a local service's `key`:
      `f"{name} is the key of {title or id}, not its test key. "`.

    These sentences are never clipped, the same as the asks are today.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_test_of_a_local_service_without_a_test_key_is_refused`.
  - `test_a_free_draft_using_a_ready_local_service_starts_at_once`: the status is `running`,
    with no escalation.
  - `test_a_library_version_test_gets_the_test_side` (Review Focus 3).
  - `test_the_approval_page_names_a_port_that_is_a_local_service` (Review Focus 4): a draft with
    `network: true` and `host_ports: [6379]`, with local `redis` at `127.0.0.1:6379`. The
    escalation text contains `port 6379 is`.
  - `test_the_approval_page_names_a_local_run_key_in_secrets`.
- [ ] **Step 2: Run** the tester tests. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test.sh tests/library tests/api/test_tests_api.py`. Expected: PASS.
- [ ] **Step 5: Commit**, with the message `feat(library): tests use local services' test side, and the approval page names overlaps`.

### Task 7: Proposals, the Operator's view, skill and docs

**Files:**
- Modify: `backend/app/library/proposals.py`, `backend/app/api/library.py`,
  `backend/app/operator/mcp_server.py`
- Modify: `.claude/skills/operator/SKILL.md`, `docs/guide/services.md`
- Test: `backend/tests/library/test_proposals.py`, `backend/tests/api/test_library_api.py`,
  the MCP tool test file that covers `tool_get_library`

**Interfaces:**
- Produces:
  - Node proposals accept local ids in `services`. A `new_services` id that is a local
    service raises
    `ProposalError(f"{id} is a local service: only the owner defines it, in Settings → Services")`.
  - The proposal page's services text names local ones as `f"{id} (local, {where})"`.
  - `GET /api/library/local-services` is open to the owner and the Operator. It returns
    `[{"id", "title", "where", "note", "settings": [names], "test_settings": [names],
    "key": bool, "test_key": bool, "tests": "key"|"open", "ready_for_tests": bool,
    "problem": str | None}]`, with no address, values or key names.
  - The MCP tool `list_local_services()` calls that route. Its description: "The services on
    the owner's machine or home network that a node can list in `services`: what they offer (the
    owner's note), the names of their settings, and whether tests can use them now."
  - Skill: a **Local services** bullet under the node section.
    - List the id in `services`, and read `local["<id>"]` (`host`, `port`, `settings`, `key`).
      Never hard-code an address.
    - Tests get the test settings and test key. A service not ready for tests refuses the
      test, with the reason.
    - The owner's line, verbatim in meaning: "When a local service's note does not say what it
      offers or holds, ask the owner before building on it."
  - The Tests section of the skill says local services need no approval when they are ready.
  - `docs/guide/services.md` gets a **Local services** section: the fields, the test side,
    open versus key, and what the node reads.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_node_proposal_may_list_a_local_service`.
  - `test_new_services_cannot_define_a_local_service`.
  - `test_the_operator_lists_local_services_without_addresses_or_values`: the response has no
    `127.0.0.1`, no setting values and no key names.
  - The MCP tool test: `list_local_services` GETs the route.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement**, then write the skill and docs text.
- [ ] **Step 4: Run** `scripts/test.sh tests/library tests/api tests/operator`. Expected: PASS.
- [ ] **Step 5: Commit**, with the message `feat(operator): the Operator sees local services and is told to ask what they offer`.

### Task 8: Settings → Services: the local services section

**Files:**
- Create: `frontend/src/components/settings/LocalServicesSection.tsx`
- Modify: `frontend/src/components/settings/ServicesTab.tsx` (render the section),
  `frontend/src/api/client.ts`, `frontend/src/types.ts`
- Test: `frontend/src/test/LocalServicesSection.test.tsx`

**Interfaces:**
- Consumes: Task 3's routes.
- Produces:
  - Types `LocalServiceEntry` and `LocalServiceBody`. `ServicesResponse.local_services`.
  - `api`: `putLocalService(id, body)`, `deleteLocalService(id, forgetKey)`,
    `putLocalKey(id, value)`, `deleteLocalKey(id)`, `putLocalTestKey(id, value)`,
    `deleteLocalTestKey(id)`.
  - Each entry in the section shows:
    - title, address and `where`;
    - the note;
    - `Tests: ready`, or the `test_problem` text;
    - the `run_problem` text when there is one.
  - The form fields:
    - `Id`, `Title`, `Address` (placeholder `127.0.0.1:6379`) and `What it offers`, a textarea
      for the note;
    - `Settings` and `Test settings`, textareas with one `name=value` per line;
    - `Key name` and `Test key name`, each with a value field that is write-only, as the
      existing key fields are;
    - a checkbox `Nothing to protect: tests need no key`, which sets `tests: open`.
  - The `name=value` lines are parsed in a pure exported helper
    `parseSettings(text): Record<string, string | number | boolean>`. Digits become numbers and
    `true` or `false` become booleans. A line without `=` is an error shown under the field, and
    the form is not sent.

- [ ] **Step 1: Write the failing tests.**
  - `parseSettings`: `"db=5\nssl=true\nname=x"` gives `{db: 5, ssl: true, name: "x"}`, and
    `"oops"` throws.
  - The section renders a not-ready entry's problem text.
  - Saving sends `tests: "open"` when the box is ticked.
  - A key value typed in is sent to `putLocalTestKey` and never shown again.
- [ ] **Step 2: Run** `scripts/test-web.sh src/test/LocalServicesSection.test.tsx`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test-web.sh`, `npx tsc -b` and `npm run build` in `frontend/`.
  Expected: all pass.
- [ ] **Step 5: Commit**, with the message `feat(canvas): local services in Settings → Services`.
  After the commit, file eyeball tasks:
  - adding Redis shows `Tests:` with the no-test-key message;
  - ticking "Nothing to protect" and saving shows `Tests: ready`.

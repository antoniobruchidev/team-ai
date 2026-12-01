# Server Services and Folders Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a package use services and read-only folders its deploy server can reach, listed per server by the owner, and let a Storage node point at such a folder from the canvas.

**Architecture:** Each deploy server gets two lists in SQLite (services, folders). The packager records the local service ids and folder names a workflow uses in the manifest; the deployer resolves them against the target server, refuses what is missing, asks for service keys as `local:<id>`, and writes addresses and paths into the package's `settings.json` on deploy, update and rollback. The package fills its service catalog from those settings and reuses the canvas's `LocalRelay` path unchanged. On the canvas a `server` Storage mounts a snapshot fetched through two new helper commands.

**Tech Stack:** Python 3.12+, FastAPI, aiosqlite, pydantic v2, pytest; React + TypeScript, vitest. The server helper (`backend/app/deployer/remote/teamai_deploy.py`) is standard library only and must stay so.

**Spec:** `docs/superpowers/specs/2026-12-01-server-local-services-design.md`. Read it first; section numbers below refer to it.

## Global Constraints

- Tests run only through `scripts/test.sh <pytest args>` (it `cd`s into `backend/`, so paths are `tests/...`) and `scripts/test-web.sh`. Never bare `pytest` or `vitest`.
- No real host name or IP address in code, tests, fixtures or docs. Use `127.0.0.1`, `100.64.0.1` (tailnet), `192.168.1.10` (home network), `203.0.113.5` (public).
- A service key value is never stored by TeamAI, logged, or returned by an API. Names only.
- `lan`, `host_ports` and RunPod services stay refused by the packager with `OWNER_MACHINE`.
- Server folders are read-only everywhere.
- A manifest without `local_services` or `folders` means none. A `settings.json` for a version whose manifest has neither carries no new fields (older engines have `extra="forbid"`).
- Every user-visible change adds its CHANGELOG line under `## [Unreleased]` in the same commit (the tasks say which).
- UI tasks end with eyeball tasks filed after the commit; never state a UI change works because a task was filed.
- Commit after every task with the message the task gives, ending with `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`.
- Part A (Tasks 1–9) is tried by the owner before Part B (Tasks 10–15) starts.

## Review Focus

1. **A server entry edited while a package runs.** The owner changes an address, then updates the package: the new address must be in the new `settings.json`, and a rollback must put the old version's file back. Pinned in Task 6.
2. **A service that starts taking a key after the first deploy.** The update must ask for `local:<id>` although the manifest did not change. Pinned in Task 5.
3. **A library node whose own secret is named like a service key** (`LOCAL_SERVICE_…`), already approved before this work. It must not be handed the service's key. Pinned in Task 2.
4. **A link inside a server folder that points outside it** (to `/etc`, to another package's home). Neither the snapshot nor the package mount may expose the target. Pinned in Tasks 11 and 14.
5. **A server with the old helper and a Storage pointing at it.** The run must say the server needs its setup step again, not "answered something else". Pinned in Task 12.

## File Structure

New:
- `backend/app/deployer/entries.py`: validation of server service and folder entries; `server_view`.
- `backend/app/deployer/package_settings.py`: builds the whole `settings.json` object for a version.
- `backend/app/packager/trim.py`: leaves dangling Display nodes out of the shipped workflow.
- `backend/app/deployer/folders.py`: snapshots of server folders for the canvas.
- `frontend/src/components/settings/ServerEntries.tsx`: the Services and Folders lists of one server.
- Tests beside the existing ones: `tests/deployer/test_entries.py`, `test_package_settings.py`, `test_folders.py`; `tests/packager/test_trim.py`; `tests/package/test_local_services.py`, `test_server_folders.py`.

Modified: `services/local.py`, `services/names.py`, `services/catalog.py`, `library/node.py`, `library/spec.py`, `packager/check.py`, `packager/build.py`, `store/runs.py`, `api/deployer.py`, `deployer/inputs.py`, `deployer/ops.py`, `deployer/proposals.py`, `deployer/transport.py`, `deployer/servers.py`, `deployer/remote/teamai_deploy.py`, `package/home.py`, `package/engine.py`, `config.py`, `nodes/builtin/storage.py`, `engine/wiring.py`, `engine/runner.py`, `main.py`; frontend `api/client.ts`, `settings/DeployedTab.tsx`, `settings/DeployKeys.tsx`, `settings/DeployDialog.tsx`, `settings/PackagesTab.tsx`, the Storage node's settings component.

---

# Part A: services, keys, Display, settings on update and rollback

### Task 1: Address rule, key name, absent ids in the catalog

**Files:**
- Modify: `backend/app/services/local.py`, `backend/app/services/names.py`, `backend/app/services/catalog.py`, `backend/app/deployer/inputs.py` (import the moved constant), `backend/app/library/node.py:113-120,168-171`
- Test: `backend/tests/services/test_server_addresses.py` (new), `backend/tests/library/` (the file that already tests `_check_services`; find it with `grep -rn "_check_services\|is not a service in Settings" backend/tests`)

**Interfaces — Produces:**
- `app.services.local.TAILNET: list[ip_network]` (moved from `deployer/inputs._TAILNET`, same two ranges; `inputs.py` imports it back).
- `app.services.local.parse_server_address(text: str, *, home_network: bool = False) -> tuple[str, int]`: same text rules as `parse_address`; accepts loopback and tailnet IPs, and home-network IPs only when `home_network=True`. `ValueError("the address must be on the server itself (127.0.0.1) or on the tailnet")` otherwise. Reserved loopback ports are not checked (they are this machine's, not the server's).
- `app.services.local.ServerServiceInfo(LocalServiceInfo)`: its `address` validator and its `host`/`port` properties use `parse_server_address(v, home_network=True)`. `tests` defaults to `"open"`.
- `app.services.names.LOCAL_KEY_PREFIX = "LOCAL_SERVICE_"` and `local_key_name(service_id: str) -> str`: prefix + the id upper-cased with `-` as `_`; when that is over 64 characters, prefix + the first 24 hex digits (upper case) of `sha256(service_id)`.
- `ServiceCatalog.absent: set[str]` (empty by default, copied by `replace_with`) and `ServiceCatalog.knows_local(id: str) -> bool` (`id in self.local or id in self.absent`).

- [ ] **Step 1: Write the failing tests**

```python
def test_server_address_rule():
    assert parse_server_address("127.0.0.1:6343") == ("127.0.0.1", 6343)
    assert parse_server_address("100.64.0.1:5368") == ("100.64.0.1", 5368)
    for bad in ("192.168.1.10:80", "203.0.113.5:80", "example.com:80", "127.0.0.1"):
        with pytest.raises(ValueError):
            parse_server_address(bad)
    assert parse_server_address("192.168.1.10:80", home_network=True) == ("192.168.1.10", 80)

def test_server_service_info_takes_a_tailnet_address():
    info = ServerServiceInfo(id="embed", address="100.64.0.1:5368")
    assert (info.host, info.port, info.key) == ("100.64.0.1", 5368, None)

def test_local_key_name():
    assert local_key_name("site-qdrant") == "LOCAL_SERVICE_SITE_QDRANT"
    long = local_key_name("a" * 80)
    assert len(long) <= 64 and long.startswith("LOCAL_SERVICE_") and SECRET_NAME.match(long)

def test_catalog_knows_an_absent_id(tmp_path):
    cat = ServiceCatalog(tmp_path / "s.yaml", tmp_path / "l.yaml")
    cat.absent = {"teamai-qdrant"}
    assert cat.knows_local("teamai-qdrant") and cat.find_local("teamai-qdrant") is None
    assert cat.local_of(["teamai-qdrant"]) == []
```

Plus, in the library node tests: a node naming `teamai-qdrant` with `cat.absent = {"teamai-qdrant"}` passes `_check_services()` and `_local()` returns `{}`.

- [ ] **Step 2: Run** `scripts/test.sh tests/services/test_server_addresses.py -q`. Expected: FAIL, names not defined.
- [ ] **Step 3: Implement** the names above. In `library/node.py`, `_check_services` and the spend check (`cat.find_local(service) is not None` at line 169) use `knows_local`.
- [ ] **Step 4: Run** `scripts/test.sh tests/services tests/library tests/deployer/test_inputs.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: server address rule, service key names and absent ids in the service catalog`

### Task 2: Packager accepts local services; the reserved secret prefix

**Files:**
- Modify: `backend/app/packager/check.py:126-138`, `backend/app/packager/build.py:193-239`, `backend/app/library/spec.py:82-88`
- Test: `backend/tests/packager/test_check.py`, `test_build.py`; the spec tests under `backend/tests/library/`

**Interfaces — Produces:**
- `manifest["local_services"]: list[str]`: sorted ids, over the library node versions of the workflow, for which `service_catalog.find_local(id)` is not None at build time.
- `check.RESERVED_SECRET = "its secret name is reserved for service keys"`.

- [ ] **Step 1: Failing tests** (use the fixtures the two files already have for a library node with services)

```python
def test_a_node_naming_a_local_service_is_packageable(...):
    # node version with services=["site-qdrant"], catalog has it as local
    assert package_problems(...) == []

@pytest.mark.parametrize("change", [{"lan": True}, {"host_ports": [5432]}, {"services": ["a-runpod-service"]}])
def test_owner_side_reach_is_still_refused(change, ...):
    assert problems == [f"{node_id} ({type_key}): {OWNER_MACHINE}"]

def test_a_secret_with_the_reserved_prefix_is_refused(...):
    # an approved version whose spec.secrets == ["LOCAL_SERVICE_SITE_QDRANT"]
    assert problems == [f"{node_id} ({type_key}): {RESERVED_SECRET}"]

async def test_manifest_lists_local_services(...):
    record = await build_package(state, slug)
    assert record.manifest["local_services"] == ["embeddings-bge", "site-qdrant"]
    assert "site-qdrant" not in [s["id"] for s in record.manifest["services"]]
    assert all(not n.startswith("LOCAL_SERVICE_") for n in record.manifest["secrets"])
```

And in the spec tests: `LibrarySpec(..., secrets=["LOCAL_SERVICE_X"])` raises `ValueError` with "reserved for service keys".

- [ ] **Step 2: Run** `scripts/test.sh tests/packager -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** `_on_owner_side` returns True only for a RunPod provider. `_type_reasons` for a library node: `OWNER_MACHINE` as before for `lan`, `host_ports`, RunPod; then `RESERVED_SECRET` when any `spec.secrets` name starts with `LOCAL_KEY_PREFIX`. The spec validator refuses the prefix for new proposals. `build_package` adds `local_services`.

  The spec validator must not break loading already-stored versions: check how `LibraryStore` loads versions (if it validates through `LibrarySpec`, apply the prefix rule in the proposal path instead, where new specs are accepted, and say so in the commit body).
- [ ] **Step 4: Run** `scripts/test.sh tests/packager tests/library -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: the packager accepts library nodes that name local services`

### Task 3: Dangling Display nodes are left out of a package

**Files:**
- Create: `backend/app/packager/trim.py`
- Modify: `backend/app/packager/build.py` (call it right after `workflow_store.load`, before `package_problems`; ship the trimmed workflow)
- Test: `backend/tests/packager/test_trim.py`, one case in `test_build.py`
- Modify: `CHANGELOG.md`

**Interfaces — Produces:**
- `trim.without_dangling_displays(wf: Workflow, registry: Registry) -> tuple[Workflow, list[str]]`: a copy of `wf` without every `display` node that is the source of no edge, and without the edges into it, at the top level and inside a group's nested graph (the graph `engine.boxes.graph_of` reads from a group node's config; published masters are not opened). Second value: the removed nodes' paths (`box.inner` with `engine.boxes.SEP`), sorted. The input workflow is not mutated.
- `manifest["left_out"]: list[str]`: those paths.

- [ ] **Step 1: Failing tests**

```python
def test_a_display_that_feeds_nothing_is_removed(registry):
    wf = workflow(nodes=[text("t"), display("d")], edges=[edge("t", "d")])
    out, gone = without_dangling_displays(wf, registry)
    assert [n.id for n in out.nodes] == ["t"] and out.edges == [] and gone == ["d"]
    assert [n.id for n in wf.nodes] == ["t", "d"]  # the owner's workflow is untouched

def test_a_display_that_feeds_something_stays(registry):
    wf = workflow(nodes=[text("t"), display("d"), text("u")], edges=[edge("t", "d"), edge("d", "u")])
    assert without_dangling_displays(wf, registry) == (wf, [])

def test_a_display_inside_a_group_is_removed(registry): ...   # gone == [f"g{SEP}d"]
def test_a_display_inside_a_published_master_stays(registry): ...  # gone == [], and package_problems still says "needs a person"
```

`test_build.py`: a workflow with one dangling Display builds; `manifest["left_out"] == ["d"]`, `"d"` is in neither `manifest["nodes"]` nor the archive's `workflow.json`.

- [ ] **Step 2: Run** `scripts/test.sh tests/packager/test_trim.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** A Display's output edges decide "feeds nothing": check what ports `display` declares (`registry.ports_for`); if it has no output port at all, every Display is dangling by construction and the function removes them all.
- [ ] **Step 4: Run** `scripts/test.sh tests/packager -q`. Expected: PASS.
- [ ] **Step 5: CHANGELOG**, under Changed: `A Display node that feeds nothing is left out of a package instead of blocking it.`
- [ ] **Step 6: Commit** `feat: a package leaves out Display nodes that feed nothing`

### Task 4: A server's services: storage, rules, API

**Files:**
- Create: `backend/app/deployer/entries.py`
- Modify: `backend/app/store/runs.py` (schema near line 173, methods near 1265), `backend/app/api/deployer.py`
- Test: `backend/tests/deployer/test_entries.py`, `test_store.py`, and the API test file that covers `/api/deployer/servers` (find with `grep -rln "deployer/servers" backend/tests`)

**Interfaces — Produces:**
- Table `deploy_server_services(server TEXT, id TEXT, address TEXT, takes_key INTEGER NOT NULL DEFAULT 0, absent INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(server, id))`.
- Store: `deploy_server_services(server: str) -> list[dict]` (sorted by id, `takes_key`/`absent` as bool), `deploy_server_service_put(server: str, entry: dict) -> None`, `deploy_server_service_delete(server: str, id: str) -> bool`. `deploy_server_delete` also deletes the server's rows.
- `entries.ServiceEntry` (pydantic, `extra="forbid"`): `id: str` (the `SERVICE_ID` slug rule), `address: str | None = None`, `takes_key: bool = False`, `absent: bool = False`. Valid when exactly one of: `absent` with no address and no key; or an address that passes `parse_server_address` (no home network).
- API, owner only: `PUT /api/deployer/servers/{name}/services/{id}` with body `{address?, takes_key?, absent?}` → the entry; `DELETE …/services/{id}` → 204 (404 when missing). 404 for an unknown server, 422 with the rule's text for a bad entry. `GET /api/deployer/servers` rows gain `"services": [...]`.

- [ ] **Step 1: Failing tests**

```python
def test_service_entry_rules():
    ServiceEntry(id="site-qdrant", address="127.0.0.1:6343", takes_key=True)
    ServiceEntry(id="embed", address="100.64.0.1:5368")
    ServiceEntry(id="teamai-qdrant", absent=True)
    for bad in (dict(id="x"), dict(id="x", absent=True, address="127.0.0.1:1"),
                dict(id="x", absent=True, takes_key=True), dict(id="x", address="192.168.1.10:80"),
                dict(id="Bad Id", address="127.0.0.1:1")):
        with pytest.raises(ValueError):
            ServiceEntry(**bad)

async def test_services_round_trip_and_go_with_the_server(store):
    await store.deploy_server_put(server_row("srv"))
    await store.deploy_server_service_put("srv", {"id": "b", "address": "127.0.0.1:2", "takes_key": True, "absent": False})
    await store.deploy_server_service_put("srv", {"id": "a", "address": None, "takes_key": False, "absent": True})
    assert [e["id"] for e in await store.deploy_server_services("srv")] == ["a", "b"]
    await store.deploy_server_service_put("srv", {"id": "b", "address": "127.0.0.1:3", "takes_key": False, "absent": False})
    assert (await store.deploy_server_services("srv"))[1]["address"] == "127.0.0.1:3"   # one entry per id
    await store.deploy_server_delete("srv")
    assert await store.deploy_server_services("srv") == []
```

API: PUT then GET shows it; a home-network address answers 422; a non-owner is refused as on the other server routes.

- [ ] **Step 2: Run** `scripts/test.sh tests/deployer/test_entries.py tests/deployer/test_store.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** The address shown by `list_servers` goes through the same hiding the row's own address gets (`servers.hide_in` at `servers.py:99`) only if that function is applied to the whole row today; otherwise return entries as stored.
- [ ] **Step 4: Run** `scripts/test.sh tests/deployer tests/api -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: a deploy server lists the services it can reach`

### Task 5: The deploy check and the `local:` keys

**Files:**
- Modify: `backend/app/deployer/entries.py`, `backend/app/deployer/inputs.py` (`DeployInputs`, `manifest_keys`, `deploy_inputs`), `backend/app/deployer/ops.py` (`_split_keys`, `keys_to_ask`, `deploy`, `update`, `push`), `backend/app/deployer/proposals.py:21` (`KEY_NAME`), `backend/app/store/runs.py` (deployments column + migration)
- Test: `backend/tests/deployer/test_entries.py`, `test_inputs.py`, `test_ops.py`, `test_deploy_proposals.py`

**Interfaces — Consumes:** Task 4's store methods; Task 1's `local_key_name`.

**Interfaces — Produces:**
- `entries.ServerView` (dataclass): `services: dict[str, dict]` (`{id: {"address": str, "key": bool}}`), `absent: list[str]`, `missing: list[str]`; all sorted.
- `entries.server_view(manifest: dict, service_rows: list[dict]) -> ServerView`: over `manifest.get("local_services") or []`.
- `entries.local_view(manifest: dict, catalog: ServiceCatalog) -> ServerView`: for `servers.LOCAL`: each id in the owner's local catalog becomes `{"address": info.address, "key": info.key is not None}`; others are `missing`; `absent` is empty.
- `DeployInputs` gains `local_services: dict[str, dict]` and `local_absent: list[str]` (both default empty).
- `deploy_inputs` appends, per missing id: `f"service {id}: not in server {server}'s services (Settings → Deployed)"`; for `servers.LOCAL`: `f"service {id}: not in Settings → Services"`. For a remote server, `keys_needed` includes `f"local:{id}"` for each service with `key` true. For `servers.LOCAL` no `local:` key is asked; a service whose key name is not in `state.secrets.names()` adds the problem `f"add a key for {id} in Settings → Services"`.
- Deployments column `local_keys TEXT NOT NULL DEFAULT '[]'` (JSON list of service ids whose key was sent), read as a list by `deployment_get`, writable through `deployment_update`.
- `_split_keys(keys) -> tuple[dict, dict]` unchanged in shape: a `local:<id>` key goes into the secrets map under `local_key_name(id)`.
- `keys_to_ask(inp, running, running_agents_provider, sent_local: list[str] = ())`: also drops `local:<id>` for ids in `sent_local`.
- `KEY_NAME` accepts `local:<service id>`.

- [ ] **Step 1: Failing tests**

```python
def test_server_view():
    m = {"local_services": ["a", "b", "c"]}
    rows = [{"id": "a", "address": "127.0.0.1:1", "takes_key": True, "absent": False},
            {"id": "c", "address": None, "takes_key": False, "absent": True},
            {"id": "zzz", "address": "127.0.0.1:9", "takes_key": False, "absent": False}]
    v = server_view(m, rows)
    assert v.services == {"a": {"address": "127.0.0.1:1", "key": True}}
    assert (v.absent, v.missing) == (["c"], ["b"])
    assert server_view({}, rows) == ServerView({}, [], [])

async def test_deploy_refused_naming_every_missing_service(state_with_package):
    # manifest.local_services == ["site-engine", "site-qdrant"], server lists none
    with pytest.raises(DeployRefused) as e:
        await deploy_inputs(state, "srv", slug, 1, reach=False)
    assert "service site-engine: not in server srv's services (Settings → Deployed)" in e.value.problems
    assert "service site-qdrant: not in server srv's services (Settings → Deployed)" in e.value.problems

async def test_a_listed_service_with_a_key_is_asked_for(...):
    inp = await deploy_inputs(...)
    assert "local:site-qdrant" in inp.keys_needed and "local:embed" not in inp.keys_needed
    assert inp.local_services["site-qdrant"] == {"address": "127.0.0.1:6343", "key": True}

async def test_an_absent_service_needs_nothing(...):
    assert inp.local_absent == ["teamai-qdrant"] and "local:teamai-qdrant" not in inp.keys_needed

def test_split_keys_puts_a_local_key_under_its_reserved_name():
    secrets, providers = _split_keys({"local:site-qdrant": "k" * 20})
    assert secrets == {"LOCAL_SERVICE_SITE_QDRANT": "k" * 20} and providers == {}

def test_a_key_is_asked_again_only_when_not_sent(...):     # Review Focus 2
    # same manifest running and new; entry now takes a key; row.local_keys == []
    assert keys_to_ask(inp, running, None, sent_local=[]) == ["local:site-qdrant"]
    assert keys_to_ask(inp, running, None, sent_local=["site-qdrant"]) == []
```

`test_ops.py`: after a deploy with `{"local:site-qdrant": value}` the deployment row's `local_keys == ["site-qdrant"]`, the settings body's `secrets` has `LOCAL_SERVICE_SITE_QDRANT`, and the value appears in no log line or row field. An update that sends a new local key unions it into `local_keys`. `test_deploy_proposals.py`: a proposal with a `local:x` key name is accepted by `KEY_NAME`.

- [ ] **Step 2: Run** `scripts/test.sh tests/deployer -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** `update()` passes `row["local_keys"]` to `keys_to_ask`. `local_keys` is written with the row's other fields when the settings step has succeeded (deploy, update, push), never before.
- [ ] **Step 4: Run** `scripts/test.sh tests/deployer tests/store -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: a deploy checks the server's services and asks for their keys`

### Task 6: The whole settings file on deploy, update and rollback

**Files:**
- Create: `backend/app/deployer/package_settings.py`
- Modify: `backend/app/deployer/ops.py` (`_deploy` 528-535, `_update` 643-656, `_roll_back`, `_push`)
- Test: `backend/tests/deployer/test_package_settings.py`, `test_ops.py`

**Interfaces — Consumes:** `DeployInputs.local_services`, `.local_absent` (Task 5); `entries.server_view` / `local_view`.

**Interfaces — Produces:**
- `package_settings.settings_file(*, listen: list[str], teamai_url: str | None, instance: str, agents: dict | None, manifest: dict, view: ServerView, folders: dict[str, str] | None = None) -> dict`: `{"listen", "heartbeat_s": 300, "teamai": {"url", "instance"}, "agents"}` exactly as `_deploy` builds it today, plus, **only when `manifest.get("local_services")`**: `"local_services": view.services` and `"local_services_absent": view.absent`; plus, **only when `manifest.get("folders")`**: `"folders": folders or {}` (Part B passes it; Part A never does).
- `Deployer._settings_for(server, slug, row_or_port, manifest, info) -> dict`: gathers listen (as `_deploy` does: `127.0.0.1:<port>` plus the tailnet address when `listen_tailnet`), TeamAI's URL, the instance and the row's agents, resolves the view from the server's current entries (or the owner's catalog for `servers.LOCAL`), and calls `settings_file`.

Behaviour:
- `_deploy`: unchanged output apart from the new fields.
- `_update`: always sends `"settings"` built for the **new** manifest (it needs `info` for the tailnet address when the row has `listen_tailnet`; call `["info"]` as `_deploy` does), alongside the secrets, provider keys, destinations and hook secrets it sends today.
- `_roll_back`: before `switch` to `old`, sends `{"settings": …}` built for the **old** manifest from the server's current entries; ids the server no longer lists are left out (no refusal here). If writing fails, the rollback continues to `switch` and the error text gains `; the old settings could not be written`.
- `_push`: also sends `"settings"` for the running version, so a changed address reaches a package without a new build.
- For `servers.LOCAL`, each service's key value is read from `state.secrets` under the owner's key name and sent in `secrets` under `local_key_name(id)`; the values join the scrub list.

- [ ] **Step 1: Failing tests**

```python
def test_settings_file_without_local_services_has_no_new_fields():
    s = settings_file(listen=["127.0.0.1:7450"], teamai_url="https://t.example", instance="srv-x",
                      agents=None, manifest={"slug": "x"}, view=ServerView({}, [], []))
    assert set(s) == {"listen", "heartbeat_s", "teamai", "agents"}

def test_settings_file_with_local_services():
    view = ServerView({"site-qdrant": {"address": "127.0.0.1:6343", "key": True}}, ["teamai-qdrant"], [])
    s = settings_file(..., manifest={"local_services": ["site-qdrant", "teamai-qdrant"]}, view=view)
    assert s["local_services"] == {"site-qdrant": {"address": "127.0.0.1:6343", "key": True}}
    assert s["local_services_absent"] == ["teamai-qdrant"]
```

`test_ops.py` (Review Focus 1), with the fake transport the file already uses, asserting on the recorded `settings` verb bodies:
- `test_update_sends_the_new_address`: deploy v1, change the entry's address, update to v2 → the update's body `["settings"]["local_services"]["site-qdrant"]["address"]` is the new one.
- `test_rollback_writes_the_old_versions_settings`: v1's manifest has no `local_services`, v2's has; v2 sends no heartbeat → the last `settings` body before the rollback's `switch` has no `local_services` key.
- `test_push_rewrites_settings`.
- `test_local_deploy_copies_the_key_from_the_owners_store`: the body's `secrets["LOCAL_SERVICE_SITE_QDRANT"]` equals the stored value and the value is scrubbed from the row's log.

- [ ] **Step 2: Run** `scripts/test.sh tests/deployer/test_package_settings.py tests/deployer/test_ops.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test.sh tests/deployer -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: an update and a rollback write the package's settings for the version that runs`

### Task 7: The package reads its services from settings

**Files:**
- Modify: `backend/app/package/home.py` (`PackageSettings`), `backend/app/package/engine.py:189` (after the catalog is built), the package's missing-setup report (find with `grep -rn "missing_setup" backend/app/package`)
- Test: `backend/tests/package/test_local_services.py` (new, with `tests/package/conftest.py`'s fixtures), `backend/tests/package/test_engine.py`

**Interfaces — Consumes:** `ServerServiceInfo`, `local_key_name`, `ServiceCatalog.absent` (Task 1); the settings fields of Task 6.

**Interfaces — Produces:**
- `home.LocalServiceSetting` (`extra="forbid"`): `address: str` (validated with `parse_server_address(v, home_network=True)`), `key: bool = False`.
- `PackageSettings.local_services: dict[str, LocalServiceSetting] = {}`, `.local_services_absent: list[str] = []`; ids follow the service slug rule.
- In `open_engine`, after `services = ServiceCatalog(...)`: for each setting, `services.local[id] = ServerServiceInfo(id=id, address=…, key=local_key_name(id) if key else None)`; `services.absent = set(local_services_absent)`. An id that is also a paid service in the archive's `services.yaml` raises `EngineError(f"settings.json: {id} is a paid service in this package")`.
- The missing-setup report lists `f"the key of service {id}"` for each setting with `key` true whose reserved name is not in `secrets.json`.

- [ ] **Step 1: Failing tests**

```python
def test_package_settings_take_local_services():
    s = PackageSettings.model_validate({"local_services": {"site-qdrant": {"address": "127.0.0.1:6343", "key": True}},
                                        "local_services_absent": ["teamai-qdrant"]})
    assert s.local_services["site-qdrant"].key is True
    with pytest.raises(ValueError):
        PackageSettings.model_validate({"local_services": {"x": {"address": "203.0.113.5:80"}}})

async def test_a_node_gets_local_as_on_the_canvas(package_with_library_node):
    # archive: a library node with services=["site-qdrant", "teamai-qdrant"] whose code returns
    # {"seen": sorted(local), "entry": local["site-qdrant"]}; settings as above; secrets.json has the key
    out = await run_once(engine)
    assert out["seen"] == ["site-qdrant"]
    assert out["entry"] == {"host": "127.0.0.1", "port": LOCAL_PORT_BASE, "settings": {}, "key": "the-key-value-1234567890"}

async def test_reading_an_absent_service_is_a_key_error(...):
    # code does local["teamai-qdrant"] → the node fails and its error names teamai-qdrant

async def test_a_missing_service_key_is_reported(...):
    # secrets.json lacks LOCAL_SERVICE_SITE_QDRANT → the setup report names "the key of service site-qdrant"
    # and running the node fails with "add a key for site-qdrant" (run_problem's text)
```

Use the sandbox fake the other package tests use (`tests/sandbox_fake.py`) where they do; the real-sandbox proof is Task 8.

- [ ] **Step 2: Run** `scripts/test.sh tests/package -q`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.** `run_problem`'s text says "in Settings → Services"; in a package that page does not exist, so keep the text (it is the canvas's) and rely on the setup report for the package's own wording.
- [ ] **Step 4: Run** `scripts/test.sh tests/package tests/library -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: a package reaches the services its server lists`

### Task 8: Isolation, proven in the real sandbox

**Files:**
- Test: `backend/tests/nodes/test_local_runs.py` (it already runs real sandboxed code against a local listener; follow its skip condition for machines without the sandbox)

No product code unless a test fails; a failure here is a finding to bring to the owner before fixing.

- [ ] **Step 1: Write the tests** (spec section 6)

```python
async def test_only_the_listed_service_is_reachable(real_sandbox, listener, other_listener):
    # `listener` and `other_listener` both listen on the host's 127.0.0.1, on different ports.
    # local = {"svc": {"host": "127.0.0.1", "port": listener.port, "settings": {}, "key": "k" * 20}}
    # code: GET http://{local["svc"]["host"]}:{local["svc"]["port"]}/ with header api-key = local["svc"]["key"];
    #       then try socket.create_connection(("127.0.0.1", OTHER), timeout=2) for OTHER = other_listener.port
    #       and for LOCAL_PORT_BASE + 1; return what happened.
    assert out["status"] == 200 and listener.last_headers["api-key"] == "k" * 20
    assert out["other_host_port"] == "refused" and out["next_inside_port"] == "refused"
    assert other_listener.connections == 0

async def test_the_tailnet_is_not_reachable_directly(real_sandbox):
    # network=True, no lan: connecting to 100.64.0.1:80 from the code fails (timeout or unreachable) within 5 s.
```

- [ ] **Step 2: Run** `scripts/test.sh tests/nodes/test_local_runs.py -q`. Expected: PASS (or SKIPPED without the sandbox; then say so in the task report and run it on the owner's machine).
- [ ] **Step 3: Commit** `test: a node reaches only the local services it was given`

### Task 9: Frontend for Part A, changelog, eyeball

**Files:**
- Create: `frontend/src/components/settings/ServerEntries.tsx`
- Modify: `frontend/src/api/client.ts` (near line 418), `frontend/src/components/settings/DeployedTab.tsx` (`ServerRow`), `DeployKeys.tsx`, `PackagesTab.tsx`, `frontend/src/theme.css`, `CHANGELOG.md`
- Test: `frontend/src/test/ServerEntries.test.tsx` (new), the existing tests of `DeployKeys` and `PackagesTab`

**Interfaces — Produces:**
- `DeployServer.services: ServerService[]` with `ServerService = { id: string; address: string | null; takes_key: boolean; absent: boolean }`.
- `deployerApi.putService(server, id, body)`, `deployerApi.deleteService(server, id)`.
- `<ServerEntries server={DeployServer} onChanged={() => void} />`: the list with add, edit, remove. Adding offers the owner's local service ids (from the services settings API the Services tab already uses) in a `<datalist>`, and a choice between "Reachable" (address, "takes a key" checkbox) and "Not on this server". Under the list, one line: `Changes reach a package at its next deploy, update or settings push.` A refusal from the API shows its text under the form.
- `DeployKeys`: a key named `local:<id>` is listed under the heading `Service keys on <server>` with the label `<id>`; other keys keep their headings.
- `PackagesTab`: a build whose manifest has `left_out` shows `N Display node(s) left out` on its row.

Use the shared modal and field styles (`theme.css`, section "modals: one frame, one look"); no new input or button styles.

- [ ] **Step 1: Failing tests** (`ServerEntries.test.tsx`)
  - renders one row per entry; an absent one reads `not on this server`;
  - adding `site-qdrant` / `127.0.0.1:6343` / takes a key calls `putService('srv', 'site-qdrant', {address: '127.0.0.1:6343', takes_key: true, absent: false})` and then `onChanged`;
  - choosing "Not on this server" hides the address field and sends `{absent: true, takes_key: false}` with no address;
  - an API refusal's text is shown and the form stays open;
  - Remove calls `deleteService`.
  `DeployKeys`: given `keys_needed = ['provider:x', 'local:site-qdrant']`, the field for `local:site-qdrant` is under the `Service keys on srv` heading.
- [ ] **Step 2: Run** `scripts/test-web.sh`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test-web.sh`, then `npx tsc --noEmit -p .` and `npm run build` in `frontend/` (the owner uses the built `frontend/dist` on port 7440). Expected: all pass.
- [ ] **Step 5: CHANGELOG**, under Added: `Settings → Deployed: each server lists the services it can reach. A workflow whose library nodes use local services can now be packaged; the deploy checks the server's list and asks for each service's key.`
- [ ] **Step 6: Commit** `feat: Settings → Deployed lists each server's services`
- [ ] **Step 7: Eyeball tasks** (after the commit, one claim each, feature `server-services`): the list adds and removes an entry; "Not on this server" saves without an address; a home-network address is refused with its reason shown; the deploy dialog names a missing service; the approval asks for a service key under its own heading; a package row shows the left-out Display count.
- [ ] **Step 8: Stop.** Tell the owner Part A is ready to try. Part B starts after they say so.

---

# Part B: server folders

### Task 10: A server's folders; Storage's `server` kind

**Files:**
- Modify: `backend/app/deployer/entries.py`, `backend/app/store/runs.py`, `backend/app/api/deployer.py`, `backend/app/nodes/builtin/storage.py`, `backend/app/engine/wiring.py` (`StorageWire`, `storage_wiring`, `texts_for_node`)
- Test: `backend/tests/deployer/test_entries.py`, `test_store.py`, `backend/tests/nodes/` (the Storage node's test file), `backend/tests/engine/` (the wiring test file)

**Interfaces — Produces:**
- Table `deploy_server_folders(server TEXT, name TEXT, path TEXT NOT NULL, PRIMARY KEY(server, name))`; store methods `deploy_server_folders(server) -> list[dict]`, `deploy_server_folder_put(server, entry)`, `deploy_server_folder_delete(server, name) -> bool`; deleted with the server.
- `entries.FolderEntry` (`extra="forbid"`): `name: str` (the service slug rule), `path: str`: absolute, normalised (`os.path.normpath`), no `..` part, not `/`, at most 1024 characters.
- API: `PUT /api/deployer/servers/{name}/folders/{folder}` body `{path}`, `DELETE …/folders/{folder}`; `GET /servers` rows gain `"folders": [{name, path}]`.
- `StorageConfig.kind: Literal["managed", "folder", "server"]`, new fields `server: str = ""`, `folder: str = ""`. A model validator refuses `kind == "server"` with `access == "read-write"`: `"a server folder is read-only"`.
- `Storage.code_texts` for the kind: `f"storage:server\nserver:{server}\nfolder:{folder}\ncap_gb:{cap_gb:g}"`.
- `Storage.problems` for the kind: `"storage: choose a server and one of its folders"` when either is empty. (Whether the server lists the folder is checked at run time, Task 12: `problems` is synchronous and has no store.)
- `StorageWire` gains `server: str = ""`, `folder: str = ""` (after `cap_gb`); `storage_wiring` fills them for the kind with `path=""`, `access="read"`.

- [ ] **Step 1: Failing tests**

```python
def test_folder_entry_rules():
    assert FolderEntry(name="site-content", path="/srv/site/content/").path == "/srv/site/content"
    for bad in ("relative/path", "/", "/srv/../etc", ""):
        with pytest.raises(ValueError):
            FolderEntry(name="x", path=bad)

def test_a_server_storage_is_read_only():
    StorageConfig(kind="server", server="srv", folder="site-content")
    with pytest.raises(ValueError, match="read-only"):
        StorageConfig(kind="server", server="srv", folder="site-content", access="read-write")

def test_server_storage_code_text_names_server_and_folder():
    assert Storage().code_texts(StorageConfig(kind="server", server="srv", folder="c")) == \
        ["storage:server\nserver:srv\nfolder:c\ncap_gb:10"]

def test_wiring_of_a_server_storage(registry):
    [w] = storage_wiring(wf_with_server_storage, "reader", registry)
    assert (w.kind, w.server, w.folder, w.access, w.path) == ("server", "srv", "c", "read", "")
```

Store round trip and API as in Task 4.

- [ ] **Step 2: Run** the three test folders. Expected: FAIL.
- [ ] **Step 3: Implement.** Check every place that switches on the Storage kind (`grep -rn '"folder"' backend/app --include=*.py`) and decide each for `server`: anything that treats "not managed" as "a path on this machine" must not read `path` for the new kind.
- [ ] **Step 4: Run** `scripts/test.sh tests/deployer tests/nodes tests/engine -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: a deploy server lists folders and a Storage can name one`

### Task 11: The helper sends a folder (helper version 3)

**Files:**
- Modify: `backend/app/deployer/remote/teamai_deploy.py` (`HELPER_VERSION`, `VERBS`, `dispatch`, `main`), `backend/app/deployer/transport.py` (both transports)
- Test: `backend/tests/deployer/test_teamai_deploy.py`, `test_transport.py`, `test_setup.py` (it pins the version in the setup script)

**Interfaces — Produces (helper, standard library only):**
- `HELPER_VERSION = 3  # 3: folderinfo and folderget send a listed folder`.
- Verbs `folderinfo` and `folderget`, no arguments; both read one JSON object from standard input: `{"path": str, "cap": int}` (`cap` in bytes, 1 to 64 GiB).
- `folder_refusal(path: str) -> str | None`: the reason a path may not be read, checked on `os.path.realpath(path)`: not absolute; not a directory; is `/`; is, or is under, `/proc`, `/sys`, `/dev`, `/run`, `/etc`, `/root`, `/boot`, `/var/lib`; is, is under, or contains the helper user's home (`Path.home()`, which holds every package's home and secrets); has a path part named `.ssh` or `.gnupg`. Text: `f"{path}: {reason}"`.
- `folder_walk(root: Path, cap: int) -> tuple[list[Path], dict]`: regular files and directories under `root`, never following a symbolic link (links are skipped and counted), skipping sockets, devices and fifos (counted), skipping unreadable files (counted); the dict is `{"files": int, "bytes": int, "newest": float, "skipped": int}`. `Refused(f"the folder is {bytes} bytes, over the cap of {cap}")` as soon as the running total passes `cap`.
- `folderinfo` answers that dict as JSON.
- `folderget` writes an uncompressed tar of the walked files to standard output (names relative to the root, mode 0644/0755, no owner names, links never written) and exits 0. Every refusal happens before the first tar byte and is answered as today (`{"error": …}`, exit 2).

**Interfaces — Produces (transport):**
- `SshTransport.fetch(self, verb: list[str], stdin: bytes, dest: Path, cap: int, timeout: float = 1800) -> None` and the same on `LocalTransport`: runs the verb, streams standard output into `dest` (created 0600), and raises `TransportError` when the exit code is not 0 (with the helper's `error` text when the output parses as its refusal), when more than `cap + 16 MiB` arrives, or on the ssh failures `run` already maps. `dest` is removed on any failure.

- [ ] **Step 1: Failing tests** (`test_teamai_deploy.py`, with `tmp_path` and `monkeypatch` for `Path.home`)

```python
def test_folderinfo_counts_files(tmp_path, run_helper):
    (tmp_path / "a").mkdir(); (tmp_path / "a" / "x.yaml").write_text("12345")
    assert run_helper(["folderinfo"], {"path": str(tmp_path), "cap": 1000}) | {"newest": 0} == \
        {"files": 1, "bytes": 5, "newest": 0, "skipped": 0}

def test_a_link_leaving_the_folder_is_not_sent(tmp_path, run_helper_raw):       # Review Focus 4
    outside = tmp_path / "outside"; outside.mkdir(); (outside / "secret").write_text("s")
    root = tmp_path / "root"; root.mkdir(); (root / "ok").write_text("o")
    (root / "leak").symlink_to(outside); (root / "leak2").symlink_to(outside / "secret")
    names = tar_names(run_helper_raw(["folderget"], {"path": str(root), "cap": 1000}))
    assert names == ["ok"]

@pytest.mark.parametrize("path", ["/", "/etc", "/etc/ssl", "/proc/1", "/var/lib/docker", "relative"])
def test_refused_paths(path, run_helper):
    assert "error" in run_helper(["folderinfo"], {"path": path, "cap": 1000})

def test_the_helpers_own_home_is_refused(tmp_path, monkeypatch, run_helper):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for p in (tmp_path, tmp_path / "packages", tmp_path.parent):
        assert "error" in run_helper(["folderinfo"], {"path": str(p), "cap": 1000})

def test_over_the_cap_is_refused_whole(tmp_path, run_helper_raw):
    (tmp_path / "big").write_bytes(b"x" * 2000)
    code, out = run_helper_raw(["folderget"], {"path": str(tmp_path), "cap": 1000}, with_code=True)
    assert code == 2 and b"over the cap" in out and not out.startswith(b"big")

def test_a_fifo_and_an_unreadable_file_are_skipped_and_counted(tmp_path, run_helper): ...   # skipped == 2
def test_a_path_through_a_link_is_judged_by_where_it_leads(tmp_path, run_helper): ...       # link → /etc refused
```

`test_transport.py`: `fetch` writes the stream to `dest`; a refusal raises `TransportError` with the helper's text and leaves no file; more than the cap raises and leaves no file. `test_setup.py`: the script carries version 3.

- [ ] **Step 2: Run** `scripts/test.sh tests/deployer/test_teamai_deploy.py tests/deployer/test_transport.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.** `main` must not print the JSON result after `folderget` has written the archive: `dispatch` returns a marker for a streamed answer.
- [ ] **Step 4: Run** `scripts/test.sh tests/deployer -q`. Expected: PASS (`servers.py:150` now reports `setup_old` for a helper at 2; update any test that pins 2).
- [ ] **Step 5: Commit** `feat: the server helper can send a listed folder (helper version 3)`

### Task 12: Snapshots on the canvas

**Files:**
- Create: `backend/app/deployer/folders.py`
- Modify: `backend/app/engine/wiring.py` (`wire_mount`), `backend/app/engine/runner.py` (`start` near 653; `storage_mounts` near 341), `backend/app/config.py`, `backend/app/main.py`
- Test: `backend/tests/deployer/test_folders.py`, the wiring and runner tests under `backend/tests/engine/`

**Interfaces — Consumes:** Task 10's store methods and `StorageWire.server`/`.folder`; Task 11's `fetch` and verbs.

**Interfaces — Produces:**
- `folders.snapshot_dir(settings: Settings, server: str, folder: str) -> Path`: `settings.data_dir / "server-folders" / server / folder`. Inside: `files/` (the content) and `state.json` (`{"fingerprint": {...}, "fetched_at": float, "warning": str | None}`).
- `folders.ServerFolders(state)` with `async ensure(server: str, folder: str, cap_bytes: int) -> None`. It never raises for an unreachable server. Steps: look up the server and its folder entry; ask `folderinfo`; if the fingerprint equals the stored one, clear `warning` and return; else `fetch` `folderget` into a temp file beside the snapshot, unpack into `files.new/`, then swap it for `files/` and write `state.json`. Unpacking refuses absolute names, `..` parts and any member that is not a regular file or directory, and counts bytes while unpacking against `cap_bytes`. One `asyncio.Lock` per (server, folder).
  - Server or folder not listed, helper refusal, or over the cap: the snapshot is **removed** and `state.json` holds `{"error": text}` (a stale copy of a folder the owner no longer lists must not keep being used).
  - Server unreachable (`TransportError` from the connection) or helper older than 3 (`row["helper"] < 3`): the snapshot is kept; `warning` becomes `f"server {server} could not be reached: using the copy of {age}"`, or for the old helper `f"server {server}: run its setup step again to read folders (using the copy of {age})"`. With no snapshot, `{"error": …}` with the same first half.
- `Settings.package_folders: dict[str, str] | None = None` (None on the canvas; Task 14 sets it in a package).
- `wire_mount` for `w.kind == "server"`, canvas case (`settings.package_folders is None`): reads `state.json`; `NodeError(f"storage {w.port}: {error}")` when it holds an error or there is no `files/`; otherwise mounts `files/` read-only. `StorageMount.kind` is `"server"`.
- `RunManager.server_folders: ServerFolders | None` (set in `main.py`); `start()` awaits `ensure` once per distinct (server, folder) among the unpacked workflow's `server` Storage nodes before the run begins. In `storage_mounts`, a mounted server folder whose `state.json` has a `warning` calls `self.warn(warning)` once per node run.

- [ ] **Step 1: Failing tests** (`test_folders.py`, with a fake transport whose `run`/`fetch` are scripted)

```python
async def test_first_use_fetches_and_unpacks(state, fake_transport):
    await ServerFolders(state).ensure("srv", "content", 10**9)
    assert (snapshot_dir(state.settings, "srv", "content") / "files" / "embargo.yaml").read_text() == "active: true\n"

async def test_same_fingerprint_fetches_nothing(...):          # fetch called once over two ensures
async def test_changed_fingerprint_replaces_the_copy(...):     # a file gone on the server is gone locally
async def test_unreachable_keeps_the_copy_and_warns(...):      # state.json warning starts "server srv could not be reached"
async def test_unreachable_with_no_copy_is_an_error(...)
async def test_old_helper_says_run_setup_again(...):           # Review Focus 5: row helper == 2 → text contains "run its setup step again"
async def test_a_folder_no_longer_listed_removes_the_copy(...)
async def test_archive_members_that_escape_are_refused(...):   # "../x", "/abs", a symlink member → error, nothing unpacked
async def test_over_the_cap_while_unpacking_is_refused(...)
```

Wiring: `wire_mount` for a server wire returns a read-only mount of `files/`; with an error state it raises `NodeError` carrying the error text.

- [ ] **Step 2: Run** `scripts/test.sh tests/deployer/test_folders.py tests/engine -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test.sh tests/deployer tests/engine tests/nodes -q`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: a Storage on a server folder runs against a snapshot of it`

### Task 13: Packaging and deploying a server Storage

**Files:**
- Modify: `backend/app/packager/check.py:109-112`, `backend/app/packager/build.py`, `backend/app/deployer/entries.py`, `backend/app/deployer/inputs.py`, `backend/app/deployer/ops.py` (`_settings_for`)
- Test: `backend/tests/packager/test_check.py`, `test_build.py`, `backend/tests/deployer/test_inputs.py`, `test_ops.py`

**Interfaces — Produces:**
- Packager: `kind == "server"` is accepted; `kind == "folder"` keeps its refusal text. `manifest["folders"]`: sorted distinct folder names of the flattened workflow's `server` Storages.
- `entries.folder_view(manifest: dict, folder_rows: list[dict]) -> tuple[dict[str, str], list[str]]`: (`{name: path}` for listed names, missing names), over `manifest.get("folders") or []`.
- `DeployInputs.folders: dict[str, str] = {}`.
- `deploy_inputs` problems: `f"folder {name}: not in server {server}'s folders (Settings → Deployed)"` per missing name; for `servers.LOCAL` and a non-empty `manifest["folders"]`: `"this machine has no server folders: deploy this package to a server"`.
- `_settings_for` passes `folders` to `settings_file` (Task 6 already writes the key only when the manifest has folders).

- [ ] **Step 1: Failing tests**

```python
def test_a_server_storage_is_packageable_and_a_folder_one_is_not(...)
async def test_manifest_lists_folder_names(...):          # manifest["folders"] == ["site-content"]
async def test_deploy_refused_for_a_folder_the_server_lacks(...):
    assert "folder site-content: not in server srv's folders (Settings → Deployed)" in e.value.problems
async def test_another_server_with_the_same_folder_name_is_fine(...):   # Storage names "srv", deploy to "other"
async def test_local_target_refuses_server_folders(...)
async def test_deploy_writes_the_folders_into_settings(...):   # body["settings"]["folders"] == {"site-content": "/srv/site/content"}
```

- [ ] **Step 2–4:** run `scripts/test.sh tests/packager tests/deployer -q`: FAIL, implement, PASS.
- [ ] **Step 5: Commit** `feat: a package takes its folders from the server it is deployed to`

### Task 14: The package mounts the server's folder

**Files:**
- Modify: `backend/app/package/home.py`, `backend/app/package/engine.py` (`package_settings`), `backend/app/engine/wiring.py` (`wire_mount`)
- Test: `backend/tests/package/test_server_folders.py`, and one real-sandbox case next to Task 8's

**Interfaces — Produces:**
- `PackageSettings.folders: dict[str, str] = {}` (names by the slug rule, paths absolute).
- `package_settings(...)` returns `Settings(..., package_folders=dict(package.folders))`; its signature gains the `PackageSettings` it needs (it is called once, in `open_engine`).
- `wire_mount` for `w.kind == "server"` when `settings.package_folders is not None`: the path is `settings.package_folders.get(w.folder)`; `NodeError(f"storage {w.port}: folder {w.folder} is not in this package's settings")` when absent; `NodeError(f"storage {w.port}: folder {w.folder} cannot be read on this server")` when the real path is not a readable directory. Mounted read-only; `w.server` is ignored.

- [ ] **Step 1: Failing tests**

```python
async def test_the_package_mounts_the_settings_path(package_with_server_storage, tmp_path):
    # settings.json folders: {"site-content": str(tmp_path / "content")} holding embargo.yaml;
    # node code returns open(inputs["src"] + "/embargo.yaml").read()
    assert out == "active: true\n"

async def test_a_missing_folder_fails_the_node_naming_it(...)
async def test_a_folder_not_in_settings_fails_the_node_naming_it(...)
```

Real sandbox (skip like Task 8's): the mount is read-only inside the node (`open(…, "w")` fails), and a link inside the folder that points to a file outside it cannot be read through (Review Focus 4).

- [ ] **Step 2–4:** run `scripts/test.sh tests/package tests/nodes/test_local_runs.py -q`: FAIL, implement, PASS.
- [ ] **Step 5: Commit** `feat: a package mounts its server's folders read-only`

### Task 15: Frontend for Part B, changelog, eyeball

**Files:**
- Modify: `frontend/src/api/client.ts`, `frontend/src/components/settings/ServerEntries.tsx`, the Storage node's settings component (find with `grep -rn "'folder'" frontend/src --include=*.tsx`), `CHANGELOG.md`
- Test: `frontend/src/test/ServerEntries.test.tsx`, the Storage settings component's test

**Interfaces — Produces:**
- `DeployServer.folders: { name: string; path: string }[]`; `deployerApi.putFolder(server, name, path)`, `deployerApi.deleteFolder(server, name)`.
- `ServerEntries` shows a second list, "Folders" (name, path), with add and remove; same refusal handling.
- Storage settings: the kind choice gains "On a server". Choosing it shows a server picker (from `deployerApi.servers()`), then a folder picker filled from that server's `folders`; the access control is replaced by the text `Read-only`. A server with `state` `setup_old` shows `Run this server's setup step again to read its folders.` With no servers or no folders, a line pointing to Settings → Deployed.

- [ ] **Step 1: Failing tests:** the Folders list adds with `putFolder('srv', 'site-content', '/srv/site/content')`; the Storage settings write `{kind: 'server', server: 'srv', folder: 'site-content', access: 'read'}` and show `Read-only`; switching back to managed clears `server` and `folder`.
- [ ] **Step 2–4:** `scripts/test-web.sh` FAIL, implement, PASS; then `npx tsc --noEmit -p .` and `npm run build`.
- [ ] **Step 5: CHANGELOG**, under Added: `A Storage node can point at a folder on a deploy server, read-only: the canvas runs against a copy of the server's files and a package mounts the folder itself. Servers set up before this need their setup step run once more.`
- [ ] **Step 6: Commit** `feat: Storage on a server folder, and the folders list in Settings → Deployed`
- [ ] **Step 7: Eyeball tasks** (feature `server-folders`): the Folders list adds and removes; a relative path is refused with its reason; the Storage node offers "On a server" and shows Read-only; a server needing setup shows the setup line; a run on the canvas reads a file from the server folder (needs a set-up server: say so in the steps); the deploy dialog names a missing folder.
- [ ] **Step 8: Run everything:** `scripts/test.sh -q` and `scripts/test-web.sh`. Report the totals as printed.

---

## After the plan

The owner's own steps, not tasks: list the server's services and folders in Settings → Deployed; run the server's setup step again (helper 3); pass `~/handoff/teamai-server-services-and-folders/README.md` to the Operator for the `memory-search` version and the Storage switch.

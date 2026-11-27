# Docker Service Volumes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Docker service node mounts Storage as a named Podman volume that keeps its data until the owner deletes it, under a containers-only OS user.

**Architecture:** Containers move from `harness-operator` to a new `harness-containers` user (setup script, `podman.py`). A volume record in TeamAI's data folder (`store/volumes.py`) maps (workflow slug, Storage node id) to a volume name with a random id. Podman volume calls live in `serving/volumes.py`. The Docker node gains `volumes: [{port, path}]` with `storage` input ports, mounts them with `-v`, and watches their size. The workflow API keeps the record across rename, delete and leftover checks. The Storage box shows a container Storage's size, cap and "Delete data".

**Tech Stack:** Python 3.13, FastAPI, asyncio, rootless Podman 5, pydantic; React + zustand; bash setup script.

**Spec:** `docs/superpowers/specs/2026-11-27-docker-volumes-design.md`

## Global Constraints

- Tests only through `scripts/test.sh <path relative to backend/>` and, from `frontend/`, `../scripts/test-web.sh <src/test/file>`. Full runs: `WORKERS=1 scripts/test.sh` and `WORKERS=1 ../scripts/test-web.sh`.
- Commit after each task with the message the task gives, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Stage files by name; never commit `config/models.yaml`.
- CHANGELOG lines (Keep a Changelog, `## [Unreleased]`) for what the owner notices, in the same commit.
- `npm run build` in `frontend/` after frontend changes.
- No real Podman in tests: every Podman call goes through `podman_argv`, which tests replace with `backend/tests/nodes/fake_podman.py`.
- Nothing in TeamAI ever runs `podman volume prune`, `podman system prune` or `podman system reset`.
- Only the owner deletes data: every delete route is `require_owner`; the Operator's MCP tools get nothing new.
- A volume is made only when the record has no entry. A record entry whose volume is gone fails the service; it is never made again empty.

## Review Focus

1. The record names a volume that Podman no longer has (removed by hand, Podman reset): the service fails with the "is missing" message and nothing is created. Test in Task 3.
2. A duplicated Storage box, or a workflow imported from a file, has a new node id or slug with no record: it starts on a new, empty volume and never reaches the original's. Test in Task 3.
3. A workflow renamed after its service ran: the next run mounts the same volume. Test in Task 6.
4. Podman unavailable while deleting a workflow that owns volumes: the delete is refused with the reason, and the workflow and its record stay. Test in Task 6.
5. A size measurement that fails or hangs: the service keeps running and no warning is raised or cleared on that tick. Test in Task 5.

---

### Task 1: Containers run as their own user

**Files:**
- Modify: `backend/app/serving/podman.py`, `backend/app/nodes/builtin/docker_service.py` (imports `OPERATOR_USER`), `scripts/setup-operator-user.sh`, `CHANGELOG.md`
- Test: `backend/tests/serving/test_podman.py`, `backend/tests/operator/test_setup_script.py`

**Interfaces:**
- Produces: `podman.CONTAINERS_USER = "harness-containers"` (replaces `OPERATOR_USER`, which is removed from `podman.py`); `podman_argv(args)` returns `["sudo", "-n", "-u", CONTAINERS_USER, "--", WRAPPER, *args]`; messages name `harness-containers`. `SETUP_HINT` is unchanged.

- [ ] **Step 1: Write the failing tests**

```python
# test_podman.py
def test_podman_argv_goes_through_the_wrapper_as_the_containers_user():
    assert podman_argv(["ps"]) == ["sudo", "-n", "-u", "harness-containers", "--",
                                   "/usr/local/libexec/teamai-podman", "ps"]

# test_setup_script.py
def test_print_sudoers_with_podman_grants_the_wrapper_as_the_containers_user_only(tmp_path):
    lines = print_sudoers("--podman").splitlines()
    assert "someone ALL=(harness-containers) NOPASSWD: /usr/local/libexec/teamai-podman" in lines
    assert not any("(harness-operator)" in l and "teamai-podman" in l for l in lines)

def test_podman_step_makes_the_containers_user_with_its_own_range_and_linger():
    text = SCRIPT.read_text()
    assert "CT_USER=harness-containers" in text
    assert "CT_HOME=/var/lib/harness-containers" in text
    # its own subuid/subgid range (never the operator's), lingering, home 700
    for needle in ('usermod --add-subuids "$SUB_START-$SUB_END" "$CT_USER"',
                   'usermod --add-subgids "$SUB_START-$SUB_END" "$CT_USER"',
                   'loginctl enable-linger "$CT_USER"',
                   'install -d -o "$CT_USER" -g "$CT_USER" -m 700 "$CT_HOME"'):
        assert needle in text
```

Update the existing tests that name `harness-operator` for the wrapper (`test_print_sudoers_with_podman_lists_the_wrapper`, `test_rerun_without_podman_keeps_its_rule_while_the_wrapper_exists`, `test_podman_step_adds_a_range_only_when_the_operator_has_none`) to the containers user.

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/serving/test_podman.py tests/operator/test_setup_script.py`
Expected: FAIL (the rule and argv still name `harness-operator`).

- [ ] **Step 3: Implement**

- `podman.py`: `CONTAINERS_USER`, docstring and messages updated.
- `setup-operator-user.sh`: `CT_USER=harness-containers`, `CT_HOME=/var/lib/harness-containers`. In step 3d (`--podman`): create the system user if missing (`useradd --system --home-dir "$CT_HOME" --create-home --shell /usr/sbin/nologin "$CT_USER"`), home 700, a subuid/subgid range from `next_subid_start` when it has none, `loginctl enable-linger "$CT_USER"`, the wrapper as now. `sudoers_text`: the wrapper rule is `$OWNER ALL=($CT_USER) NOPASSWD: $PODMAN_WRAPPER`; the `$OP_USER` wrapper rule goes. Add a self-check like the existing ones: `harness-operator` cannot run the wrapper as `$CT_USER` (`sudo -u "$OP_USER" sudo -n -u "$CT_USER" true` must fail). Update the header comment.
- CHANGELOG, Changed: `- Docker containers run as their own user, harness-containers, which the Operator cannot reach. Re-run sudo scripts/setup-operator-user.sh --podman once.`

- [ ] **Step 4: Run the tests**

Run: `scripts/test.sh tests/serving tests/operator/test_setup_script.py tests/nodes/test_docker_service.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/serving/podman.py backend/app/nodes/builtin/docker_service.py scripts/setup-operator-user.sh CHANGELOG.md backend/tests/serving/test_podman.py backend/tests/operator/test_setup_script.py
git commit -m "feat: containers run as their own harness-containers user"
```

---

### Task 2: The volume record and the Podman volume calls

**Files:**
- Create: `backend/app/store/volumes.py`, `backend/app/serving/volumes.py`
- Modify: `backend/app/main.py` (`app.state.volumes = VolumeRecord(settings.data_dir / "volumes.json")`), `backend/tests/nodes/fake_podman.py`
- Test: `backend/tests/store/test_volumes.py`, `backend/tests/serving/test_volumes.py`

**Interfaces:**
- Produces, `store/volumes.py`:
  - `class VolumeRecord(path: Path)`, one JSON file `{slug: {storage_node_id: volume_name}}`, written atomically (mkstemp + `os.replace`, mode 600).
  - `get(slug: str, node_id: str) -> str | None`
  - `make(slug: str, node_id: str, install_id: str) -> str`: a new name `teamai-<install_id>-v-<secrets.token_hex(8)>`, recorded; raises `ValueError` when an entry exists.
  - `forget(slug: str, node_id: str) -> None`
  - `for_slug(slug: str) -> dict[str, str]` (node id → name)
  - `rename_workflow(old: str, new: str) -> None` (moves the slug's entries; `ValueError` if `new` has entries)
- Produces, `serving/volumes.py` (all through `podman.podman_argv`, timeout 60 s; `VolumeError(Exception)` on a non-zero exit, a timeout or `OSError`, its message naming the call and stderr's tail):
  - `async def create_volume(name: str, labels: dict[str, str]) -> None`: `volume create --label k=v ... name`
  - `async def volume_exists(name: str) -> bool`: `volume exists name` (exit 0 true, 1 false, else `VolumeError`)
  - `async def volume_bytes(name: str) -> int`: `system df -v --format json`, the entry whose `VolumeName` is `name`, its `Size`; `VolumeError` when absent
  - `async def remove_volume(name: str) -> None`: `volume rm name` (never `-f`); a volume already gone is not an error
- Labels used by callers: `teamai.install`, `teamai.slug`, `teamai.storage`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/store/test_volumes.py
def test_make_records_a_random_name_per_storage_and_never_twice(tmp_path):
    r = VolumeRecord(tmp_path / "volumes.json")
    a = r.make("wf", "s1", "inst")
    assert re.fullmatch(r"teamai-inst-v-[0-9a-f]{16}", a)
    assert r.make("wf", "s2", "inst") != a
    with pytest.raises(ValueError):
        r.make("wf", "s1", "inst")
    assert VolumeRecord(tmp_path / "volumes.json").get("wf", "s1") == a  # survives a reload

def test_rename_moves_entries_and_forget_drops_one(tmp_path):
    r = VolumeRecord(tmp_path / "volumes.json")
    a = r.make("old", "s1", "i")
    r.rename_workflow("old", "new")
    assert r.get("new", "s1") == a and r.for_slug("old") == {}
    r.forget("new", "s1")
    assert r.get("new", "s1") is None

# tests/serving/test_volumes.py (fake podman via monkeypatching podman_argv, as test_docker_service.py does)
async def test_create_exists_size_remove_go_through_the_wrapper(fake_volumes): ...
    # create_volume("v1", {"teamai.slug": "wf"}) logs ["volume","create","--label","teamai.slug=wf","v1"]
    # volume_exists("v1") is True, volume_exists("v2") is False
    # volume_bytes("v1") == the fake's STATE/v1.size (an int written by the test)
    # remove_volume("v1") logs ["volume","rm","v1"]; a second remove is not an error
async def test_a_failing_call_is_a_volume_error_naming_it(fake_volumes): ...
    # STATE/fail-volume makes every volume call exit 125: VolumeError mentions "volume create"
```

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/store/test_volumes.py tests/serving/test_volumes.py`
Expected: FAIL (modules missing).

- [ ] **Step 3: Implement** both modules, and teach `fake_podman.py` `volume create|exists|rm` (state files `<name>.volume`), `system df -v --format json` (sizes from `<name>.size`), and `fail-volume`.

- [ ] **Step 4: Run the tests**

Run: `scripts/test.sh tests/store/test_volumes.py tests/serving/test_volumes.py tests/nodes/test_docker_service.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/store/volumes.py backend/app/serving/volumes.py backend/app/main.py backend/tests/nodes/fake_podman.py backend/tests/store/test_volumes.py backend/tests/serving/test_volumes.py
git commit -m "feat: a record of container volumes and the Podman calls for them"
```

---

### Task 3: The Docker node mounts its volumes

**Files:**
- Modify: `backend/app/nodes/builtin/docker_service.py`, `backend/app/serving/podman.py` (`ContainerSpec.volumes`, `run_args`), `backend/app/engine/runner.py` (split `storage_mounts`), `backend/app/nodes/base.py` (the context protocol), `backend/app/serving/manager.py`
- Test: `backend/tests/nodes/test_docker_service.py`, `backend/tests/serving/test_podman.py`, `backend/tests/engine/test_storage_mounts.py`

**Interfaces:**
- Consumes: Task 2's `VolumeRecord` (reached as `ctx.volumes`, set from `app.state.volumes` the way `ctx.services` is) and `serving/volumes.py`.
- Produces:
  - `class VolumeMount(BaseModel): port: str; path: str` and `DockerConfig.volumes: list[VolumeMount] = []`.
  - `DockerService.ports(config)`: inputs `[Port(v.port, "storage") for v in config.volumes]`, outputs unchanged.
  - `ContainerSpec.volumes: list[tuple[str, str, bool]] = []` (name, container path, writable); `run_args` adds `-v name:path:rw` or `:ro` for each, before `--`.
  - `NodeContext.storage_wires(node_type, config) -> list[StorageWire]`: the approval and wiring checks of today's `storage_mounts`, without mounting; `storage_mounts` calls it and then `wire_mount` as today.
  - `ServiceManager.stop_previous(run_id: str, node_id: str) -> None`: halts and awaits removal of the node's current service, if any.

- [ ] **Step 1: Write the failing tests**

```python
def test_volumes_add_storage_inputs_and_count_in_the_approval():
    cfg = _cfg(volumes=[{"port": "data", "path": "/qdrant/storage"}])
    assert [p.name for p in DockerService().ports(cfg)[0]] == ["data"]
    assert "/qdrant/storage" in DockerService().code_texts(cfg)[0]
    assert "Volume data at /qdrant/storage" in DockerService().approval_summary(cfg)

@pytest.mark.parametrize("vols, words", [
    ([{"port": "data", "path": "qdrant"}], "volume data: the path must be absolute inside the container"),
    ([{"port": "data", "path": "/a"}, {"port": "data", "path": "/b"}], "volume data is listed twice"),
    ([{"port": "data", "path": "/a"}, {"port": "logs", "path": "/a"}], "two volumes share the path /a"),
])
def test_volume_problems(vols, words, podman_ok):
    assert words in DockerService().problems(_cfg(volumes=vols))

def test_run_args_mount_named_volumes_read_write_or_read_only():
    args = run_args(ContainerSpec(..., volumes=[("v1", "/data", True), ("v2", "/seed", False)]), ...)
    assert args[args.index("-v"):args.index("-v") + 4] == ["-v", "v1:/data:rw", "-v", "v2:/seed:ro"]

async def test_the_first_run_makes_the_volume_and_a_later_run_reuses_it(fake, ...):
    # a managed Storage "s1" read-write wired into port "data"; approved; run twice
    # volume create happens once, with labels teamai.install, teamai.slug, teamai.storage=s1;
    # both `run` calls carry "-v <the recorded name>:/qdrant/storage:rw"

async def test_a_recorded_volume_that_is_gone_fails_the_node_and_is_not_made_again(fake, ...):
    # record has s1 -> v, the fake has no v: the node fails with
    # "the data of Storage s1 (volume v) is missing; it is not made again empty"; no `volume create` logged

async def test_a_duplicated_storage_box_gets_a_new_empty_volume(fake, ...):
    # s1 ran once; a copy s2 of it (same config, new id) wired instead: a second, different volume is made

async def test_a_later_iteration_waits_for_the_previous_container_to_go(fake, ...):
    # the node runs again in the same run: the old container's `rm -f` is logged before the new `run -d`

async def test_folder_storage_cannot_be_mounted_in_a_container(fake, ...):
    # kind "folder" wired: the node fails with "storage data: a Docker service can mount only managed Storage"
```

`test_storage_mounts.py`: the existing tests keep passing through `storage_wires` (no change in behaviour for code nodes).

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/nodes/test_docker_service.py tests/serving/test_podman.py`
Expected: FAIL.

- [ ] **Step 3: Implement**

In `DockerService.run`, before `launch()`: `wires = ctx.storage_wires(self, config)` (it raises the waiting-for-approval `NodeError` as for code); refuse a `folder` wire; per wire, `name = ctx.volumes.get(slug, w.storage_id)`; with none, `ctx.volumes.make(...)` then `create_volume(name, labels)`; with one, `volume_exists(name)` or the "is missing" `NodeError`. Then `await ctx.services.stop_previous(ctx.run_id, ctx.node_id)` when `config.volumes` is not empty, and launch with `spec.volumes`. A `VolumeError` becomes a `NodeError` with its message. `approval_summary` appends `Volume <port> at <path>` per entry.

- [ ] **Step 4: Run the tests**

Run: `scripts/test.sh tests/nodes/test_docker_service.py tests/serving tests/engine/test_storage_mounts.py tests/engine/test_wiring.py`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/nodes/builtin/docker_service.py backend/app/serving/podman.py backend/app/engine/runner.py backend/app/nodes/base.py backend/app/serving/manager.py backend/tests/nodes/test_docker_service.py backend/tests/serving/test_podman.py backend/tests/engine/test_storage_mounts.py
git commit -m "feat: a Docker service mounts managed Storage as a named volume that outlives it"
```

---

### Task 4: One Storage, one home

**Files:**
- Modify: `backend/app/engine/graph.py` (cross-node issues), `backend/app/engine/runner.py` (`storage_mounts` refusal), `backend/app/nodes/builtin/docker_service.py` (folder-has-files refusal), `backend/app/api/workflows.py` (record-based issues on the returned workflow, next to the existing warnings at line ~33)
- Test: `backend/tests/engine/test_validate.py`, `backend/tests/engine/test_storage_mounts.py`, `backend/tests/nodes/test_docker_service.py`, `backend/tests/api/test_workflows_api.py`

**Interfaces:**
- Consumes: Task 2's `VolumeRecord.get`, Task 3's `DockerConfig.volumes`.
- Produces: these exact messages (error level, on the Storage node):
  - `a Storage node wired into a Docker service cannot also be wired into code`
  - `a Storage node can be mounted by one Docker service only`
  - on the Docker node: `volume <port>: nothing is wired into it` (error when running, warning when saving, as `missing` is)
  - runtime, code side: `Storage <id> holds a container's data; delete its data first to use it from code`
  - runtime, Docker side: `Storage <id> holds files; delete them first to mount it in a container`

- [ ] **Step 1: Write the failing tests** for each message: a validate test per graph rule; a code node whose wired Storage has a record entry fails at mount with the first runtime message and its managed folder is not created; a Docker node whose managed folder `data/storage/<slug>/<id>` holds a file fails with the second and makes no volume; `GET /workflows/{slug}` returns the code-side message as an issue on the Storage node when the record has an entry and code is wired to it.

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/engine/test_validate.py tests/engine/test_storage_mounts.py tests/nodes/test_docker_service.py tests/api/test_workflows_api.py`
Expected: FAIL.

- [ ] **Step 3: Implement.** Graph rules are pure (wiring only). The two "holds" rules need the record or the folder, so they live where the state is: the runner, the Docker node, and the API's issue list.

- [ ] **Step 4: Run the tests** (same command). Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/engine/graph.py backend/app/engine/runner.py backend/app/nodes/builtin/docker_service.py backend/app/api/workflows.py backend/tests/engine/test_validate.py backend/tests/engine/test_storage_mounts.py backend/tests/nodes/test_docker_service.py backend/tests/api/test_workflows_api.py
git commit -m "feat: a Storage is a container's or code's, never both and never switched silently"
```

---

### Task 5: The size watch warns and keeps running

**Files:**
- Modify: `backend/app/nodes/builtin/docker_service.py` (a watch task owned by `PodmanContainer`, cancelled in its `stop`), `backend/app/serving/manager.py` (`notify` hook), `backend/app/main.py` (`app.state.services.notify` sends Telegram, ignoring `NotPaired`/`TelegramError` as `ticket_notify` does)
- Test: `backend/tests/nodes/test_docker_service.py`

**Interfaces:**
- Consumes: `serving/volumes.volume_bytes`.
- Produces: `SIZE_CHECK_S = 60` in `docker_service.py`; `ServiceManager.notify: Callable[[str, str], Awaitable[None]] | None` (text, slug).
  - Box warning (via `ctx.log(msg, "warning")`): `Storage <title>: <size> used, over its <cap> cap`; under again: `ctx.log("Storage <title> is under its cap again")` at info level.
  - Telegram, once per crossing: `<slug>: Storage <title> is over its cap (<size> of <cap>)`.
  - Sizes as `cap_text` in `api/storage.py` formats them.

- [ ] **Step 1: Write the failing tests** (the watch's interval patched to 0.05 s, sizes from the fake's `<name>.size`):
  - `test_over_the_cap_warns_once_and_the_service_keeps_running`: the size goes above the cap; one warning log and one notify; the container is not stopped; three more ticks over the cap add nothing.
  - `test_back_under_and_over_again_warns_again`.
  - `test_a_failing_or_hanging_measure_changes_nothing`: `fail-volume` set mid-watch; the service keeps running, no warning raised or cleared on those ticks, a log line names the failure.
  - `test_the_watch_ends_with_the_container`: after stop, no more `system df` calls are logged.

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/nodes/test_docker_service.py`
Expected: FAIL.

- [ ] **Step 3: Implement.** Measure once when the service is up, then every `SIZE_CHECK_S`; the cap is the wired Storage node's `cap_gb` at run time.

- [ ] **Step 4: Run the tests** (same command). Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/nodes/builtin/docker_service.py backend/app/serving/manager.py backend/app/main.py backend/tests/nodes/test_docker_service.py
git commit -m "feat: a container Storage over its cap warns on the box and on Telegram and keeps running"
```

---

### Task 6: Rename, delete and leftover names keep the data straight

**Files:**
- Modify: `backend/app/api/workflows.py` (rename step, delete, `_refuse_leftover_storage`), `backend/app/api/storage.py` (two routes)
- Test: `backend/tests/api/test_workflows_api.py`, `backend/tests/api/test_storage_api.py`

**Interfaces:**
- Consumes: Tasks 2 and 3.
- Produces:
  - `GET /workflows/{slug}/volumes` (owner): `[{"node_id", "title", "bytes": int | null}]` for the record's entries (`bytes` null when it cannot be measured).
  - `GET /workflows/{slug}/storage/{node_id}/volume` (same-slug, as `list_files`): `{"bytes": int | null, "cap_bytes": int, "used_by": str | null}` (the wired Docker box's title), 404 when the record has no entry.
  - `DELETE /workflows/{slug}/storage/{node_id}/volume` (owner): removes the volume, then the entry; 409 `LIVE` while the workflow's run or operator is live; 502 with the `VolumeError` message when removal fails (the entry stays).
  - `delete_workflow`: removes each of the slug's volumes first (entry after each success); on the first failure, 502 `could not delete the data of Storage <id>: <reason>` and the workflow is not deleted.
  - Rename: `_move_the_rest` gets a step `volumes still recorded under <old>` calling `rename_workflow`.
  - `_refuse_leftover_storage` also refuses when `for_slug(slug)` is not empty.

- [ ] **Step 1: Write the failing tests**
  - `test_rename_keeps_the_volume_with_the_workflow`: record `old/s1 -> v`; rename `old` to `new`; `get("new","s1") == "v"`; a run of `new` mounts `v` (no create).
  - `test_delete_removes_volumes_then_the_workflow`.
  - `test_delete_is_refused_and_nothing_goes_when_a_volume_cannot_be_removed`: `fail-volume`; 502; the workflow file and the record entry are still there.
  - `test_create_and_import_refuse_a_slug_with_leftover_volumes`.
  - `test_delete_data_is_owner_only_and_refused_while_live`: an operator token gets 403; a live run gets 409; the owner gets 204 and the entry is gone.
  - `test_volume_status_reports_size_cap_and_user`.

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/api/test_workflows_api.py tests/api/test_storage_api.py`
Expected: FAIL.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run the tests** (same command). Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add backend/app/api/workflows.py backend/app/api/storage.py backend/tests/api/test_workflows_api.py backend/tests/api/test_storage_api.py
git commit -m "feat: container data follows a rename, goes only with an owner delete, and blocks a reused name"
```

---

### Task 7: The Storage box and the delete confirmation

**Files:**
- Create: `frontend/src/components/storage/VolumeView.tsx`
- Modify: `frontend/src/components/storage/StorageBody.tsx`, `frontend/src/components/workflowActions.ts`, `frontend/src/api.ts` (three calls), `frontend/src/theme.css`, `CHANGELOG.md`
- Test: `frontend/src/test/StorageView.test.tsx` (or a new `VolumeView.test.tsx`), `frontend/src/test/workflowActions.test.ts`

**Interfaces:**
- Consumes: Task 6's three routes.
- Produces: `api.workflowVolumes(slug)`, `api.storageVolume(slug, nodeId)`, `api.deleteStorageVolume(slug, nodeId)`.

- [ ] **Step 1: Write the failing tests**
  - A Storage box whose node is wired into a `docker_service` input renders `VolumeView`: `Used by <title>`, `<size> of <cap>`, no file list and no `All files` button; over the cap it shows `Over its cap` with class `storage-over`.
  - `Delete data` asks `Delete the data of this Storage (<size>)? It cannot be undone.`; on yes it calls `deleteStorageVolume`; a 409 toasts `Stop the run and the operator first`.
  - `deleteWorkflow` with volumes asks a question that lists each volume as `<title> (<size>)` and says the data goes too; with none, the question is unchanged; a 502 toasts the server's message.

- [ ] **Step 2: Run them to see them fail**

Run (from `frontend/`): `../scripts/test-web.sh src/test/StorageView.test.tsx src/test/workflowActions.test.ts`
Expected: FAIL.

- [ ] **Step 3: Implement.** CHANGELOG, Added: `- A Docker service node can keep its data: wire a Storage node into it and the data stays across restarts until you delete it.`

- [ ] **Step 4: Run the tests, the full frontend suite once, and build**

Run: `../scripts/test-web.sh src/test/StorageView.test.tsx src/test/workflowActions.test.ts`, then `WORKERS=1 ../scripts/test-web.sh`, then `npx tsc -b` and `npm run build`.
Expected: PASS, build OK.

- [ ] **Step 5: Commit, then file eyeball tasks** (path `/?workflow=ai-chat-memory`): the Storage box wired into the Qdrant box shows size, cap and "Used by"; "Delete data" asks with the size; the workflow delete confirmation lists the volume.

```bash
git add frontend/src/components/storage/VolumeView.tsx frontend/src/components/storage/StorageBody.tsx frontend/src/components/workflowActions.ts frontend/src/api.ts frontend/src/theme.css frontend/src/test/StorageView.test.tsx frontend/src/test/workflowActions.test.ts CHANGELOG.md
git commit -m "feat: the Storage box shows a container's data size and cap, and deletes it on request"
```

---

### Task 8: Full verification

- [ ] **Step 1:** `WORKERS=1 scripts/test.sh` — all pass.
- [ ] **Step 2:** from `frontend/`: `WORKERS=1 ../scripts/test-web.sh`, `npx tsc -b`, `npm run build` — all pass.
- [ ] **Step 3:** Manual, on the owner's machine only (not in a cloud session): after `sudo scripts/setup-operator-user.sh --podman` and a backend restart by the owner, `ai-chat-memory`'s Qdrant with a volume keeps a collection across a service stop and start. File it as an eyeball task; never claim it.

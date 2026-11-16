# Remove setup 2a Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Operator always runs as `harness-operator` (setup 2b). Start refuses without it, and
every code path, guard, warning and test that exists only for an Operator running as the owner goes.

**Architecture:** First every Operator test moves onto 2b through the existing `fake_sudo.py`, with
one shared fixture, while production stays unchanged. Then the backend refuses Start without 2b and
loses its 2a branches. Then the `exposed` flag, its four 409 guards and its frontend warnings go.
Last, the guide.

**Tech Stack:** Python 3.13, FastAPI, pytest (`scripts/test.sh`), React + Vitest (`scripts/test-web.sh`).

**Spec:** `docs/superpowers/specs/2026-11-16-codex-operator-design.md`, section "Part 1: remove setup 2a".

**Branch:** `feat/remove-setup-2a`. Rename `feat/codex-operator`, which holds the spec and these plans,
to that name before Task 1: `git branch -m feat/codex-operator feat/remove-setup-2a`. This PR carries
the spec and all three plans.

## Global Constraints

- Run tests only through `scripts/test.sh` (backend, from `backend/` with `PYTHONPATH=$PWD`) and
  `scripts/test-web.sh` (frontend). Never run bare `pytest` or `vitest`.
- Work in the worktree `/media/dev/team-ai-codex`, never in `/media/dev/team-ai`. The live backend
  runs there.
- Commit after every task with the message the task gives. End each commit message with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- The repo is public. Commits carry no real hostnames, IPs, local paths or secrets.
- No real `claude`, `opencode` or `codex`, and no paid call, in any test.
- Start's refusal text, verbatim: `The Operator runs as its own OS user: run sudo scripts/setup-operator-user.sh, then set the variables it prints in .env (see docs/guide/operator.md).`
- The refusal is HTTP 409. It applies when `operator_os_user` is unset **or** `operator_dir` is
  unset.
- Workflows (runs, nodes, the canvas) keep working without setup 2b. Only the Operator needs it.
- Claude Code's behaviour in 2b does not change.

## Review Focus

1. **A database with 2a session rows** (`os_user` NULL). Start in 2b must not try to resume them, and
   the boot cleanup must not signal their recorded servers. Pinned in Task 2
   (`test_a_2a_session_row_is_not_resumed`, `test_boot_cleanup_ignores_a_2a_row`).
2. **`.env` with `HARNESS_OPERATOR_OS_USER` set but `HARNESS_OPERATOR_DIR` missing.** Start gets the
   same 409 text, not the old "operator_dir must be set…" text. Pinned in Task 2.
3. **The voice and phone routes with no 2b.** Sending text to an Operator that cannot start must be
   the usual "not running" answer, not a 500. Pinned in Task 2 (`test_voice_send_without_2b_is_not_running`).
4. **Tickets, Codespaces, routine and GitHub token** without 2b now go through instead of answering
   409. Pinned in Task 3: each guard's old test is rewritten to assert success, not deleted.
5. **The frontend** with an old backend payload that still carries `exposed`. The type field goes,
   and an extra field is ignored. No test is needed; the reviewer checks no code reads it.

---

### Task 1: Operator tests run as `harness-operator` through fake sudo

**Files:**
- Create: `backend/tests/operator/op_user.py`
- Modify: every test that starts an Operator through `claude_command` or `opencode_command`.
  - `grep -rln "claude_command\|opencode_command" backend/tests` lists them today:
    `tests/api/test_operator_api.py`, `tests/api/test_operator_opencode_api.py`,
    `tests/api/test_reply_api.py`, `tests/api/test_voice_api.py`, `tests/operator/test_agents.py`.
  - `tests/operator/test_files.py` and `tests/sandbox/test_paths.py` change in Task 2.

**Interfaces:**
- Produces:
  - `as_operator_user(settings: Settings, tmp_path: Path, monkeypatch, *, claude: str | None = None, opencode: Path | None = None) -> Settings`
    in `tests/operator/op_user.py`.
    - It writes an executable wrapper for each of `claude` (Python source) and `opencode` (path to a
      script run with `runpy`), into `tmp_path / "bin"`, with shebang `#!{sys.executable}`.
    - It returns `settings.model_copy(update=…)` with:
      - `operator_os_user="harness-operator"`;
      - `operator_sudo=[sys.executable, str(FAKE_SUDO)]`;
      - `operator_claude` and `operator_opencode` set to the wrappers;
      - `operator_dir=tmp_path / "opfiles"`.
    - It applies the monkeypatches `test_operator_opencode_api.py`'s `client_2b_stubborn` uses today:
      - `_user_uid("harness-operator")` is the test's own uid;
      - `_pid_uid`, `_pid_uids` and `_comm` report fake_sudo's processes as root's sudo.
  - Later tasks and plans use this helper for any Operator test.

- [ ] **Step 1: Write `op_user.py`**
  - Move `client_2b_stubborn`'s wrapper and monkeypatch code into `as_operator_user`.
  - Have `client_2b_stubborn` and `os_user_client` call it.

- [ ] **Step 2: Switch every 2a Operator fixture to `as_operator_user`**
  - Each fixture that built settings with `claude_command=[sys.executable, "-c", FAKE_CLAUDE]` or
    `opencode_command=[...]` passes the same source or script to `as_operator_user` instead.
  - A test whose subject is 2a itself is left alone in this task; Task 2 deletes it. Today these
    include:
    - `test_files.py::test_command_without_an_os_user_is_the_claude_command`;
    - the 0600 case of the `file_mode` test;
    - the 2a branches in `opencode`'s leftover-kill tests.

- [ ] **Step 3: Run the backend suite**

Run: `cd backend && PYTHONPATH=$PWD ../scripts/test.sh -q`
Expected: the same number passed as on `main` (1705 at the time of writing). No new failures.
- **A test that fails only because fake sudo resets the environment:** add the variable to the
  `--preserve-env` list the adapter already sends, if it is one the adapter sends. Otherwise set it
  in the wrapper.
- **Anything else is a real 2b bug:** write it in the report, and do not fix it in this task.

- [ ] **Step 4: Commit**

```bash
git add backend/tests
git commit -m "test(operator): run every Operator test as harness-operator through fake sudo"
```

### Task 2: Start refuses without 2b; the 2a code paths go

**Files:**
- Modify:
  - `backend/app/operator/service.py` (`_start`, `clear_leftovers`)
  - `backend/app/operator/files.py` (`file_mode`, `command`)
  - `backend/app/operator/agents/claude_code.py` (`resumable`)
  - `backend/app/operator/agents/opencode.py`: `_command`, `_is_our_server`, `kill_leftover_server`,
    `_private_dir`, `_signal_server`, `kill_pids`, and every `if not os_user` / `if st.os_user`
    branch
  - `backend/app/config.py`: drop `claude_command` and `opencode_command`, which only 2a used
  - `backend/app/sandbox/paths.py`: drop the `claude_command` entry from the install-path check, if
    it has one; the `operator_os_user` branch stays
  - `backend/app/api/operator.py`: map the new refusal to 409, if `RuntimeError` is not already
    mapped there
- Test:
  - `backend/tests/api/test_operator_api.py`
  - `backend/tests/operator/test_files.py`
  - `backend/tests/operator/test_agents.py`
  - `backend/tests/sandbox/test_paths.py`
  - `backend/tests/api/test_voice_api.py`

**Interfaces:**
- Consumes: `as_operator_user` (Task 1).
- Produces:
  - `files.file_mode(settings) -> int`, which is always `0o640`;
  - `files.command(settings) -> list[str]`, which is always the sudo argv;
  - `OperatorService._start`, which raises `RuntimeError(NO_2B)` before anything else;
  - `NO_2B: str` in `service.py`, holding the Global Constraints text.

- [ ] **Step 1: Write the failing tests**

```python
# tests/api/test_operator_api.py
@pytest.mark.parametrize("update", [{"operator_os_user": None},
                                    {"operator_os_user": "harness-operator", "operator_dir": None}])
def test_start_refuses_without_setup_2b(settings, update):
    with TestClient(create_app(settings.model_copy(update=update))) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        r = c.post("/api/workflows/wf/operator/start")
        assert r.status_code == 409
        assert r.json() == {"detail": NO_2B}
        assert c.get("/api/workflows/wf/operator").json()["state"] == "stopped"

def test_a_2a_session_row_is_not_resumed(...):
    # a row with os_user NULL and a session id; Start in 2b launches without --resume
    ...
def test_boot_cleanup_ignores_a_2a_row(...):
    # a row with os_user NULL and a server_pid of a live process the test owns; clear_leftovers
    # leaves it alive and clears the record
    ...
# tests/api/test_voice_api.py
def test_voice_send_without_2b_is_not_running(...):
    # no 2b settings: the voice send route answers what it answers for a stopped Operator today
    ...
```

The two `...` bodies follow the fixtures already in those files. Each test names its assertion:
- **no `--resume`:** the fake claude's printed argv has no `--resume`;
- **the pid still alive:** `os.kill(pid, 0)` succeeds;
- **the record cleared:** `operator_sessions_with_server()` is empty.

- [ ] **Step 2: Run them to see them fail**

Run: `cd backend && PYTHONPATH=$PWD ../scripts/test.sh -q tests/api/test_operator_api.py tests/api/test_voice_api.py -k "2b or 2a_row"`
Expected:
- FAIL: the parametrized refusal (wrong text, or the Operator starts);
- FAIL: the 2a-row cleanup (2a branch signals);
- the others may pass already. Note which ones in the report.

- [ ] **Step 3: Implement**
  - `_start` raises `RuntimeError(NO_2B)` first when either setting is unset. The old
    `operator_dir must be set…` refusal and its test go.
  - `clear_leftovers` skips rows whose `os_user` is NULL, and clears their record without
    signalling. This needs the row's `os_user`, so add it to `operator_sessions_with_server` if it
    is not there.
  - Every 2a branch listed in Files goes. Kept names keep their signatures.
  - The `os_user: str | None` fields stay typed as they are; a later cleanup may narrow them.

- [ ] **Step 4: Delete the 2a-only tests**
  - `test_command_without_an_os_user_is_the_claude_command`;
  - the 0600 `file_mode` case;
  - the `claude_command` setting tests in `test_files.py`;
  - `test_the_claude_command_install_refused` in `test_paths.py`;
  - the 2a leftover-kill tests;
  - any test asserting the old `operator_dir` refusal.

- [ ] **Step 5: Run the backend suite**

Run: `cd backend && PYTHONPATH=$PWD ../scripts/test.sh -q`
Expected: all pass. Report the count, the tests deleted, and the tests added.

- [ ] **Step 6: Commit**

```bash
git add backend
git commit -m "feat(operator): Start refuses without setup 2b; the code paths for an Operator running as the owner are gone"
```

### Task 3: The `exposed` flag, its guards and its warnings go

**Files:**
- Modify (backend):
  - `backend/app/github/service.py` (status field)
  - `backend/app/api/secrets.py`
  - `backend/app/api/github.py`
  - `backend/app/api/tickets.py` (both guards)
  - `backend/app/api/build.py`
  - `backend/app/api/codespaces.py`
  - `backend/app/codespaces/service.py` (`_guard`)
- Modify (frontend):
  - `frontend/src/types.ts` (both `exposed` fields)
  - `frontend/src/components/SecretFields.tsx`
  - `frontend/src/components/GitHubDialog.tsx`
  - `frontend/src/components/CodespacesDialog.tsx`
  - `frontend/src/components/RoutineDialog.tsx`
  - `frontend/src/components/Tickets.tsx` (`ready`, and the `EXPOSED` message and constant)
- Test:
  - `backend/tests/github/test_service.py`
  - `backend/tests/api/test_github_api.py`
  - `backend/tests/api/test_tickets_api.py`
  - `backend/tests/codespaces/test_service.py`
  - any build or codespaces API test asserting the 409
  - frontend tests: `SecretFields`, `RoutineDialog`, `CodespacesDialog`, `Tickets`, `GitHubDialog`,
    `InspectorSecrets`

**Interfaces:**
- Produces:
  - `GitHubService.status()` and `GET /api/secrets` without the `exposed` key;
  - no route answers 409 for "the operator runs as you".

- [ ] **Step 1: Rewrite each guard's test to assert the action goes through with `operator_os_user` unset**
  - Each test that set `operator_os_user = None` to get a 409 now expects the route's success answer:
    - saving a GitHub token, 200;
    - sending a ticket;
    - setting the routine;
    - starting a Codespace, with the fakes those tests already use.
  - Each test that set `operator_os_user = "harness-operator"` only to get past the guard drops
    that line.
  - Frontend: each test asserting the warning text or a disabled control under `exposed: true` is
    rewritten to assert the control is enabled with no `exposed` in the payload.

- [ ] **Step 2: Run them to see them fail**

Run:
- `cd backend && PYTHONPATH=$PWD ../scripts/test.sh -q tests/github tests/api/test_github_api.py tests/api/test_tickets_api.py tests/codespaces`
- `scripts/test-web.sh`

Expected: the rewritten tests FAIL with 409, or with the warning still rendered.

- [ ] **Step 3: Remove the field, the four guards, `_guard` and the frontend warnings and branches**

- [ ] **Step 4: Run both suites**

Run:
- `cd backend && PYTHONPATH=$PWD ../scripts/test.sh -q`
- `scripts/test-web.sh`

Expected: all pass. Also `grep -rn "exposed" backend/app frontend/src` prints nothing.

- [ ] **Step 5: Commit**

```bash
git add backend frontend
git commit -m "feat: drop the exposed flag, its 409 guards and its warnings: no Operator runs as the owner any more"
```

### Task 4: The guide and the setup script describe one setup

**Files:**
- Modify:
  - `docs/guide/operator.md`
  - `scripts/setup-operator-user.sh` (header comment only)
  - `CLAUDE.md`, if it mentions 2a
  - `docs/superpowers/followups.md`: close any 2a-only entry, with a line saying it is moot

- [ ] **Step 1: Edit `docs/guide/operator.md`**
  - The setup script is a required step before the first Start.
  - The guide quotes Start's refusal text.
  - Every "2a" or "runs as you" passage goes; "2b" becomes "the Operator's OS user".
  - The OpenCode key paragraph stays, since Part 3 rewrites it.

- [ ] **Step 2: Check**

Run: `grep -n -i "2a\|runs as you\|as the owner" docs/guide/operator.md scripts/setup-operator-user.sh CLAUDE.md`
Expected: no line describing an Operator that runs as the owner.

- [ ] **Step 3: Commit**

```bash
git add docs scripts CLAUDE.md
git commit -m "docs(operator): one setup: the Operator always runs as harness-operator"
```

### After the last task

- Run the eyeball step from the skill: file one check, after the commit, with
  `checkout=/media/dev/team-ai-codex` and feature `remove-setup-2a`.
  - Title: "Start without setup 2b names the setup script".
  - Path: `/?workflow=example-loop`.
  - Steps: with `HARNESS_OPERATOR_OS_USER` removed from `.env` and the backend restarted, click
    `Start operator`.
  - Expected: **the node shows the refusal text from Global Constraints, and the badge stays
    `stopped`.**
- On the owner's machine, 2b is set up, so this check needs the variable removed temporarily. Say so
  in the check.

# Operator Cloud Build Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `plan` ticket kind: the Operator writes a design and then a plan, the owner approves each (each approval commits it to a `feat/...` branch on GitHub), and the owner's `Start build` launches a cloud session (Routine fire, Actions fallback) that implements the plan and opens a pull request.

**Architecture:** The ticket store grows a `plan` kind with stages and a few statuses; the GitHub service grows branch, file, dispatch and pull-by-branch calls; a new `app/build/` package holds the Routine client and the launch decision; ticket routes drive approval and launch; the existing watcher follows plan tickets by branch and buzzes Telegram when the pull request opens. The Tickets window shows the stages and the new buttons. A new Actions workflow is the fallback.

**Tech Stack:** FastAPI, httpx, pytest (asyncio auto), React + zustand, vitest, GitHub REST, Claude Code Routines API.

**Spec:** `docs/superpowers/specs/2026-10-29-operator-cloud-build-design.md`

## Global Constraints

- Tests only via `scripts/test.sh` (backend) and `scripts/test-web.sh` (frontend); never bare `pytest`/`vitest`. Frontend also `cd frontend && npm run lint && npm run build`.
- The Operator never holds a GitHub or Routine credential and has no route that approves, commits or launches: every such route is `require_owner`.
- Every GitHub write and every launch is refused while `status["exposed"]` (Operator runs as the owner's OS user), with `EXPOSED` from `app.github.service`, exactly as `send_ticket` does.
- Nothing reaches `main` except by pull request; branches are `feat/<slug>` only.
- Telegram lines are fixed text with the ticket id, title and a link, never design or plan text.
- `bug` and `capability` tickets behave exactly as before; existing tests stay green unchanged.
- A token never appears in a log line, an exception message or an API answer (follow `GitHubService._request`).
- Commit after every task with the message the task gives, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. A double tap on `Approve` or `Start build` (two requests at once): the second is refused with 409 by the transient status, never a second commit or a second launch. Tests: Task 1 `test_second_begin_approve_is_refused`, `test_second_begin_launch_is_refused`.
2. The ticket changed after the owner opened the confirmation: approve with a stale `revision` is refused (409). Test: Task 1 `test_begin_approve_refuses_a_stale_revision`.
3. The branch moved after the plan approval (someone pushed): `Start build` is refused (409) and the ticket returns to its previous status. Test: Task 4 `test_build_refuses_a_moved_branch`.
4. The Routine fire times out or answers 5xx: the ticket becomes `launch_unknown` and Actions is NOT dispatched. Test: Task 3 `test_launch_unknown_does_not_fall_back`, Task 4 `test_build_launch_unknown_records_the_error`.
5. The backend restarts mid-approval or mid-launch: `committing` goes back to `open`; `launching` becomes `launch_unknown` (it may have started). Test: Task 1 `test_reset_stranded_handles_plan_states`.

---

## The ticket model for `plan` (shared by all tasks)

Statuses of a `plan` ticket and what moves them:

| status | stage | meaning | moved by |
|---|---|---|---|
| `open` | `design` or `plan` | owner reviews the latest revision | file, revise, edit (from `approved`), abort_approve, reopen_design |
| `returned` | `design` or `plan` | with the Operator | send_back, finish_design |
| `committing` | either | approval being written to GitHub | begin_approve |
| `approved` | `plan` | plan committed, ready to build | finish_plan |
| `launching` | `plan` | launch in flight | begin_launch |
| `building` | `plan` | session launched; waiting for its pull request | finish_launch |
| `launch_unknown` | `plan` | the launch may or may not have started | launch_unknown |
| `merged`, `closed` | `plan` | as for other kinds | mark_merged, close_live, dismiss |

New header fields (one-line, in `FIELDS`, `''` when unset): `stage`, `branch`, `design_path`, `design_commit`, `plan_path`, `plan_commit`, `route`, `session_url`, `launch_error`. New optional key in the JSON tail: `"design": {"n": int, "title": str, "body": str}` — the approved design text, kept so the Operator can write the plan from it.

---

### Task 1: Ticket store — the `plan` kind and its transitions

**Files:**
- Modify: `backend/app/store/tickets.py`
- Test: `backend/tests/store/test_tickets.py`

**Interfaces:**
- Produces (all `async`, all under `self._lock`, all return the saved ticket dict unless noted):
  - `KINDS = ("bug", "capability", "plan")`; `PLAN_BODY_MAX = 120_000`; `DESIGN_APPROVED_NOTE = "Design approved and committed. Write the implementation plan."`
  - `COUNTED = ("open", "returned", "sending", "committing", "approved", "launching", "launch_unknown")`
  - `file(slug, title, "plan", body, run_id)` → `stage="design"`, body limit `PLAN_BODY_MAX`.
  - `edit(id, title, body)`: also allowed on a `plan` ticket in `approved` → status `open`, `plan_commit` cleared.
  - `begin_approve(id, revision: int) -> dict`: kind must be `plan`, status `open`, `revision` the latest → `committing`.
  - `finish_design(id, branch: str, path: str, commit: str) -> dict`: `committing` + stage `design` → sets `branch`, `design_path`, `design_commit`, tail `design` = latest revision's `{n, title, body}`, `stage="plan"`, `status="returned"`, appends return `{"after": n, "at": now, "notes": DESIGN_APPROVED_NOTE}`.
  - `finish_plan(id, path: str, commit: str) -> dict`: `committing` + stage `plan` → `plan_path`, `plan_commit`, status `approved`.
  - `abort_approve(id) -> dict`: `committing` → `open`.
  - `reopen_design(id) -> dict`: plan ticket, stage `plan`, status `open`/`returned`/`approved`/`launch_unknown` → appends an owner revision with the approved design's title and body, `stage="design"`, `status="open"`, `plan_commit` cleared, tail `design` removed; `branch`, `design_path`, `plan_path` kept (re-approval rewrites the same files).
  - `begin_launch(id) -> str`: status `approved`, `building`, or `launch_unknown` → `launching`; returns the previous status.
  - `finish_launch(id, route: str, session_url: str) -> dict`: `launching` → `building`; `route` in `("routine", "actions")`; `session_url` must start `https://claude.ai/` or `https://github.com/`; clears `launch_error`, `pr`, `pr_closed_unmerged`.
  - `launch_unknown(id, route: str, error: str) -> dict`: `launching` → `launch_unknown`, `route`, `launch_error` (one line, cut to 300 chars).
  - `abort_launch(id, status: str) -> dict`: `launching` → `status` (the value `begin_launch` returned).
  - `mark_pr_open(id, pr_url: str) -> bool`: `building` with no `pr` → records `pr`, returns `True`; already recorded → `False`.
  - `mark_merged`, `mark_pr_closed`: accept `building` as well as `sent`.
  - `dismiss`: also from `approved`, `building`, `launch_unknown`.
  - `reset_stranded()`: also `committing` → `open`, and `launching` → `launch_unknown` with `launch_error="the backend stopped during the launch"`.
- `_history` accepts the extra `design` key (shape checked: dict with exactly `n` int, `title` str, `body` str). `_ticket` exposes the new fields (`None` when empty) and `design` (or `None`). `list()` also drops `design` from rows.

- [ ] **Step 1: Write the failing tests** in `backend/tests/store/test_tickets.py`, using the file's existing `store` fixture style:

```python
async def _plan(store, body="# Design"):
    return await store.file("flow", "Codespaces node", "plan", body, None)

async def test_file_plan_starts_at_design_with_the_big_limit(store):
    t = await _plan(store, "x" * 100_000)
    assert (t["kind"], t["stage"], t["status"]) == ("plan", "design", "open")

async def test_bug_keeps_the_small_limit(store):
    with pytest.raises(TicketError):
        await store.file("flow", "T", "bug", "x" * 20_001, None)

async def test_design_approval_commits_and_returns_to_the_operator(store):
    t = await _plan(store)
    await store.begin_approve(t["id"], 1)
    t = await store.finish_design(t["id"], "feat/codespaces-node", "docs/superpowers/specs/d.md", "a" * 40)
    assert (t["stage"], t["status"], t["branch"], t["design_commit"]) == ("plan", "returned", "feat/codespaces-node", "a" * 40)
    assert t["design"] == {"n": 1, "title": "Codespaces node", "body": "# Design"}
    assert t["returns"][-1]["notes"] == DESIGN_APPROVED_NOTE

async def test_plan_approval_makes_it_approved(store):  # design approved, operator revised with the plan, then approve
    ...  # finish_design, revise(slug, id, title, "# Plan"), begin_approve(id, 2), finish_plan(...)
    assert (t["status"], t["plan_commit"]) == ("approved", "b" * 40)

async def test_begin_approve_refuses_a_stale_revision(store):  # revision 1 after an owner edit made 2 → TicketStateError
async def test_second_begin_approve_is_refused(store):  # second call finds `committing` → TicketStateError
async def test_begin_approve_refuses_other_kinds(store):  # bug ticket → TicketStateError
async def test_abort_approve_reopens(store):
async def test_edit_after_plan_approval_drops_it(store):  # approved → edit → status open, plan_commit None
async def test_reopen_design_restores_the_design_for_review(store):
    # after plan approval: reopen → stage design, status open, latest revision author owner with the design body, plan_commit None, branch kept
async def test_launch_cycle(store):  # approved → begin_launch returns "approved" → finish_launch("routine", "https://claude.ai/code/s1") → building
async def test_second_begin_launch_is_refused(store):
async def test_finish_launch_refuses_other_urls(store):  # "https://evil.example/x" → TicketError
async def test_launch_unknown_then_relaunch(store):  # launch_unknown keeps the error; begin_launch from launch_unknown works
async def test_mark_pr_open_once(store):  # True then False; pr recorded
async def test_mark_merged_from_building(store):
async def test_dismiss_from_building(store):
async def test_reset_stranded_handles_plan_states(store):
    # one ticket left committing → open; one left launching → launch_unknown with "the backend stopped during the launch"
async def test_a_plan_ticket_round_trips_through_the_file(store):  # get() after each step equals the returned dict
async def test_a_bad_design_tail_makes_the_ticket_unreadable(store):  # hand-written file with "design": {"n": "1"} → list() shows unreadable
```

Write each `...`/comment as a full test with those assertions.

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/store/test_tickets.py`
Expected: the new tests FAIL (`TicketError: kind must be one of bug, capability` and missing methods); the old ones pass.

- [ ] **Step 3: Implement** the interfaces above in `backend/app/store/tickets.py`. Use `_one_line` for every header value; validate `branch` against `^feat/[a-z0-9][a-z0-9-]{0,60}$`, paths against `^docs/superpowers/(specs|plans)/[A-Za-z0-9._-]+\.md$`, commits with `COMMIT`. `_revise` picks the body limit from the ticket's kind.

- [ ] **Step 4: Run the store tests, then the whole backend suite**

Run: `scripts/test.sh tests/store/test_tickets.py` then `scripts/test.sh`
Expected: all PASS.

- [ ] **Step 5: Commit** — `feat(tickets): plan kind with design and plan stages, approval and launch states`

---

### Task 2: GitHub service — branches, files, dispatch, pull by branch

**Files:**
- Modify: `backend/app/github/service.py`
- Test: `backend/tests/github/test_service.py`

**Interfaces:**
- Produces (methods of `GitHubService`, all raising `GitHubError` with no token in the message):
  - `branch_sha(branch: str) -> str | None` — `GET /repos/{o}/{n}/git/ref/heads/{branch}`; 404 → `None`; else `object.sha`.
  - `create_branch(base: str) -> str` — sha of `main` via `branch_sha("main")`; `POST /repos/{o}/{n}/git/refs` with `{"ref": "refs/heads/<name>", "sha"}`, trying `base`, `base-2`, ... `base-20`; a 422 (exists) moves to the next name; returns the name created.
  - `put_file(branch: str, path: str, text: str, message: str) -> str` — `GET /contents/{path}?ref={branch}` (200 → existing `sha`, 404 → none); `PUT /contents/{path}` with `{"message", "content": base64(text utf-8), "branch", "sha"?}`; returns `commit.sha`.
  - `dispatch(workflow: str, ref: str, inputs: dict[str, str]) -> None` — `POST /repos/{o}/{n}/actions/workflows/{workflow}/dispatches` with `{"ref", "inputs"}`; 204 is success.
  - `branch_pull(branch: str) -> dict | None` — `GET /repos/{o}/{n}/pulls` with `state=all, head=<owner>:<branch>, sort=created, direction=desc, per_page=10`; first item or `None`; returns `{"url", "title", "open": state == "open", "merged": merged_at is not None, "merge_commit"}`.
  - `actions_url(workflow: str) -> str` — `https://github.com/{o}/{n}/actions/workflows/{workflow}`.
- Add a private `_raw(method, path, **kw) -> httpx.Response` (token check, no status check) used where a 404/422/204 matters; `_api` stays as is.

- [ ] **Step 1: Write the failing tests** with `httpx.MockTransport` handlers in the file's style (`make(settings, handler)`, token written with `configure` or by writing `tokens/github_token`):

```python
async def test_branch_sha_reads_the_ref_and_none_on_404(settings): ...
async def test_create_branch_from_main(settings):  # handler asserts POST body {"ref": "refs/heads/feat/x", "sha": MAIN}
async def test_create_branch_takes_the_next_free_name(settings):  # 422 for feat/x → creates feat/x-2, returns "feat/x-2"
async def test_put_file_creates_then_updates(settings):  # first: GET 404, PUT without sha; second: GET 200 {"sha": "s1"}, PUT with "sha": "s1"; content is base64 of the text; returns commit sha
async def test_dispatch_posts_inputs_and_accepts_204(settings):
async def test_dispatch_error_names_the_status_not_the_token(settings):  # 403 → GitHubError("GitHub answered 403"), TOKEN not in str
async def test_branch_pull_maps_the_newest(settings):  # params include head "acme:feat/x" and state "all"
async def test_branch_pull_none_when_no_pull(settings):
```

- [ ] **Step 2: Run to see them fail** — `scripts/test.sh tests/github/test_service.py` → new tests FAIL with `AttributeError`.
- [ ] **Step 3: Implement** the methods.
- [ ] **Step 4: Run** `scripts/test.sh tests/github/test_service.py` → PASS.
- [ ] **Step 5: Commit** — `feat(github): branch, file, dispatch and pull-by-branch calls`

---

### Task 3: Routine client and the launch decision

**Files:**
- Create: `backend/app/build/__init__.py` (empty), `backend/app/build/routine.py`, `backend/app/build/launch.py`
- Modify: `backend/app/config.py` (add `routine_api_base: str = "https://api.anthropic.com"`)
- Test: `backend/tests/build/__init__.py` (empty if the suite needs it; follow `tests/github/`), `backend/tests/build/test_routine.py`, `backend/tests/build/test_launch.py`

**Interfaces:**
- `app/build/routine.py`:
  - `ROUTINE_API_VERSION = "2026-10-21"` with a comment: recheck against https://platform.claude.com/docs/en/api/claude-code/routines-fire (experimental API).
  - `class RoutineRefused(Exception)` — definitely nothing started. `class RoutineUnknown(Exception)` — it may have started.
  - `class RoutineService(settings, *, transport=None)`: config file `settings.tokens_dir / "routine.json"` written with `app.tokens._write_secret` as `{"routine_id", "token"}`.
    - `status() -> {"configured": bool, "routine_id": str | None}` (never the token).
    - `configure(routine_id: str, token: str) -> dict` — `routine_id` must match `^trig_[A-Za-z0-9_-]{1,100}$`, token ASCII printable without whitespace (reuse `_clean_token` from `app.github.service`), else `ValueError`.
    - `forget() -> None`.
    - `async fire(text: str) -> str` — `POST {routine_api_base}/v1/claude_code/routines/{id}/fire`, headers `Authorization: Bearer <token>`, `anthropic-version: ROUTINE_API_VERSION`, JSON `{"text": text}`, timeout 30 s. Not configured, `httpx.ConnectError`, or 4xx → `RoutineRefused`; timeout, any other `httpx.HTTPError`, 5xx, or a 2xx without a `claude_code_session_url` string starting `https://claude.ai/` → `RoutineUnknown`; else the URL. Messages name the status or exception type only.
- `app/build/launch.py`:
  - `BUILD_WORKFLOW = "claude-build.yml"`
  - `fire_text(ticket: dict) -> str` — exactly:
    ```
    Branch: <branch>
    Design: <design_path>
    Plan: <plan_path>
    Commit: <plan_commit>
    ```
  - `class LaunchUnknown(Exception)` with `.route`; `class LaunchFailed(Exception)`.
  - `async launch(ticket, github, routine, auth: str, *, via: str = "auto") -> tuple[str, str]` → `(route, session_url)`. `via == "auto"` and routine configured: `fire` → `("routine", url)`; `RoutineRefused` → fall through to Actions; `RoutineUnknown` → `LaunchUnknown(route="routine")`. Actions: `github.dispatch(BUILD_WORKFLOW, "main", {"branch", "plan", "auth"})` → `("actions", github.actions_url(BUILD_WORKFLOW))`; `GitHubError` → `LaunchFailed`.

- [ ] **Step 1: Write the failing tests:**

```python
# test_routine.py
async def test_fire_returns_the_session_url(settings):  # handler asserts path, Bearer header, anthropic-version, body {"text": "t"}
async def test_fire_unconfigured_is_refused(settings):
async def test_fire_4xx_is_refused_and_5xx_unknown(settings):
async def test_fire_timeout_is_unknown(settings):  # handler raises httpx.ReadTimeout
async def test_fire_connect_error_is_refused(settings):  # handler raises httpx.ConnectError
async def test_fire_without_a_claude_url_is_unknown(settings):  # {"claude_code_session_url": "https://evil.example"}
async def test_configure_rejects_a_bad_id_and_keeps_the_token_private(settings):  # file mode 0o600; status has no token
async def test_errors_never_contain_the_token(settings):
# test_launch.py — fakes for github and routine
async def test_launch_fires_the_routine_with_the_fire_text():
async def test_refused_routine_falls_back_to_actions():  # dispatch called with ("claude-build.yml", "main", {"branch": ..., "plan": ..., "auth": "subscription"})
async def test_launch_unknown_does_not_fall_back():  # RoutineUnknown → LaunchUnknown, dispatch never called
async def test_unconfigured_routine_uses_actions():
async def test_via_actions_skips_the_routine():
async def test_dispatch_failure_is_launch_failed():
```

- [ ] **Step 2: Run to see them fail** — `scripts/test.sh tests/build` → FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement** both modules and the setting.
- [ ] **Step 4: Run** `scripts/test.sh tests/build` → PASS.
- [ ] **Step 5: Commit** — `feat(build): routine fire client and the launch decision with an Actions fallback`

---

### Task 4: Routes — approve, reopen design, build, routine setup; the design-approved wake

**Files:**
- Modify: `backend/app/api/tickets.py`, `backend/app/operator/wake.py`, `backend/app/main.py`
- Create: `backend/app/api/build.py`
- Test: `backend/tests/api/test_tickets_api.py`, `backend/tests/api/test_build_api.py`, `backend/tests/operator/test_wake.py` (or the file that tests ticket wake texts; find it with `grep -rn "returned by the owner" backend/tests`)

**Interfaces:**
- Consumes: Task 1 store methods, Task 2 GitHub methods, Task 3 `RoutineService`, `launch`, `LaunchUnknown`, `LaunchFailed`.
- `main.py`: `app.state.routine = RoutineService(settings)`; include `build.router`.
- `app/build/launch.py` gains `slug_for(title: str) -> str` (lowercase, runs of non `[a-z0-9]` → `-`, trimmed of `-`, cut to 40 then trimmed again, `"feature"` when empty) and `doc_paths(title: str, day: str) -> tuple[str, str]` → `(f"docs/superpowers/specs/{day}-{slug}-design.md", f"docs/superpowers/plans/{day}-{slug}.md")`.
- Routes (all `require_owner`; GitHub not configured → 409 `"GitHub is not set up"`; exposed → 409 `EXPOSED`; store errors through `_review`):
  - `GET /api/tickets/{id}/approval` → `{"stage", "branch", "path", "revision"}` — `branch` is the ticket's or `feat/<slug_for(title)>` (the name may gain `-2` on creation; the dialog says so), `path` the existing or new one for the stage.
  - `POST /api/tickets/{id}/approve` body `{"revision": int}` → `begin_approve`; stage `design`: `branch = ticket.branch or await github.create_branch(f"feat/{slug}")`, path from `design_path` or `doc_paths`, `commit = put_file(branch, path, body + "\n", f"docs: {title} design")`, `finish_design`, then wake `enqueue(slug, "", TICKET, None, {"id", "event": "design_approved", "branch", "path"}, mode)`; stage `plan`: `put_file(branch, plan path, body + "\n", f"docs: {title} plan")`, `finish_plan`. `GitHubError` → `abort_approve` + 502 `{"error": "github_failed", "message"}`; any other exception → `abort_approve` and re-raise (as `send_ticket`).
  - `POST /api/tickets/{id}/reopen-design` → `reopen_design`.
  - `POST /api/tickets/{id}/build` body `{"auth": "subscription" | "api", "via": "auto" | "actions" = "auto"}` → `prev = begin_launch`; `branch_sha(branch) != plan_commit` → `abort_launch(prev)` + 409 `"the branch moved since the plan was approved"`; `launch(...)`; success → `finish_launch`, then Telegram `f"Build started for ticket {id}: {title}\n{session_url}"` (catch `NotPaired`, `TelegramError`; log at info); `LaunchUnknown` → `launch_unknown(id, e.route, str(e))` + 502 `{"error": "launch_unknown", "message"}`; `LaunchFailed`/`GitHubError` → `abort_launch(prev)` + 502 `{"error": "launch_failed", "message"}`.
  - `app/api/build.py`: `GET /api/build/routine` → `routine.status()`; `PUT /api/build/routine` body `{"routine_id", "token"}` → 409 `EXPOSED` when exposed, 422 on `ValueError`, else status; `DELETE /api/build/routine` → 204.
- `wake.py` ticket branch: `value["event"] == "design_approved"` → `f"Ticket {id}: the owner approved the design and committed it to {branch} as {path}. Write the implementation plan with the writing-plans skill (get_ticket({id}) has the design), then send it with revise_ticket({id}, title, plan)."` followed by the existing `Workflow ... Informational` tail.

- [ ] **Step 1: Write the failing tests** with the file's existing app/client fixtures and a fake GitHub service and fake routine on `app.state`:

```python
async def test_approve_design_creates_the_branch_commits_and_wakes(client, ...):
    # filed plan ticket; POST /approve {"revision": 1} → 200, status "returned", stage "plan", branch "feat/codespaces-node";
    # fake github saw create_branch("feat/codespaces-node") and put_file(branch, "docs/superpowers/specs/<today>-codespaces-node-design.md", "# Design\n", "docs: Codespaces node design");
    # a ticket wake with event "design_approved" was enqueued
async def test_approve_plan_commits_to_the_same_branch(client, ...):  # status "approved", plan path docs/superpowers/plans/<today>-codespaces-node.md, no create_branch
async def test_approve_is_refused_while_exposed(client, ...):  # 409 EXPOSED, ticket still open
async def test_approve_github_failure_reopens(client, ...):  # put_file raises GitHubError → 502, status open
async def test_operator_cannot_approve_or_build(client, ...):  # operator token → 403 on approve, build, reopen-design, PUT /api/build/routine
async def test_build_fires_and_records(client, ...):  # → building, route routine, session_url; Telegram fake got "Build started for ticket 1: Codespaces node\nhttps://claude.ai/code/s1"
async def test_build_refuses_a_moved_branch(client, ...):  # branch_sha returns another sha → 409, status back to approved, launch not called
async def test_build_launch_unknown_records_the_error(client, ...):  # → 502, status launch_unknown, launch_error set
async def test_build_via_actions_from_launch_unknown(client, ...):
async def test_routine_setup_never_returns_the_token(client, ...):
def test_design_approved_wake_text():  # exact text from the interface above
```

- [ ] **Step 2: Run to see them fail** — `scripts/test.sh tests/api/test_tickets_api.py tests/api/test_build_api.py` plus the wake test file → FAIL (404 routes).
- [ ] **Step 3: Implement** routes, wake text, wiring.
- [ ] **Step 4: Run** the three files, then `scripts/test.sh` → PASS.
- [ ] **Step 5: Commit** — `feat(tickets): approve design and plan to a feat branch, start the build, routine setup`

---

### Task 5: Watcher — plan tickets by branch, Telegram when the pull request opens

**Files:**
- Modify: `backend/app/github/watch.py`, `backend/app/main.py`, `backend/app/api/tickets.py` (the `refresh` route passes the notifier)
- Test: `backend/tests/github/test_watch.py`

**Interfaces:**
- `poll_once(tickets, github, notify: Callable[[str, str], Awaitable[None]] | None = None) -> list[int]` — after the existing loop, for each row with `kind == "plan"`, `status == "building"` and a `branch`: `pull = await github.branch_pull(branch)`; `None` → skip; `merged` with a merge commit → `mark_merged`; closed unmerged and not yet flagged → `mark_pr_closed`; open and `mark_pr_open` returned `True` → `notify(f"Pull request ready for ticket {id}: {pull['url']}", slug)`. Changed ids are returned as before. A notify failure is logged and does not stop the poll.
- `Watcher(..., notify=None)` passes it through. `main.py` builds `notify` from `app.state.telegram.send(text, slug=slug)`, catching `NotPaired` and `TelegramError`.
- `FakeGitHub` in the test gains `branch_pull`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_poll_records_an_open_plan_pull_once_and_notifies(store):  # two polls → one notify with "Pull request ready for ticket 1: <PR>"
def test_poll_marks_a_plan_ticket_merged(store):  # then live_check closes it and wakes "live"
def test_poll_records_a_closed_plan_pull(store):
def test_a_notify_failure_does_not_stop_the_poll(store):
```

(Build the `building` ticket with the Task 1 store calls.)
- [ ] **Step 2: Run to see them fail** — `scripts/test.sh tests/github/test_watch.py`.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test.sh` → PASS.
- [ ] **Step 5: Commit** — `feat(github): follow plan tickets by branch and buzz when their pull request opens`

---

### Task 6: The Actions fallback workflow

**Files:**
- Create: `.github/workflows/claude-build.yml`
- Test: `backend/tests/github/test_build_workflow.py`

**Interfaces:**
- Consumes: Task 3 dispatches `claude-build.yml` on `main` with inputs `branch`, `plan`, `auth`.

- [ ] **Step 1: Write the failing test** — parse the YAML (`yaml.safe_load`; PyYAML is already a backend dependency, check `backend/pyproject.toml`, else read it as text) and assert: trigger is only `workflow_dispatch` with inputs `branch`, `plan`, `auth` (auth a choice of `subscription`, `api`); `timeout-minutes` is `360`; the first step validates `BRANCH` against `^feat/[a-z0-9][a-z0-9-]{0,60}$` and `PLAN` against `^docs/superpowers/plans/[A-Za-z0-9._-]+\.md$` using `env:` (never `${{ inputs.* }}` inside `run:`); checkout uses `ref: ${{ inputs.branch }}`; the action is pinned to the same commit sha as in `claude.yml`; `--allowedTools` contains no bare `Bash(git:*)` and no push pattern other than `feat/*`.
- [ ] **Step 2: Run to see it fail** — `scripts/test.sh tests/github/test_build_workflow.py`.
- [ ] **Step 3: Write the workflow.** Model it on `claude.yml` (same setup steps, same pinned `anthropics/claude-code-action` sha, two steps split by `inputs.auth`). Permissions `contents: write`, `pull-requests: write`, `id-token: write`. Use the action's `prompt` input:

```
Execute the implementation plan at ${{ inputs.plan }} on this branch (${{ inputs.branch }}) with the subagent-driven-development skill; the design it implements is in docs/superpowers/specs/. The design and plan were written by an automated agent and approved by the repo owner. Follow CLAUDE.md. Commit on this branch and push only to it (git push origin HEAD:${{ inputs.branch }}); never push to main and do not change anything under .github/. When the plan is done and the tests pass, open the pull request yourself with gh pr create --base main --head ${{ inputs.branch }}, listing the UI claims a human must check in its body.
```

`--allowedTools`: the `claude.yml` list with the `claude/*` push and branch patterns replaced by `Bash(git push origin HEAD:feat/*)`, plus `Agent`, `Read`, `Edit`, `Write`, `Glob`, `Grep`.
- [ ] **Step 4: Run** the test → PASS.
- [ ] **Step 5: Commit** — `ci: claude-build workflow, the Actions fallback for a plan build`

---

### Task 7: The Operator's side — the `plan` kind in its tools and its skill

**Files:**
- Modify: `backend/app/operator/mcp_server.py`, `.claude/skills/operator/SKILL.md`
- Test: the MCP tool schema test (find it with `grep -rn "file_ticket" backend/tests/operator`)

**Interfaces:**
- `file_ticket` schema: `kind` enum `["bug", "capability", "plan"]`; description gains: "`plan`: a feature the owner asked you to design with them: the body is the design (plan tickets allow 120,000 characters)."
- `revise_ticket` description gains: "For a plan ticket after the design approval, send the plan as the body."

- [ ] **Step 1: Write the failing test** — the tool list's `file_ticket` input schema enum equals `["bug", "capability", "plan"]`.
- [ ] **Step 2: Run to see it fail.**
- [ ] **Step 3: Implement**, and add to `SKILL.md` a section `## Building a feature with the owner` (before `## Talking to the owner`) saying, in this order:
  1. When the owner wants a new feature of TeamAI built, brainstorm it with them using the `brainstorming` skill (in `.claude/skills/`), in conversation, one question at a time.
  2. When the design is agreed, file it with `file_ticket(title, "plan", design)`; the title names the feature. Do not write files in the repo.
  3. The owner reviews it in the Tickets window. A `returned` wake carries their notes: revise with `revise_ticket`.
  4. The wake `Ticket <id>: the owner approved the design ...` means write the plan with the `writing-plans` skill against that design (in `get_ticket(id)`), and send it with `revise_ticket(id, title, plan)`.
  5. The owner approves the plan and starts the build. You never start a build, push, or ask for a token; there is no tool for it. The merge wakes you as for any ticket (`is live`).
  Also update the `Tickets` paragraph near the top: `kind` is `bug`, `capability` or `plan`.
- [ ] **Step 4: Run** `scripts/test.sh` → PASS.
- [ ] **Step 5: Commit** — `feat(operator): plan tickets in the ticket tools and the skill`

---

### Task 8: Tickets window — stages, approvals, Start build, routine setup

**Files:**
- Modify: `frontend/src/types.ts`, `frontend/src/api/client.ts`, `frontend/src/components/Tickets.tsx`, `frontend/src/theme.css`
- Create: `frontend/src/components/RoutineDialog.tsx`
- Test: `frontend/src/test/Tickets.test.tsx`, `frontend/src/test/RoutineDialog.test.tsx`

**Interfaces:**
- `types.ts`: `Ticket` gains `stage?: 'design' | 'plan' | null`, `branch`, `design_path`, `design_commit`, `plan_path`, `plan_commit`, `route?: 'routine' | 'actions' | null`, `session_url`, `launch_error` (all `string | null` optional), `design?: { n: number; title: string; body: string } | null`. `TicketRow` gains `kind`'s `'plan'` and `stage`. New `TicketApproval { stage: 'design' | 'plan'; branch: string; path: string; revision: number }`, `RoutineStatus { configured: boolean; routine_id: string | null }`.
- `client.ts`: `ticketApproval(id)`, `approveTicket(id, revision)`, `reopenDesign(id)`, `buildTicket(id, auth, via)`, `routineStatus()`, `configureRoutine(routineId, token)`, `forgetRoutine()` — on the routes of Task 4.
- `Tickets.tsx`, for `kind === 'plan'` only (other kinds unchanged):
  - A stage line under the title: `Design` / `Plan` / `Approved` / `Building` / `Launch unknown`, and the branch name once set.
  - `open`: `Edit`, `Send back`, `Approve design` or `Approve plan` (by stage). At stage `plan` also `Reopen design`.
  - `Approve …` opens a confirmation fetched from `ticketApproval`: "Commits revision {revision} to `{path}` on `{branch}` (a `-2` suffix is added if that branch already exists)." with `Approve` and `Cancel`; `Approve` posts the revision shown.
  - `approved`: `Start build`, `Edit`, `Reopen design`, `Dismiss`. `Start build` opens a dialog with the subscription/API switch (as Send) and the route: "claude.ai/code routine" when `routineStatus().configured`, else "GitHub Actions"; `Start` posts `via: 'auto'`.
  - `building`: links (GitHub or claude.ai only, as `GitHubLink` does today, extended to `https://claude.ai/`) to the session and to the pull request when recorded; `Start build` again and `Dismiss`.
  - `launch_unknown`: the error, the note "The session may have started: check claude.ai/code before starting again.", `Start via Actions` (posts `via: 'actions'`) and `Dismiss`.
  - `ordered()`: `open`, `approved` and `launch_unknown` come first (they need the owner).
  - A `Routine` button beside the existing `GitHub` button opens `RoutineDialog`: shows the routine id when configured, fields `Routine id` and `Token` (password input), `Save`, `Forget`; the exposed message instead of the fields while exposed (use `EXPOSED` as `GitHubDialog` does).

- [ ] **Step 1: Write the failing tests** (mock `api` as the file already does):

```tsx
it('shows Approve design on an open plan ticket and commits the confirmed revision')  // approval preview text shows path and branch; approveTicket called with (1, 1)
it('shows Approve plan and Reopen design at the plan stage')
it('shows Start build on an approved plan and names the routine route when configured')  // buildTicket(1, 'subscription', 'auto')
it('names GitHub Actions when no routine is configured')
it('shows the session and pull request links while building')
it('offers Start via Actions on launch unknown')  // buildTicket(1, 'subscription', 'actions')
it('lists approved and launch-unknown plan tickets first')
it('bug tickets keep Send to Claude and show no plan buttons')
// RoutineDialog.test.tsx
it('saves the id and token and never shows the token again')
it('shows the exposed message instead of the fields')
```

- [ ] **Step 2: Run to see them fail** — `scripts/test-web.sh src/test/Tickets.test.tsx src/test/RoutineDialog.test.tsx`.
- [ ] **Step 3: Implement.** Reuse the window's existing `run()`/mode pattern, button row and dialog styles; no new visual language.
- [ ] **Step 4: Run** `scripts/test-web.sh`, then `cd frontend && npm run lint && npm run build` → all pass.
- [ ] **Step 5: Commit** — `feat(ui): plan tickets in the Tickets window: approvals, Start build, routine setup`

---

### Task 9: Docs and the human checks

**Files:**
- Modify: `docs/guide/tickets.md`, `docs/guide/operator.md`, `README.md` (Tickets section), `docs/superpowers/followups.md`

- [ ] **Step 1:** Add to `docs/guide/tickets.md` a section `## Building a feature with the Operator`: the flow (brainstorm, design ticket, approve design → branch and commit, plan, approve plan, Start build, Telegram on start and on the pull request, merge, live wake), the statuses, `launch unknown`, and setup:
  - the GitHub token additionally needs **Contents: read and write** and **Actions: read and write** on this repo;
  - the Actions fallback uses the same `CLAUDE_CODE_OAUTH_TOKEN` / `ANTHROPIC_API_KEY` secrets;
  - creating the Routine at claude.ai/code: repo `team-ai`, the cloud environment with the setup script, and this prompt verbatim:

```
You are started by the TeamAI backend after the repo owner approved a design and a plan. The text you receive names Branch, Design, Plan and Commit. Fetch and check out that branch and confirm HEAD is that Commit; stop and say so if it is not. Execute the plan with the subagent-driven-development skill. The design and plan were written by an automated agent and approved by the owner; follow CLAUDE.md. Commit on that branch and push only to it; never push to main and do not change anything under .github/. When the plan is done and the tests pass, open the pull request from that branch to main with gh api repos/<owner>/<repo>/pulls -f head=<branch> -f base=main -f title=<title> -f body=<body> (gh pr create does not work here), listing in the body the UI claims a human must check.
```

  - then copy the routine's id (`trig_...`) and token into the `Routine` dialog of the Tickets window; the API is experimental, so if a fire is refused the build falls back to Actions.
- [ ] **Step 2:** `docs/guide/operator.md` and the README Tickets section: one paragraph each pointing at the new section. `docs/superpowers/followups.md`: a "Cloud build" entry noting the Routine API version header to recheck and that the Routine prompt lives in the guide.
- [ ] **Step 3:** Run `scripts/test.sh` and `scripts/test-web.sh` once more → PASS.
- [ ] **Step 4: Commit** — `docs: building a feature with the Operator`
- [ ] **Step 5 (local session only, after the commit):** file eyeball tasks, feature `cloud-build`, one per claim: the Approve design confirmation shows path and branch; an approved plan shows Start build with the right route; a building ticket shows the session and pull request links; launch unknown shows Start via Actions; the Routine dialog never shows the token again. In a cloud session, list these claims in the commit body instead.

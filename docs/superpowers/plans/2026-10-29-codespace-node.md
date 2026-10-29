# Codespace Node Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `codespace` node that runs commands in a GitHub Codespace on a branch, a `Preview` of a plan ticket's open pull request on a Codespace, and a third `Start build` route that runs the build on a Codespace.

**Architecture:** One backend service (`backend/app/codespaces/`) owns every Codespace TeamAI makes. It talks to GitHub over REST to create, read and delete Codespaces, runs commands through `gh codespace ssh`, keeps an owner-only registry file of what it created, and reaps anything past its deadline. The node, the ticket preview and the build route are thin callers of that service. A repo devcontainer gives each Codespace TeamAI's toolchain.

**Tech Stack:** FastAPI + asyncio, httpx, the `gh` CLI (on the backend host), React + zustand, vitest, pytest.

**Spec:** `docs/superpowers/specs/2026-10-29-codespace-node-design.md`

## Global Constraints

- Tests only via `scripts/test.sh` (backend) and `scripts/test-web.sh` (frontend); never bare `pytest`/`vitest`. Tests never create a real Codespace: they use a fake GitHub transport (`httpx.MockTransport`) and a fake ssh runner.
- Ports: backend 7440, Vite 7441; never 8000.
- No secret value in any response, log line, exception message, ticket field, node output or Telegram text. Errors carry an HTTP status or an exception type only (as `GitHubError` does today).
- Every route added is `require_owner`. Every Codespace call is refused while the Operator runs as the owner's OS user (`(await github.status())["exposed"]`), with the existing `EXPOSED` message.
- Machines: `basicLinux32gb` (2-core) for previews and node runs, `standardLinux32gb` (4-core) for builds. Confirm both names against `GET /repos/{owner}/{repo}/codespaces/machines` in Task 8's docs step.
- Limits: `MAX_CODESPACES = 2` at once; node and preview time limit default 60 minutes, max 360; build hard limit 360 minutes; a Codespace not `Available` within 10 minutes (`START_TIMEOUT_S = 600`) is deleted and the error shown.
- Every Codespace TeamAI creates: `display_name` `teamai-<job>` (cut to 48 characters), `idle_timeout_minutes: 30`, `retention_period_minutes: 0` (deleted as soon as it stops), except a node with `keep: true`: `retention_period_minutes: 1440`.
- Fixed copy:
  - Telegram: `Preview ready for ticket {id}: {url}`
  - Ticket note: `Codespace build ended without a pull request`
  - Build dialog route line: `Codespace (draws on your subscription allowance and GitHub Codespaces hours)`
  - Limit refusal: `two TeamAI Codespaces are already running: {names}`
- Commit after each task with the message the task gives, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Rulings made while planning (deviations from the spec's wording)

- **One registry, not two.** The spec stores Codespace names "in the ticket header (build and preview) or in the run store (node runs)". The plan keeps one owner-only registry file (`<data_dir>/codespaces.json`, written with `_write_secret`) for every Codespace, and that file drives cleanup. The ticket header only carries what the owner sees (`preview_url`, `preview_commit`, `preview_status`, `preview_tests`). One record, one reaper.
- **The preview's sign-in.** A fresh TeamAI has its own owner token, so "treats its visitor as the owner" becomes the following:
  - The backend writes a fresh random owner token into the preview's tokens directory.
  - The owner's link is `<preview_url>/login?token=<that token>`, kept only in the registry record.
  - The Telegram line and the ticket's `Open preview` button use that link. The ticket header stores the bare `preview_url`.
  - The token opens only a throwaway TeamAI that holds no secret, behind GitHub's private-port sign-in.
- **Keeping a Codespace awake.** The reaper runs `true` over ssh every 20 minutes in each live Codespace (builds, previews and nodes that `serve` or `keep`), so the 30-minute idle timeout never stops one before its own deadline. With `retention_period_minutes: 0` an idle stop would delete it.

## Review Focus

1. **A step fails halfway through a start.** Examples: the create succeeds and the wait times out, or ssh fails. The Codespace is always deleted and its record dropped. Tested in Task 1 (`test_start_failure_deletes`) and Task 4 (`test_node_deletes_on_command_failure`).
2. **The backend restarts while a preview or build runs.** The startup sweep deletes only records whose job is over. A preview whose ticket's pull request is still open, or a build whose ticket is still `building` on route `codespace`, is kept. Tested in Task 4 (`test_sweep_keeps_live_jobs`).
3. **A ref, repo or ticket branch with shell or path characters.** It is refused before any HTTP or ssh call. Tested in Task 1 (`test_bad_ref_refused_before_any_call`).
4. **Starting a third Codespace.** It is refused with the running names and no create call, also when two starts race. Tested in Task 1 (`test_limit_is_taken_under_lock`).
5. **A preview URL that is not the recorded Codespace's.** The store refuses it, and the frontend never makes it a link. Tested in Task 5 (`test_preview_url_must_match_recorded_name`) and Task 7.

---

### Task 1: The Codespace service

**Files:**
- Create: `backend/app/codespaces/__init__.py`, `backend/app/codespaces/service.py`
- Test: `backend/tests/codespaces/test_service.py`

**Interfaces:**
- Consumes: `GitHubService.repo()`, `GitHubService.status()`, `GitHubService._request(token, method, path, **kw)`, `GitHubService._stored_token()`, `_clean_token`, `app.tokens._write_secret`, `EXPOSED`.
- Produces:
  - `class CodespaceError(Exception)`. Its message never holds a secret.
  - `class CodespaceService(settings, github, *, ssh: Ssh | None = None, clock=time.time)`, where `Ssh = Callable[[list[str], dict[str, str], str | None, float], Awaitable[tuple[int, str]]]`. The default runs `gh` with `GH_TOKEN` in the env and the given stdin, and returns `(exit code, combined output)`.
  - `async start(job: str, ref: str, *, machine: str, minutes: int, keep: bool = False, repo: str | None = None) -> str`. Returns the Codespace name once it is `Available`.
  - `async run(name: str, command: str, *, stdin: str | None = None, timeout_s: float = 3600, push: bool = True) -> tuple[int, str]`. Runs `bash -lc <command>` through `gh codespace ssh -c <name> -- ...`, quoted with `shlex.quote`. When `push=False` it prefixes `unset GITHUB_TOKEN GH_TOKEN; git config --global credential.helper '';`.
  - `async finish(job: str) -> None`. Deletes the job's Codespace, if any, and drops the record. Idempotent.
  - `record(job: str) -> dict | None` returns `{name, job, created_at, deadline, extra}`.
  - `set_extra(job: str, **values) -> None` stores values beside the record (the preview's login link); owner-only file.
  - `jobs() -> list[str]`.
  - `async reap(alive: Callable[[str], bool]) -> list[str]`. Deletes records past their deadline, and those whose `alive(job)` is False. Returns the deleted jobs.
  - `async keep_awake() -> None`. Runs `true` in each live record (any job not past its deadline).
  - `REF = re.compile(r"^(?!.*\.\.)(?![-/])[A-Za-z0-9._/-]{1,200}$")`, `REPO = re.compile(r"^[\w.-]+/[\w.-]+$")`, `JOB = re.compile(r"^[a-z0-9-]{1,60}$")`, `MAX_CODESPACES = 2`, `START_TIMEOUT_S = 600`.
  - Token: `tokens_dir/codespaces_token` if present, else the GitHub token.
  - `configure_token(token: str) -> None`, `forget_token() -> None`, `token_status() -> {"separate": bool}`.

- [ ] **Step 1: Write the failing tests**, in `backend/tests/codespaces/test_service.py`, with a fake transport recording calls and a fake ssh recording argv, env and stdin:
  - `test_start_creates_waits_and_records`:
    - Asserts `POST /repos/o/r/codespaces` with the body `{"ref": "feat/x", "machine": "basicLinux32gb", "display_name": "teamai-ticket-3-preview", "idle_timeout_minutes": 30, "retention_period_minutes": 0}`.
    - Polls `GET /user/codespaces/<name>` until `state == "Available"`.
    - `record("ticket-3-preview")["name"] == name`.
    - The deadline equals now + 60 min.
  - `test_keep_sets_one_day_retention`: `retention_period_minutes == 1440`.
  - `test_start_failure_deletes`: the create returns a name, then the state stays `Starting` past `START_TIMEOUT_S` (fake clock). It raises `CodespaceError("Codespace not available within 10 minutes")`. `DELETE /user/codespaces/<name>` was called. `record(job) is None`.
  - `test_bad_ref_refused_before_any_call`: for `"feat/x;rm -rf ~"`, `"../x"` and `"-x"`, `CodespaceError` is raised and zero transport calls are made.
  - `test_limit_is_taken_under_lock`:
    - Two records exist; a third `start` raises `CodespaceError("two TeamAI Codespaces are already running: a, b")` with no POST.
    - Separately, `asyncio.gather` of three starts from empty yields exactly two creates.
  - `test_exposed_refuses`: the status reports `exposed` → `CodespaceError(EXPOSED)`, no call made.
  - `test_run_quotes_and_strips_push`:
    - `run(name, "echo 'a b'", push=False)` calls ssh with argv `["gh", "codespace", "ssh", "-c", name, "--", "bash", "-lc", <quoted>]`.
    - The quoted command starts with `unset GITHUB_TOKEN GH_TOKEN;`.
    - The env holds `GH_TOKEN`, and its value never appears in argv.
  - `test_errors_hold_no_token`: a 500 from GitHub and an ssh exception both raise messages containing neither token.
  - `test_reap_deletes_expired_and_dead_keeps_live`.
  - `test_registry_file_is_owner_only`: the mode is `0o600`.
  - `test_keep_awake_touches_every_live_record`: a build, a preview and a serving node record are touched; an expired record is not.
- [ ] **Step 2: Run** `scripts/test.sh tests/codespaces/test_service.py` and see the import fail.
- [ ] **Step 3: Implement** `CodespaceService` in `backend/app/codespaces/service.py`.
  - An `asyncio.Lock` guards the count check and the record write together. The record is written right after the create answer, before the wait, so a failure path can delete it.
  - Poll every 5 seconds.
  - The registry is JSON at `settings.data_dir / "codespaces.json"`, written with `_write_secret`.
- [ ] **Step 4: Run** the same tests and see them pass, then run the full `scripts/test.sh`.
- [ ] **Step 5: Commit** `feat(codespaces): the service that owns every TeamAI Codespace`

### Task 2: Credentials for Codespaces: the Claude token and an optional separate GitHub token

**Files:**
- Create: `backend/app/codespaces/claude_token.py`, `backend/app/api/codespaces.py`, `frontend/src/components/CodespacesDialog.tsx`
- Modify: `backend/app/main.py` (router), `frontend/src/api/client.ts`, `frontend/src/components/TopBar.tsx` (a `Codespaces` button beside `Routine`)
- Test: `backend/tests/codespaces/test_api.py`, `frontend/src/test/CodespacesDialog.test.tsx`

**Interfaces:**
- Consumes: `CodespaceService.configure_token/forget_token/token_status` (Task 1); `require_owner`; the hand-parsed body pattern of `backend/app/api/build.py`.
- Produces:
  - `class ClaudeTokenStore(settings)` with `configured() -> bool`, `token() -> str | None`, `configure(token: str)`, `forget()`. The file is `tokens_dir/codespace_claude_token`, written with `_write_secret`, and the token is checked with `_clean_token`.
  - Routes:
    - `GET /api/codespaces/config` returns `{"claude_token": bool, "separate_github_token": bool}`.
    - `PUT /api/codespaces/config` takes `{"claude_token"?: str, "github_token"?: str}`. A malformed body or a non-string value gets the fixed 422 `claude_token and github_token must be strings`.
    - `DELETE /api/codespaces/config/claude_token` and `DELETE /api/codespaces/config/github_token`.
  - Client functions:
    - `codespacesConfig()`
    - `saveCodespacesConfig(body)`
    - `forgetCodespacesToken(which: 'claude_token' | 'github_token')`

- [ ] **Step 1: Write the failing tests.**
  - Backend:
    - `test_put_stores_owner_only_and_never_echoes`: the response and the file mode are checked, and the token is absent from the response.
    - `test_put_bad_body_fixed_422`: the 422 detail equals the fixed string and holds no input.
    - `test_operator_forbidden` returns 403.
    - `test_exposed_refuses_put` returns 409 with `EXPOSED`.
    - `test_delete_each`.
  - Frontend:
    - Password fields, cleared before the save resolves.
    - It shows `Claude token: set` / `not set`.
    - `Forget` calls the right route.
    - Save is disabled while both fields are empty.
- [ ] **Step 2: Run** `scripts/test.sh tests/codespaces/test_api.py` and `scripts/test-web.sh src/test/CodespacesDialog.test.tsx`. They fail.
- [ ] **Step 3: Implement** the store, the router and the dialog, following `RoutineDialog.tsx` for the dialog's shape. The dialog's help line reads `Make the Claude token with claude setup-token, just for this route, so you can revoke it alone.`
- [ ] **Step 4: Run** both suites in full, plus frontend lint and build. They pass.
- [ ] **Step 5: Commit** `feat(codespaces): the Claude token and an optional Codespaces token, owner-only`

### Task 3: The devcontainer and Vite's allowed host

**Files:**
- Create: `.devcontainer/devcontainer.json`
- Modify: `frontend/vite.config.ts` (`server.allowedHosts: ['.app.github.dev']`)
- Test: `backend/tests/codespaces/test_devcontainer.py`

- [ ] **Step 1: Write the failing test.**
  - `test_devcontainer_shape` parses the JSON (JSONC comments are not allowed: keep it plain JSON) and asserts the following:
    - the features include `ghcr.io/devcontainers/features/python:1` with version `3.13`;
    - the features include `ghcr.io/devcontainers/features/node:1` with version `22`;
    - the features include `ghcr.io/devcontainers/features/sshd:1`;
    - `forwardPorts == [7440, 7441]`;
    - `postCreateCommand` runs `bash scripts/cloud-setup.sh --force && npm install -g @anthropic-ai/claude-code`;
    - `8000` appears nowhere.
  - `test_vite_allows_codespace_host` reads `vite.config.ts` and asserts `.app.github.dev` is in `allowedHosts`.
- [ ] **Step 2: Run** `scripts/test.sh tests/codespaces/test_devcontainer.py` and see it fail.
- [ ] **Step 3: Write** both files.
- [ ] **Step 4: Run** `scripts/test.sh` and `scripts/test-web.sh`, plus the frontend build. They pass.
- [ ] **Step 5: Commit** `feat(codespaces): a devcontainer with TeamAI's toolchain; Vite accepts app.github.dev`

### Task 4: The `codespace` node, and wiring the service into the app

**Files:**
- Create: `backend/app/nodes/builtin/codespace.py`
- Modify: `backend/app/nodes/builtin/__init__.py` (append `CodespaceNode`), `backend/app/main.py`
- Test: `backend/tests/nodes/test_codespace_node.py`, `backend/tests/codespaces/test_wiring.py`

**Interfaces:**
- Consumes: `CodespaceService` (Task 1); `NodeType`, `NodeError`, `Port`; the approval of `code_texts` (`backend/app/engine/codegate.py`); `effect` `write` (the write gate in `runner.py`).
- Produces:
  - `class CodespaceConfig(BaseModel)` with these fields:
    - `repo: str = ""` ("" means this repo's origin)
    - `ref: str = "main"`
    - `commands: list[str] = []`
    - `serve: str = ""`
    - `port: int | None = None` (1024–65535)
    - `public: bool = False`
    - `time_limit_minutes: int = 60` (1–360)
    - `machine: str = "basicLinux32gb"`
    - `keep: bool = False`
  - `class CodespaceNode(NodeType)`:
    - `name = "codespace"`, `family = "code"`, `title = "Codespace"`.
    - An optional input port `ref` (text) that overrides the config.
    - Output port `result` (json).
    - The class attribute `service: CodespaceService | None = None` is set by `main.py`.
    - `effect(config)` returns `"write"`.
    - `code_texts(config)` returns one canonical text holding repo, commands, serve, port, public and machine, so an Operator edit to any of them waits for approval.
  - The output is `{"status": "done"|"failed", "codespace": name, "results": [{"command", "exit_code", "output_tail"}], "url": str | None, "kept": bool}`. `output_tail` is the last 8,000 characters.
  - Lifecycle (`main.py`):
    - `app.state.codespaces` holds the service.
    - At startup, run `await codespaces.reap(alive)`, where `alive(job)` is True only for these:
      - `ticket-<id>-preview` while that ticket has `preview_status` in (`starting`, `ready`) and its pull request is open;
      - `ticket-<id>-build` while that ticket is `building` on route `codespace`;
      - node jobs (`run-...`) are never alive after a restart.
    - A loop runs every 60 s: `reap(alive)`, then `keep_awake()` every 20th minute. It stops cleanly on shutdown.

- [ ] **Step 1: Write the failing tests.**
  - `test_node_is_write_and_texts_cover_commands`: changing the commands changes `code_texts`; changing `time_limit_minutes` does not.
  - `test_node_runs_commands_in_order_and_deletes`: the fake service records `start`, the runs and `finish`. The second command exits 1, the third is never run, `status == "failed"`, and `finish` was called.
  - `test_node_deletes_on_command_failure`: `run` raises, and `finish` is still called; the error becomes a `NodeError` without a token.
  - `test_serve_keeps_until_deadline`: `serve` set → `finish` is not called, and `url == f"https://{name}-{port}.app.github.dev"`.
  - `test_public_port_sets_visibility`: runs `gh codespace ports visibility <port>:public -c <name>` through the service's ssh runner.
  - `test_ref_port_overrides_config`.
  - `test_sweep_keeps_live_jobs`: the startup sweep with one live build ticket, one dead preview and one node job deletes exactly the preview and the node.
- [ ] **Step 2: Run** `scripts/test.sh tests/nodes/test_codespace_node.py tests/codespaces/test_wiring.py`. They fail.
- [ ] **Step 3: Implement** the node and the wiring.
  - The node's job id is `run-<run_id>-<node_id>`, made to fit `JOB` (lowercase, other characters replaced with `-`, cut to 60).
  - `serve` is started with `nohup bash -lc <serve> >/tmp/serve.log 2>&1 &`.
- [ ] **Step 4: Run** the full `scripts/test.sh`. It passes.
- [ ] **Step 5: Commit** `feat(nodes): the codespace node; the app reaps TeamAI Codespaces`

### Task 5: Ticket preview, backend

**Files:**
- Create: `backend/app/codespaces/preview.py`
- Modify: `backend/app/store/tickets.py`, `backend/app/api/tickets.py`, `backend/app/github/watch.py`, `backend/app/main.py`
- Test: `backend/tests/codespaces/test_preview.py`, `backend/tests/store/test_ticket_preview.py`

**Interfaces:**
- Consumes: `CodespaceService` (Task 1); `poll_once`/`_follow_branch`; the existing `notify` (Telegram) hook; `_github_ready`, `_plan_ticket`.
- Produces:
  - Ticket fields, added to `PLAN_FIELDS`: `preview_url`, `preview_commit`, `preview_status` (one of `starting`, `ready`, `failed`, `stopped`), `preview_tests` (one line, for example `backend: pass · web: fail`).
  - `PREVIEW_URL = re.compile(r"^https://([a-z0-9-]+)-7441\.app\.github\.dev/?$")`.
  - Store methods:
    - `begin_preview(id)`: requires a plan ticket with an open `pr` and `preview_status` not `starting`/`ready`. Sets `starting` and clears the other preview fields.
    - `finish_preview(id, name, url, commit, tests)`: the url must match `PREVIEW_URL` with group 1 == `name`.
    - `preview_failed(id, error)`: one line, cut to 300 characters.
    - `stop_preview(id)`.
  - `async run_preview(ticket_id, tickets, codespaces, notify) -> None` in `preview.py`:
    1. `start(f"ticket-{id}-preview", branch, machine="basicLinux32gb", minutes=60)`.
    2. `run("git rev-parse HEAD")` gives the commit.
    3. `run("scripts/test.sh", push=False)` and `run("scripts/test-web.sh", push=False)` give `tests`.
    4. A fresh owner token via `secrets.token_urlsafe(32)` is written through stdin to `/tmp/preview-tokens/owner_token`.
    5. TeamAI starts detached with `HARNESS_DATA_DIR=/tmp/preview-data HARNESS_TOKENS_DIR=/tmp/preview-tokens HARNESS_TICKETS_DIR=/tmp/preview-tickets`, the backend on 7440 and Vite on 7441, `push=False`.
    6. Wait until `curl -s localhost:7441` answers, within 120 s.
    7. `set_extra(job, login=f"{url}/login?token={token}")`.
    8. `finish_preview`.
    9. Notify `Preview ready for ticket {id}: {login link}`.
    10. On any failure: `preview_failed` plus `codespaces.finish(job)`.
  - Routes:
    - `POST /tickets/{id}/preview` → 202 with the row (`starting`). It starts `run_preview` as a background task held in `app.state`, so it is not garbage-collected. While a preview is `starting` or `ready` it starts nothing and returns 200 with the existing row (the spec: pressing `Preview` again shows the existing link).
    - `GET /tickets/{id}/preview` → `{"status", "url", "login_url", "commit", "tests"}`; `login_url` comes from the registry only.
    - `POST /tickets/{id}/preview/stop`.
  - `poll_once(tickets, github, notify=None, codespaces=None)`: after `mark_merged`/`mark_pr_closed` of a plan ticket, `await codespaces.finish(f"ticket-{id}-preview")` and `stop_preview`.

- [ ] **Step 1: Write the failing tests.**
  - Store:
    - `test_preview_url_must_match_recorded_name`: another name's URL, `http://`, another port, and a path or query are all refused.
    - `test_begin_preview_needs_open_pr`.
    - `test_second_preview_refused_while_running` (store), and `test_second_preview_press_returns_existing` (route: 200, the same row, no second `start`).
  - Preview flow (fake service):
    - `test_preview_happy_path`: the call order, `tests == "backend: pass · web: pass"`, and the Telegram text carries the login link.
    - `test_preview_starts_even_when_tests_fail`.
    - `test_preview_failure_deletes_and_marks_failed`.
    - `test_preview_runs_without_push`: every run in the preview passes `push=False`.
    - `test_owner_token_only_on_stdin`: the token never appears in an argv or in the ticket file.
  - Routes and watch:
    - `test_preview_routes_owner_only`.
    - `test_get_preview_has_login_url_from_registry`.
    - `test_merge_stops_preview`.
- [ ] **Step 2: Run** `scripts/test.sh tests/codespaces/test_preview.py tests/store/test_ticket_preview.py`. They fail.
- [ ] **Step 3: Implement** the store fields, `preview.py`, the routes and the watch change.
- [ ] **Step 4: Run** the full `scripts/test.sh`. It passes.
- [ ] **Step 5: Commit** `feat(tickets): Preview runs a plan ticket's pull request on a Codespace`

### Task 6: The Codespace build route, backend

**Files:**
- Modify: `backend/app/build/launch.py`, `backend/app/store/tickets.py` (`ROUTES` gains `"codespace"`), `backend/app/api/tickets.py` (`BuildBody.via` gains `"codespace"`; `Dismiss` finishes both jobs), `backend/app/github/watch.py`, `backend/app/main.py`
- Test: `backend/tests/cloud_build/test_codespace_route.py`

**Interfaces:**
- Consumes: `CodespaceService` (Task 1), `ClaudeTokenStore` (Task 2), `fire_text`, `LaunchFailed`, `ticket["plan_commit"]`, `poll_once(..., codespaces=...)` (Task 5).
- Produces:
  - `routine_prompt() -> str`: the single fenced block of `docs/guide/routine-prompt.md`, read once and cached.
  - `launch(ticket, github, routine, auth, *, via="auto", codespaces=None, claude=None)` takes `via == "codespace"`.
    - It requires `claude.configured()`, else `LaunchFailed("no Claude token for the Codespace route: set it in Codespaces")`.
    - It runs `start(f"ticket-{id}-build", branch, machine="standardLinux32gb", minutes=360)`.
    - Then `run("git rev-parse HEAD")`. If that is not `plan_commit`, it calls `finish` and raises `LaunchFailed("the branch moved since the plan was approved")`.
    - It writes the prompt and the fire text to `/tmp/build-prompt.txt` with `run(..., stdin=prompt)`. Then it starts Claude with `run('read -r CLAUDE_CODE_OAUTH_TOKEN; export CLAUDE_CODE_OAUTH_TOKEN; nohup claude -p "$(cat /tmp/build-prompt.txt)" --allowedTools "Bash(git push origin HEAD:<branch>)" ... --disallowedTools "Edit(.github/**),Write(.github/**)" >/tmp/build.log 2>&1 &', stdin=token + "\n")`.
    - The tool flags copy those of `.github/workflows/claude-build.yml` exactly, with the branch quoted.
    - It returns `("codespace", "https://github.com/codespaces")`.
  - Watch: after `mark_pr_open` on a codespace-route ticket, `finish(f"ticket-{id}-build")`.
  - Store: `note_launch_error(id, text) -> dict` sets `launch_error` to one line (cut to 300 characters) on a `building` ticket and leaves `status` and `route` alone.
  - Reaper `alive`: when a build job passes its deadline while the ticket is still `building`, it calls `note_launch_error(id, "Codespace build ended without a pull request")`. The status stays `building`.

- [ ] **Step 1: Write the failing tests.**
  - `test_codespace_route_only_when_picked`: `via="auto"` never calls the service.
  - `test_head_mismatch_deletes_before_token`: the ssh fake shows no stdin that carries the token, and `finish` is called.
  - `test_token_only_on_stdin`: the token value is absent from every argv and from the ticket.
  - `test_tool_fencing_matches_actions_workflow`: the flags are parsed from the workflow YAML and compared.
  - `test_prompt_is_the_guide_block`.
  - `test_pr_open_finishes_build_codespace`.
  - `test_deadline_notes_ticket`: `launch_error` equals the fixed note, `status == "building"`, and `Start build` stays offered.
  - `test_dismiss_finishes_both_jobs`.
  - `test_no_claude_token_fails_cleanly`: the status is restored, as with other `LaunchFailed` errors.
- [ ] **Step 2: Run** `scripts/test.sh tests/cloud_build/test_codespace_route.py`. It fails.
- [ ] **Step 3: Implement** the route.
- [ ] **Step 4: Run** the full `scripts/test.sh`. It passes.
- [ ] **Step 5: Commit** `feat(build): a Codespace build route, picked by the owner`

### Task 7: Tickets window: Preview and the Codespace route

**Files:**
- Modify: `frontend/src/types.ts`, `frontend/src/api/client.ts`, `frontend/src/components/Tickets.tsx`
- Test: `frontend/src/test/Tickets.test.tsx`

**Interfaces:**
- Consumes: the Task 5 routes, `BuildBody.via = "codespace"` (Task 6).
- Produces:
  - Client functions: `previewTicket(id)`, `previewStatus(id)`, `stopPreview(id)`.
  - `BuildVia` gains `'codespace'`.
  - The link filter also accepts a URL matching `^https://[a-z0-9-]+-7441\.app\.github\.dev/?(login\?token=[A-Za-z0-9_-]+)?$`.

- [ ] **Step 1: Write the failing tests.**
  - `Preview` shows on a plan ticket with a `pr`; while a preview runs, the ticket shows that preview's link instead of starting another.
  - While starting, the ticket shows `Preview starting…`.
  - When ready, `Open preview` (fetched `login_url`), the commit, the tests line and `Stop preview` show.
  - `failed` shows the error.
  - The build dialog has a `Run on` choice, `Automatic` / `Codespace`. Picking Codespace shows the fixed route line and posts `via: 'codespace'`.
  - An `app.github.dev` URL with another port, or `http://`, is not a link.
- [ ] **Step 2: Run** `scripts/test-web.sh src/test/Tickets.test.tsx`. It fails.
- [ ] **Step 3: Implement** the UI. Reuse the existing styles. The detail re-fetches on status change, as today; also poll `previewStatus` every 5 s while it is `starting`.
- [ ] **Step 4: Run** `scripts/test-web.sh`, plus lint and build. They pass.
- [ ] **Step 5: Commit** `feat(ui): Preview and the Codespace route in the Tickets window`

### Task 8: Docs and the human checks

**Files:**
- Create: `docs/guide/codespaces.md`
- Modify: `docs/guide/tickets.md`, `docs/guide/node-library.md`, `README.md`, `docs/superpowers/followups.md`

- [ ] **Step 1:** Write `docs/guide/codespaces.md`. It covers:
  - What a Codespace is, and the billing: subscription allowance for Claude, GitHub hours beyond the free quota.
  - The node's settings and approval.
  - Preview, its sign-in link, and the need to be signed in to GitHub in the phone's browser.
  - The build route.
  - Setup:
    - `gh` on the backend host;
    - the token permissions: check the exact fine-grained names on GitHub's "Permissions required for fine-grained personal access tokens" page, and write them in. If fine-grained tokens can't manage Codespaces on a personal repo, use a classic token with the `codespace` scope in the `Codespaces` dialog;
    - the Claude token from `claude setup-token`;
    - the machine names checked with `gh api repos/<owner>/<repo>/codespaces/machines`.
  - The push gap, stated plainly: a Codespace's own token can push to any branch except `main`; previews remove it from their processes, but that is not a boundary; the `main` ruleset is.
  - Cleanup: what TeamAI deletes and when; never touching other Codespaces.
- [ ] **Step 2:** Add a paragraph to `tickets.md` (Preview; the `Codespace` route in Start build), a node entry to `node-library.md`, a README pointer, and the plan's Review Focus residuals to `followups.md`.
- [ ] **Step 3:** Run `scripts/test.sh` and `scripts/test-web.sh`. They pass.
- [ ] **Step 4: Commit** `docs: Codespaces: the node, Preview and the build route`
- [ ] **Step 5 (local session only, after the commit):** file eyeball tasks, feature `codespaces`, one per claim:
  - the `Codespaces` dialog never shows a token again;
  - `Preview` appears on a plan ticket with an open pull request and shows `Preview starting…`;
  - a ready preview shows `Open preview`, the commit and the tests line, and the link opens TeamAI on the phone signed in;
  - `Stop preview` removes it, and the Codespace is gone from github.com/codespaces;
  - the build dialog's `Codespace` choice shows the fixed route line.

  In a cloud session, list these claims in the commit body instead.

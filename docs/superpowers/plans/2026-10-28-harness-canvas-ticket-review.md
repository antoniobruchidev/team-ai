# Ticket Review and Cloud Sessions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The owner edits, returns or sends an operator ticket to a Claude session on GitHub Actions; when the resulting pull request is merged and running locally, the ticket closes and the operator is woken.

**Architecture:** The ticket store gains revisions, return notes and a state machine (`open`, `returned`, `sent`, `merged`, `closed`), with the revisions kept as one JSON block below the header so ticket text can never forge structure. A `GitHubService` holds the owner's token (like the Telegram token), opens issues, and polls for the merged pull request. A startup check closes tickets whose merge commit is in the running checkout and queues a `ticket` wake. The Tickets window gains owner-only actions and a GitHub dialog; the repo gains `.github/workflows/claude.yml`.

**Tech Stack:** FastAPI, httpx (GitHub REST API), git CLI, pytest (`scripts/test.sh`); React 19, zustand, vitest (`scripts/test-web.sh`); GitHub Actions with `anthropics/claude-code-action`.

**Spec:** `docs/superpowers/specs/2026-10-28-harness-canvas-ticket-review-design.md`

## Global Constraints

- Tests only through `scripts/test.sh <path relative to backend/>` and `scripts/test-web.sh`; never bare `pytest` or `vitest`. Lint/build: `npm run lint`, `npm run build` in `frontend/`.
- Ports: backend 7440, Vite 7441. Tests never reach the network: GitHub is always a fake (`httpx.MockTransport` or an injected client), git is an injected runner.
- Commit after every task with the message the task gives, ending with a Co-Authored-By line naming the model that wrote it.
- UI claims are verified only by eyeball tasks a human checks, filed after the commit by the controller.
- Statuses: `open`, `returned`, `sent`, `merged`, `closed`. The 20-open limit counts `open` and `returned`.
- Notes: 1–4,000 characters. Titles 1–120 on one line, bodies 1–20,000 (as filing). Dismiss reason 1–500 characters.
- Owner-only: edit, send back, send to Claude, dismiss, refresh, GitHub settings. Operator-only: filing and `revise_ticket` (own workflow, `returned` only). Both work in monitor mode for the operator.
- The GitHub token lives in `tokens_dir / "github_token"` (mode 600), is never returned by any route, never logged (httpx logging at WARNING, as for Telegram), and is not a node secret.
- The issue note (spec §7.2) is used verbatim. Labels exactly `claude:subscription` and `claude:api`.
- Poll interval 300 s. Live check at startup only.
- Wake texts verbatim: `Ticket <id> returned by the owner: <notes>` and `Ticket <id> is live: <pull request title> (<merge commit, 7 chars>). Rebuild your workflow with it.`
- No ticket text, path to the tickets folder, or token reaches a repo session or the README.

## Review Focus

1. A ticket body or note containing text that looks like the stored structure (`---`, `"revisions"`, a JSON fragment, a header line) round-trips unchanged and changes no status (Task 1 test).
2. Two owner actions on one ticket at once (send twice, edit while sending): exactly one issue is created and the second action is refused (Task 4 test).
3. GitHub answers with an error or times out on send or poll: the ticket stays where it was, the error is shown, and the poller keeps running (Tasks 4–5 tests).
4. A legacy ticket file from the previous format (plain body, `status: open`) is read as revision 1 by the operator and can be edited, returned and sent (Task 1 test).
5. The token never appears in a response, a log line or an exception message, including when GitHub rejects it (Task 3 test).

---

### Task 1: Ticket revisions and states

**Files:**
- Modify: `backend/app/store/tickets.py`
- Test: `backend/tests/store/test_tickets.py`

**Interfaces:**
- Produces on `TicketStore` (all `async`, under the store lock, atomic writes; each returns the full ticket):
  - `edit(id: int, title: str, body: str) -> dict` — owner revision; ticket must be `open`.
  - `send_back(id: int, notes: str) -> dict` — `open` → `returned`, notes recorded.
  - `revise(slug: str, id: int, title: str, body: str) -> dict` — operator revision; ticket must be `returned` and belong to `slug`; → `open`.
  - `dismiss(id: int, reason: str) -> dict` — `open`/`returned` → `closed`, `dismissed` = reason.
  - `begin_send(id: int) -> dict` — `open` → `sending` (internal, never listed as open), refused otherwise; `finish_send(id, issue_url: str, auth: str) -> dict` → `sent`; `abort_send(id) -> dict` → `open`.
  - `mark_merged(id, pr_url, pr_title, merge_commit) -> dict` (`sent` → `merged`); `mark_pr_closed(id, pr_url) -> dict` (stays `sent`, records `pr_closed_unmerged: true`); `close_live(id, commit) -> dict` (`merged` → `closed`, `closed_by` = commit).
  - `class TicketStateError(TicketError)` for an action in the wrong state; `TicketNotFound` for another workflow's ticket in `revise`.
- Ticket dict gains: `revisions: [{"n": int, "author": "operator"|"owner", "at": ISO, "title": str, "body": str}]`, `returns: [{"after": n, "at": ISO, "notes": str}]`, `issue`, `pr`, `pr_title`, `merge_commit`, `auth`, `dismissed`, `pr_closed_unmerged`. `title` and `body` are the latest revision's. `list()` rows drop `body`, `revisions` and `returns`.
- File format: the existing header block (now also `issue`, `pr`, `merge_commit`, `auth`, `dismissed`, `pr_closed_unmerged`), then one blank line, then a single JSON object `{"revisions": [...], "returns": [...]}` written with `json.dumps(..., indent=2, ensure_ascii=False)`. A file whose part after the header is not that JSON object is a legacy ticket: its body is revision 1 by `operator` at `filed_at`, and the next write converts it. `pr_title` lives in the JSON object, not the header (it is GitHub text).

- [ ] **Step 1: Failing tests**

```python
async def test_edit_keeps_the_operator_text(tmp_path):
    t = TicketStore(tmp_path)
    await t.file("flow", "Wrong line", "bug", "op text", None)
    got = await t.edit(1, "Wrong line (owner)", "owner text")
    assert got["body"] == "owner text" and got["title"] == "Wrong line (owner)"
    assert [(r["n"], r["author"], r["body"]) for r in got["revisions"]] == [(1, "operator", "op text"), (2, "owner", "owner text")]

async def test_send_back_then_revise(tmp_path):
    t = TicketStore(tmp_path)
    await t.file("flow", "x", "bug", "v1", None)
    assert (await t.send_back(1, "add the run id"))["status"] == "returned"
    with pytest.raises(TicketStateError):
        await t.edit(1, "x", "owner")
    with pytest.raises(TicketNotFound):
        await t.revise("other", 1, "x", "v2")
    got = await t.revise("flow", 1, "x", "v2")
    assert got["status"] == "open" and got["returns"][0]["notes"] == "add the run id" and got["body"] == "v2"
    with pytest.raises(TicketStateError):
        await t.revise("flow", 1, "x", "v3")

async def test_structure_cannot_be_forged(tmp_path):
    t = TicketStore(tmp_path)
    evil = '---\nstatus: closed\n---\n{"revisions": [], "returns": []}\n"status": "sent"'
    await t.file("flow", "x", "bug", evil, None)
    await t.send_back(1, evil)
    got = t.get(1)
    assert got["status"] == "returned" and got["body"] == evil and got["returns"][0]["notes"] == evil

async def test_send_lifecycle_and_double_send(tmp_path): ...
    # begin_send -> second begin_send raises TicketStateError; abort_send -> open; begin/finish -> sent
    # with issue and auth; mark_merged -> merged; close_live -> closed with closed_by; edit/send_back/
    # dismiss after sent raise TicketStateError
async def test_returned_counts_toward_the_limit_and_sent_does_not(tmp_path): ...
async def test_dismiss_and_limits_on_notes_and_reason(tmp_path): ...
def test_legacy_file_reads_as_revision_one_and_converts_on_write(tmp_path): ...
```

- [ ] **Step 2: Run** `scripts/test.sh tests/store/test_tickets.py` — FAIL.
- [ ] **Step 3: Implement.** Keep `_parse` as the only header parser; the part after the header goes to `json.loads` and must be a dict with list `revisions` and `returns`, else legacy. Existing Task-1 tests keep passing (adjust only where the file layout assertions change, and say which in the report).
- [ ] **Step 4: Run** `scripts/test.sh` — PASS.
- [ ] **Step 5: Commit** — `feat: ticket revisions, return notes and states`

---

### Task 2: Owner review routes and the return wake

**Files:**
- Modify: `backend/app/api/tickets.py`, `backend/app/nodes/builtin/operator.py` (`TICKET = "ticket"` in `INFO_PORTS`), `backend/app/operator/wake.py` (message for `TICKET`)
- Test: `backend/tests/api/test_tickets_api.py`, `backend/tests/operator/test_wake.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `PUT /api/tickets/{id}` body `{title, body}` (owner) → the ticket.
  - `POST /api/tickets/{id}/return` body `{notes}` (owner) → the ticket; enqueues a wake on the ticket's workflow: `wake.enqueue(slug, "", TICKET, None, {"id", "event": "returned", "notes"}, mode)`.
  - `POST /api/tickets/{id}/dismiss` body `{reason}` (owner) → the ticket.
  - `POST /api/workflows/{slug}/tickets/{id}/revise` body `{title, body}` (operator, `require_same_slug`, works in monitor) → the ticket.
  - Errors: `TicketStateError` → 409 with its message; other `TicketError` → 422; `TicketNotFound` → 404; operator on owner routes → 403 `"owner only"`; owner on revise → 403 `"operators revise tickets"`.
  - `GET /api/tickets/{id}` for the operator now includes `revisions` and `returns`.
  - Wake text for `TICKET`: `event == "returned"` → `Ticket <id> returned by the owner: <notes>`; `event == "live"` → `Ticket <id> is live: <pr_title> (<commit[:7]>). Rebuild your workflow with it.`; each followed by the existing ` Workflow <slug>. Mode: <mode>. <more> more queued. Informational: there is nothing to emit or mark done for it.` tail.

- [ ] **Step 1: Failing tests** — one per route (happy path + wrong state 409 + operator refused 403), `test_return_queues_a_ticket_wake` (the wake row exists for the ticket's workflow with event `returned`), `test_revise_in_monitor_mode`, and in `test_wake.py` both message texts exactly.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test.sh` — PASS.
- [ ] **Step 5: Commit** — `feat: owner reviews tickets and returns them with notes`

---

### Task 3: The GitHub service and its settings

**Files:**
- Create: `backend/app/github/__init__.py`, `backend/app/github/service.py`, `backend/app/api/github.py`
- Modify: `backend/app/config.py` (`github_api_base: str = "https://api.github.com"`), `backend/app/main.py` (`app.state.github`, router)
- Test: `backend/tests/github/test_service.py`, `backend/tests/api/test_github_api.py`

**Interfaces:**
- Produces:
  - `class GitHubError(Exception)` — message never contains the token.
  - `GitHubService(settings, *, transport: httpx.AsyncBaseTransport | None = None, git: Callable[[list[str]], Awaitable[tuple[int, str]]] | None = None)`:
    - `repo() -> tuple[str, str]` — owner and name parsed from `git remote get-url origin` (https or ssh form); `GitHubError` if not GitHub.
    - `status() -> {"configured": bool, "repo": "owner/name" | None, "default_auth": "subscription"|"api", "error": str | None}`.
    - `async configure(token: str, default_auth: str) -> status` — probes `GET /repos/{owner}/{name}` with the token (`Authorization: Bearer`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`); on 2xx writes the token with `tokens._write_secret` to `tokens_dir/"github_token"` and `{"default_auth"}` to `tokens_dir/"github.json"`; on failure raises `GitHubError("GitHub refused the token: <status>")`.
    - `async set_default_auth(auth)`, `async forget()`.
    - `async create_issue(title: str, body: str, labels: list[str]) -> str` (html_url).
    - `async closing_pull_request(issue_number: int) -> dict | None` — `{"url", "title", "merged": bool, "merge_commit"}` for the pull request that closed the issue: from the issue timeline (`GET /repos/.../issues/{n}/timeline`, `cross-referenced`/`closed` events), else the newest pull request whose head branch starts with `claude/issue-<n>-` (`GET /repos/.../pulls?state=closed&head=...` or a scan of recent closed pulls); `None` while none is closed.
  - Routes (owner only): `GET /api/github` → status; `PUT /api/github` body `{token?: str, default_auth: "subscription"|"api"}` (token optional to change only the default) → status, 400 `{"error": "github_rejected", "message"}` on refusal; `DELETE /api/github` → 204.
  - `logging.getLogger("httpx").setLevel(logging.WARNING)` in the module.

- [ ] **Step 1: Failing tests** with `httpx.MockTransport` and a fake `git`: repo parsing (https, ssh, non-GitHub), configure stores token mode 600 and never returns it, a refused token raises with the status and not the token (assert the token string is absent from the exception, the response and `caplog`), create_issue sends title/body/labels, closing_pull_request via timeline and via branch fallback, operator 403 on all routes.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement** with one `httpx.AsyncClient` per call (timeout 20 s).
- [ ] **Step 4: Run** `scripts/test.sh` — PASS.
- [ ] **Step 5: Commit** — `feat: GitHub settings and client for the owner`

---

### Task 4: Send to Claude

**Files:**
- Modify: `backend/app/api/tickets.py`, `backend/app/github/service.py` (issue text builder)
- Test: `backend/tests/api/test_tickets_api.py`

**Interfaces:**
- Consumes: Tasks 1, 3.
- Produces:
  - `issue_text(ticket: dict) -> tuple[str, str]` — title `Ticket <id>: <title>`; body = the spec §7.2 note verbatim, a blank line, then `Kind: <kind>`, `Workflow: <workflow>`, `Run: <run_id or "none">`, a blank line, and the latest revision's body.
  - `POST /api/tickets/{id}/send` body `{auth: "subscription"|"api"}` (owner) → the ticket: `begin_send`, `create_issue(title, body, [f"claude:{auth}"])`, `finish_send`; on `GitHubError` `abort_send` and 502 `{"error": "github_failed", "message"}`; GitHub not configured → 409 `"GitHub is not set up"`.
  - `GET /api/tickets/{id}/outgoing?auth=` (owner) → `{"title", "body", "labels"}`: exactly what Send would post, for the confirmation.

- [ ] **Step 1: Failing tests** — send creates one issue with the exact body (assert the note verbatim and the label), the ticket becomes `sent` with `issue` and `auth`; two concurrent sends (`asyncio.gather` on the ASGI client) create exactly one issue and one gets 409; GitHub 500 leaves `open` and returns 502; not configured 409; outgoing equals what is posted; operator 403.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test.sh` — PASS.
- [ ] **Step 5: Commit** — `feat: send a ticket to a Claude session`

---

### Task 5: Merged, then live

**Files:**
- Create: `backend/app/github/watch.py`
- Modify: `backend/app/main.py` (start the poller in lifespan, run the live check at startup after the wake service exists), `backend/app/api/tickets.py` (`POST /api/tickets/refresh`)
- Test: `backend/tests/github/test_watch.py`

**Interfaces:**
- Consumes: Tasks 1–4; `wake.enqueue`, `run_store.get_workflow_settings(slug)["operator_mode"]`.
- Produces:
  - `async poll_once(tickets, github) -> list[int]` — for each `sent` ticket: issue number from its `issue` URL, `closing_pull_request`; merged → `mark_merged`; closed unmerged → `mark_pr_closed` (once); returns the ids changed. A `GitHubError` on one ticket is logged and does not stop the others.
  - `async live_check(tickets, git, wake, run_store) -> list[int]` — for each `merged` ticket, `git merge-base --is-ancestor <commit> HEAD` (exit 0) → `close_live` and enqueue the `TICKET` wake with event `live`, `pr_title`, `commit`. Not a git checkout or git missing → one log line, nothing changes.
  - `Watcher` task in lifespan: `poll_once` every 300 s while GitHub is configured; cancelled on shutdown.
  - `POST /api/tickets/refresh` (owner) → runs `poll_once` now and returns the list.

- [ ] **Step 1: Failing tests** — poll marks merged with the PR fields; unmerged close recorded once; one ticket's GitHub error does not block another; live_check closes and wakes only when the fake git returns 0, leaves `merged` when it returns 1; no git → unchanged; refresh is owner-only.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test.sh` — PASS.
- [ ] **Step 5: Commit** — `feat: tickets close and wake the operator when the work is live`

---

### Task 6: The operator's side

**Files:**
- Modify: `backend/app/operator/mcp_server.py`, `.claude/skills/operator/SKILL.md`
- Test: `backend/tests/operator/test_mcp_server.py`

**Interfaces:**
- Consumes: Task 2's revise route and wake texts.
- Produces: tool `revise_ticket(id: int, title: str, body: str)` → `POST {_wf_path}/tickets/{id}/revise`, write flag `False` (listed in monitor). Description: "Answer a ticket the owner returned to you: read the notes in get_ticket, then send the whole revised title and body. Only for this workflow's tickets while they are returned." `INSTRUCTIONS` monitor sentence names `revise_ticket` with `file_ticket`. `SKILL.md`: in "## Tickets", a returned ticket (read the notes and the owner's edits in `get_ticket`, revise, nothing else), the live wake (the feature exists now; call `get_node_types` again and rebuild), and that you never send a ticket anywhere; both wakes added to "## Wake kinds".

- [ ] **Step 1: Failing tests** — `revise_ticket` listed in monitor; it posts to the workflow path; through a `Session` against the app, a returned ticket is revised and comes back `open`.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test.sh` — PASS.
- [ ] **Step 5: Commit** — `feat: operator revises returned tickets`

---

### Task 7: Review actions in the Tickets window

**Files:**
- Modify: `frontend/src/components/Tickets.tsx`, `frontend/src/store/tickets.ts`, `frontend/src/api/client.ts`, `frontend/src/types.ts`, `frontend/src/theme.css`
- Test: `frontend/src/test/Tickets.test.tsx`

**Interfaces:**
- Consumes: Tasks 2, 4, 5 routes; `Markdown`; `lineDiff` from `components/lineDiff.ts`.
- Produces:
  - Client: `editTicket(id, title, body)`, `returnTicket(id, notes)`, `dismissTicket(id, reason)`, `sendTicket(id, auth)`, `outgoingTicket(id, auth)`, `refreshTickets()`.
  - Per status (spec §6): `open` → `Edit`, `Send back`, `Send to Claude`, `Dismiss`; `returned` → notes, "waiting for the operator", `Dismiss`; `sent` → issue link (and "the pull request was closed without merging" when flagged); `merged` → PR link and "merged: pull and restart to use it"; `closed` → `closed_by` commit or the dismissal reason.
  - `Edit`: title input + body textarea + live `Markdown` preview; Save calls `editTicket`.
  - `Send back`: notes textarea (1–4,000), Send.
  - Revisions: a list of revisions (author, time); picking one shows it, and "changes" shows the `lineDiff` against the previous revision.
  - Opening the window calls `refreshTickets()` once, then the list.
  - Links (`issue`, `pr`) are shown only when they start with `https://github.com/`, with `target="_blank" rel="noopener noreferrer"`.
  - Ticket text renders only through `Markdown`; inputs are plain `value=` fields.
  - Send to Claude itself is Task 8; this task renders the button and calls a prop/handler stub that Task 8 fills.

- [ ] **Step 1: Failing tests** — buttons per status; edit saves and shows the new body; send back requires notes and shows the returned state; dismiss with reason; revisions and the diff view; a non-GitHub `issue` URL is not rendered as a link; refresh on open.
- [ ] **Step 2: Run** `scripts/test-web.sh` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test-web.sh` — PASS; lint and build clean.
- [ ] **Step 5: Commit** — `feat(ui): edit, return and dismiss tickets`

---

### Task 8: GitHub dialog and the Send to Claude confirmation

**Files:**
- Create: `frontend/src/components/GitHubDialog.tsx`
- Modify: `frontend/src/components/TopBar.tsx` (menu entry beside Telegram), `frontend/src/components/Tickets.tsx`, `frontend/src/api/client.ts`, `frontend/src/types.ts`
- Test: `frontend/src/test/GitHubDialog.test.tsx`, `frontend/src/test/Tickets.test.tsx`

**Interfaces:**
- Consumes: Task 3 and Task 4 routes.
- Produces:
  - `GitHubDialog` modeled on `TelegramDialog`: shows `repo` and whether a token is set (never the token), a password field for a new token, a `Subscription` / `API key` default switch, Save, Forget; shows the server's `message` on refusal.
  - Send to Claude confirmation (a modal, like the existing `.hid-dialog`): the switch set to the default and flippable for this send, the exact outgoing title, labels and body from `outgoingTicket(id, auth)` (refetched when the switch flips) rendered as plain preformatted text, a reminder line "`main` must be protected on GitHub: pull requests only, with your review.", and `Send`/`Cancel`. Not configured → the dialog explains and offers to open the GitHub dialog instead of Send. A 502 shows GitHub's message and leaves the ticket open.

- [ ] **Step 1: Failing tests** — the dialog never renders a token value; save with token and default; the confirmation shows exactly the outgoing body, refetches on switch flip, sends with the chosen auth; not configured shows the setup path; 502 message shown.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test-web.sh` — PASS; lint and build clean.
- [ ] **Step 5: Commit** — `feat(ui): GitHub settings and the send confirmation`

---

### Task 9: The workflow file, setup docs and eyeballs

**Files:**
- Create: `.github/workflows/claude.yml`, `.github/CODEOWNERS`
- Modify: `README.md`, `CLAUDE.md` ("Current work"), `docs/superpowers/followups.md` (Codespaces node as the next brainstorm)
- Test: `python -c "import yaml,sys; yaml.safe_load(open('.github/workflows/claude.yml'))"` via the backend venv (`backend/.venv/bin/python`); no other automated test.

- [ ] **Step 1: `claude.yml`.** Trigger `on: issues: types: [opened, labeled]`; job `if:` the issue author is the repo owner (`github.event.issue.user.login == github.repository_owner`), the body contains `@claude`, and it has exactly one of the labels `claude:subscription` / `claude:api`. `permissions: contents: write, pull-requests: write, issues: write, id-token: write`. Steps: checkout; `actions/setup-python` 3.13 and the backend venv with its requirements; `actions/setup-node` with the version in `frontend/package.json`'s engines or the repo's `.nvmrc` if present (else 22), `npm ci` in `frontend/`; `anthropics/claude-code-action` pinned to a released major, passing `claude_code_oauth_token: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}` when the label is `claude:subscription` and `anthropic_api_key: ${{ secrets.ANTHROPIC_API_KEY }}` when `claude:api` (two steps with `if:` on the label, or one step with conditional expressions); allowed tools include `Bash(scripts/test.sh:*)`, `Bash(scripts/test-web.sh:*)`, `Bash(gh pr create:*)`, `Bash(git:*)`. Check the action's README for the current input names before writing them, and record what you used in the report.
- [ ] **Step 2: `CODEOWNERS`:** `/.github/ @antoniobruchidev`.
- [ ] **Step 3: README.** A "Sending tickets to Claude" section: what each ticket action does; setup steps (GitHub Pro, branch protection on `main` requiring a pull request with the owner's approving review and no force pushes, require code-owner review, Claude's GitHub app via `/install-github-app`, the secrets for the auth choices used, a fine-grained token for this repo with Issues read/write and Pull requests read entered in the GitHub dialog); that the harness does not verify branch protection; that a ticket closes and wakes its operator once the merge commit is in the checkout the backend restarts on. No tickets folder path.
- [ ] **Step 4: CLAUDE.md** "Current work" names this plan and spec. **followups.md**: add "Codespaces node (brainstorm next)".
- [ ] **Step 5: Run** the YAML check, `scripts/test.sh`, `scripts/test-web.sh` — PASS.
- [ ] **Step 6: Commit** — `docs: Claude workflow and setup for ticket sessions`
- [ ] **Step 7: Eyeballs** (controller, after the commit; feature `ticket-review`): edit shows the new text and the diff; send back shows notes and the operator's revision returns; dismiss shows the reason; the GitHub dialog never shows the token; the Send confirmation shows the exact issue text and the switch; a sent ticket shows its issue link; a merged ticket shows the pull-and-restart line; after pull and restart the ticket is closed and the operator says it got the live wake.

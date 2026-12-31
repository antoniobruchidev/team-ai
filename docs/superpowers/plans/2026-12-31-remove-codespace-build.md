# Remove the Codespace Build Route Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove the Codespace choice of `Start build` and the saved Claude token, delete a token saved by an older version, and tell the owner once.

**Architecture:** The launch code and the token store go. A small module deletes the old file at startup and keeps a "notice due" marker in the data folder; two owner-only calls read and close it, and a banner above the canvas shows it. Everything that follows or cleans up a Codespace build already running stays.

**Tech Stack:** FastAPI, React, pytest, vitest.

**Spec:** `docs/superpowers/specs/2026-12-31-remove-codespace-build-design.md`

## Global Constraints

- Tests run only through `scripts/test.sh` and `scripts/test-web.sh`, one run at a time. If `/media/storage/team-ai-tests` is in use, set `HARNESS_TEST_TMP` to a short new folder under `/media/storage`.
- The token file is `settings.tokens_dir / "codespace_claude_token"`. Its content is never read, logged or returned.
- Not touched: the `Codespace` node, `Preview`, the GitHub token of the `Codespaces` tab, the Routine, `.github/workflows/`, `.devcontainer/`, the installer and its backups, and the `CLAUDE_CODE_OAUTH_TOKEN` environment login in `backend/app/superop/`.
- Kept for old builds: `ROUTES` in `backend/app/store/tickets.py`, `backend/app/codespaces/lifecycle.py`, `_finish_build` in `backend/app/github/watch.py`, and their tests.
- Every commit updates `FILETREE.md` with `/filetree:update` and ends with the attribution line. User-visible changes add a line under `## [Unreleased]` in `CHANGELOG.md` in the same commit.
- Local commits only. No push without the owner's yes.

## Review Focus

- A browser tab left open from the old version presses Start with `codespace`: refused, ticket unchanged (Task 1).
- A Codespace build runs during the update: still followed, and deleted when its pull request opens (Task 1, kept tests).
- The token file cannot be deleted: TeamAI starts, and does not claim that it was (Task 2).
- An old tab saves a Claude token: refused, nothing written, value not repeated (Task 2).
- The notice and the spending-limit banner are due together: both can be read (Task 3).

---

### Task 1: Start build without a Codespace

**Files:**
- Modify: `backend/app/build/launch.py`, `backend/app/api/tickets.py` (`BuildBody.via`, the `launch` call), `frontend/src/components/Tickets.tsx` (`BuildDialog`), `frontend/src/types.ts` (`BuildVia`, the ticket's `route`), `CHANGELOG.md`, `FILETREE.md`
- Test: `backend/tests/cloud_build/test_codespace_route.py`, `backend/tests/api/test_build_api.py`, `frontend/src/test/Tickets.test.tsx`

**Interfaces:**
- Produces: `async def launch(ticket: dict, github, routine, auth: str, *, via: str = "auto") -> tuple[str, str]`; `BuildVia = 'auto' | 'actions'`; ticket `route?: 'routine' | 'actions' | 'codespace' | null`.

- [ ] **Step 1: Write the failing tests**

In `test_build_api.py`, replace `test_build_via_codespace_without_a_claude_token_restores_status`:

```python
def test_build_via_codespace_is_refused_and_changes_nothing(client, operator, fakes):
    _approved(client, operator, fakes)
    r = client.post("/api/tickets/1/build", json={"auth": "subscription", "via": "codespace"})
    assert r.status_code == 422
    row = client.app.state.tickets.get(1)
    assert row["status"] == "approved" and row["route"] is None
    assert client.app.state.codespaces.jobs() == []
```

In `Tickets.test.tsx`, replace `offers Run on Automatic or Codespace…` with `it('has no Run on choice and posts auto')`: open the dialog on an approved plan; `within(dlg).queryByText('Run on')` and `queryByRole('radio', { name: 'Codespace' })` are null; after `Start`, `api.buildTicket` was called with `(2, 'subscription', 'auto')`.

- [ ] **Step 2: Run them and see them fail**

Run: `scripts/test.sh tests/api/test_build_api.py`, then `scripts/test-web.sh src/test/Tickets.test.tsx`
Expected: the two new tests fail (502 instead of 422; the radio is there).

- [ ] **Step 3: Backend**

In `launch.py` delete `_codespace_launch`, `_drop`, `routine_prompt`, `PROMPT_FILE`, `NO_PR`, `CODESPACES_URL`, `ALLOWED_TOOLS`, `DISALLOWED_TOOLS`, the `codespace` branch of `launch`, its two parameters, and the imports left unused. `fire_text` stays. In `tickets.py`: `via: Literal["auto", "actions"]`, and the call passes only `via=body.via`. Change the fake `launch` at `test_build_api.py:162` to the new signature.

- [ ] **Step 4: Split the route tests**

In `test_codespace_route.py` delete the launch tests (`test_codespace_route_only_when_picked` through `test_failing_delete_never_masks_the_launch_error`) and helpers only they use. Keep the rest unchanged: `test_pr_open_finishes_build_codespace`, `test_deadline_notes_ticket`, `test_deadline_spares_a_ticket_with_a_pr`, `test_sweep_notes_expired_build`, `test_dismiss_finishes_both_jobs`, `test_failed_delete_after_pr_is_retried_by_the_reaper`. The module's first line says that it covers Codespace builds started by versions up to 0.4.0.

- [ ] **Step 5: Frontend**

In `BuildDialog` remove `target`, the `Run on` fieldset and the Codespace line; `start` sends `via`; the route line depends only on `routine` and `via`. Update both types.

- [ ] **Step 6: Changelog**

Under `### Removed`: "`Start build` no longer runs in a GitHub Codespace. It uses the claude.ai/code Routine or GitHub Actions. A Codespace build that is still running is followed and cleaned up as before."

- [ ] **Step 7: Run the tests**

Run: `scripts/test.sh tests/cloud_build tests/api/test_build_api.py tests/codespaces`, then `scripts/test-web.sh src/test/Tickets.test.tsx`
Expected: all pass.

- [ ] **Step 8: Commit**: `feat: Start build no longer runs in a Codespace`

### Task 2: No saved Claude token

**Files:**
- Create: `backend/app/codespaces/old_token.py`, `backend/tests/codespaces/test_old_token.py`
- Delete: `backend/app/codespaces/claude_token.py`
- Modify: `backend/app/main.py` (import, line 290), `backend/app/api/codespaces.py`, `frontend/src/components/CodespacesDialog.tsx`, `frontend/src/types.ts` (`CodespacesConfig`), `frontend/src/api/client.ts`, `CHANGELOG.md`, `FILETREE.md`
- Test: `backend/tests/codespaces/test_api.py`, `frontend/src/test/CodespacesDialog.test.tsx`

**Interfaces:**
- Produces, in `old_token.py`: `drop_old_token(settings: Settings) -> None`, `notice_due(settings: Settings) -> bool`, `close_notice(settings: Settings) -> None`. The marker is the empty file `settings.data_dir / "claude-token-removed"`.
- Produces, for Task 3: `GET /api/codespaces/token-notice` → `{"due": bool}`; `DELETE` on the same path → 204; `api.tokenNotice(): Promise<{ due: boolean }>`; `api.closeTokenNotice(): Promise<void>`.

- [ ] **Step 1: Write the failing backend tests**

`test_old_token.py`, with `settings` and `operator` from `conftest.py`. `start(settings)` below is a helper that enters `TestClient(create_app(settings))` with the owner's header, as the `client` fixture does; `saved(settings)` writes `sk-ant-oat01-SECRET` to the token file.

```python
NOTICE = "/api/codespaces/token-notice"

def test_a_saved_token_is_deleted_at_start_and_the_notice_is_due_until_closed(settings, caplog):
    file = saved(settings)
    with start(settings) as c:
        assert not file.exists()
        assert c.get(NOTICE).json() == {"due": True}
    with start(settings) as c:  # still due after a restart
        assert c.get(NOTICE).json() == {"due": True}
        assert c.delete(NOTICE).status_code == 204
        assert c.delete(NOTICE).status_code == 204
        assert c.get(NOTICE).json() == {"due": False}
    with start(settings) as c:
        assert c.get(NOTICE).json() == {"due": False}
    assert "SECRET" not in caplog.text

def test_no_saved_token_no_notice(client):
    assert client.get(NOTICE).json() == {"due": False}

def test_a_token_that_cannot_be_deleted_does_not_stop_the_start(settings, caplog):
    (settings.tokens_dir / "codespace_claude_token").mkdir(parents=True)  # unlink fails on a folder
    with start(settings) as c:
        assert c.get(NOTICE).json() == {"due": False}
    assert "old Claude token not deleted" in caplog.text

def test_the_operator_cannot_read_or_close_the_notice(client, operator):
    assert operator.get(NOTICE).status_code == 403
    assert operator.delete(NOTICE).status_code == 403
```

In `test_api.py`: `FIXED = "github_token must be a string"`; the config is `{"separate_github_token": …}` everywhere; existing tests that used the Claude token use the GitHub token or lose that half; and add:

```python
GONE = "TeamAI no longer keeps a Claude token"

@pytest.mark.parametrize("value", [SECRET, "bad tokené", 5, None])
def test_a_claude_token_is_refused_and_nothing_is_saved(client, settings, value):
    r = client.put("/api/codespaces/config", json={"claude_token": value, "github_token": GH})
    assert r.status_code == 422 and r.json()["detail"] == GONE
    assert SECRET not in r.text and GH not in r.text
    assert not (settings.tokens_dir / "codespace_claude_token").exists()
    assert not (settings.tokens_dir / "codespaces_token").exists()
```

- [ ] **Step 2: Run them and see them fail**

Run: `scripts/test.sh tests/codespaces`
Expected: the new tests fail (404 for the notice, 200 for the save).

- [ ] **Step 3: Implement the backend**

`drop_old_token`: if the token file is there (`os.path.lexists`), create the data folder and the marker, then unlink the file. An `OSError` from either is logged as `old Claude token not deleted (<type name>)` and not raised. `notice_due`: the marker exists and the token file does not. `close_notice`: unlink the marker, a missing one is fine. In `main.py` call `drop_old_token(settings)` where `ClaudeTokenStore` was made. In `api/codespaces.py` add the two owner-only notice calls, remove the Claude parts, and check for `claude_token` in the body before anything else.

- [ ] **Step 4: The settings tab, test first**

In `CodespacesDialog.test.tsx` remove the Claude cases and assert: no element labelled `Claude token`; the text `For the Codespace node and Preview. Leave it empty to use the token from the GitHub tab.`; Save sends `{ github_token: 'ghp-secret' }`, clears the password field before the call resolves, and is disabled while it is empty; Forget calls `forgetCodespacesToken('github_token')`. Then change `CodespacesDialog.tsx`, `CodespacesConfig` (only `separate_github_token`) and `client.ts` (narrower types, plus the two notice calls).

- [ ] **Step 5: Changelog**

Under `### Security`: "TeamAI no longer keeps a Claude token. One saved in `Settings` > `Codespaces` is deleted at the first start, and a notice tells you so. A backup from an upgrade may still hold it: if you use that token nowhere else, revoke it in your Claude account."

- [ ] **Step 6: Run the tests, then search**

Run: `scripts/test.sh tests/codespaces`, then `scripts/test-web.sh src/test/CodespacesDialog.test.tsx`
Expected: all pass.
Run: `grep -rnE "claude_token|ClaudeTokenStore|setup-token" backend/app frontend/src mobile/src`
Expected: only `old_token.py` and the refusal in `api/codespaces.py`.

- [ ] **Step 7: Commit**: `feat: TeamAI no longer keeps a Claude token, and deletes an old one`

### Task 3: The notice and the guides

**Files:**
- Create: `frontend/src/components/TokenNotice.tsx`, `frontend/src/test/TokenNotice.test.tsx`
- Modify: `frontend/src/App.tsx`, `frontend/src/theme.css`, `docs/guide/codespaces.md`, `docs/guide/tickets.md`, `docs/guide/settings.md`, `docs/guide/story.md`, `docs/superpowers/followups.md`, `README.md`, `FILETREE.md`

**Interfaces:**
- Consumes: `api.tokenNotice()`, `api.closeTokenNotice()` from Task 2.

- [ ] **Step 1: Write the failing tests**, `TokenNotice.test.tsx` with a mocked `api`:
  - due: the text below is shown in a `role="status"` element; `OK` calls `closeTokenNotice` once and the notice goes;
  - not due, or `tokenNotice` rejects: nothing is rendered;
  - `closeTokenNotice` rejects: the notice stays and shows the error from `apiMessage`.

  Text: "TeamAI no longer keeps a Claude token. The one saved in Settings > Codespaces was deleted. A backup from an upgrade may still hold it. If you use that token nowhere else, for example not as the GitHub secret for builds, also revoke it in your Claude account: see “The old Claude token” in the Codespaces guide."

- [ ] **Step 2: Run them and see them fail**: `scripts/test-web.sh src/test/TokenNotice.test.tsx`

- [ ] **Step 3: Implement**

`TokenNotice` asks once on load. In `App.tsx` it sits with `LimitBanner` in one `<div className="canvas-notices">`, not on the phone and not while signing in. In `theme.css` that container takes over the position of `.limit-banner` (absolute, top 8px, centred, `z-index: 5`) as a column with an 8px gap, at most `calc(100% - 16px)` wide; both banners keep their look and are no longer placed by themselves. The container lets clicks through (`pointer-events: none`), the banners take them.

- [ ] **Step 4: Guides**
  - `codespaces.md`: two uses; remove the build route from the costs, its own section, setup steps 3 to 5, "Both tokens", the push gap and the known gaps. The cleanup rule for builds stays, marked "started by TeamAI 0.4.0 or older". Add `## The old Claude token` with, in this order: what was deleted and when; that upgrade backups in `~/.local/share/teamai-backups` may still hold it; not to revoke the one in the GitHub secret `CLAUDE_CODE_OAUTH_TOKEN`, and what to do when unsure (new token, into the secret, then revoke the old ones); to wait for a Codespace build that is still running; where to look (claude.ai, `Settings`, `Claude Code`, `Authorization tokens`), that Anthropic does not document it as far as we know and it may have moved; that a token otherwise lasts one year.
  - `tickets.md`: the heading becomes `### Preview`, without the Codespace choice. `settings.md`: line 3 no longer says that the Codespaces fields are unchanged. `README.md`: drop "or to build in one". `story.md`: the "Still open" item says that the route was removed. `followups.md`: remove the build fence item.

- [ ] **Step 5: Full checks**

Run: `scripts/test.sh`, then `scripts/test-web.sh`, then `npm --prefix frontend run build`
Expected: all pass, apart from failures that are also there without this branch; name those.

- [ ] **Step 6: Commit**: `feat: a one-time notice about the deleted Claude token, and the guides`

- [ ] **Step 7: Eyeball tasks**, after the commit, for the owner: the `Start build` dialog; the `Codespaces` tab; the notice alone and together with the spending-limit banner, and that `OK` closes it for good. Filing them is not proof that they work.

## Before the release

The owner checks on their own Claude account that the page for revoking a token is where the guide says. If it is not, the guide changes first.

# Operator Channel Startup Grace Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A wake is never lost because it reached an Operator session in the first seconds after Claude Code started.

**Architecture:** `HarnessMcp._pump_channel` (the `harness` MCP server inside the Operator's Claude Code) waits a fixed grace after `notifications/initialized` before it opens the wake feed for the first time. Wakes that are queued, or that arrive during the grace, stay in the backend's wake queue and are replayed when the feed connects. After the grace nothing changes.

**Tech Stack:** Python 3.13, asyncio, pytest (`scripts/test.sh`).

**Spec:** agreed in chat on 2026-11-15 (small change, no design document). Summary of what was agreed:
- Cause (diagnosed 2026-11-15): after "merge, pull, restart backend", ticket 26's `live` wake (wake 255) was written to the relaunched `harness` Operator 0.47 s after launch. Claude Code dropped it (nothing in the session transcript after the relaunch), and ticket and proposal wakes close on delivery, so nothing re-sent it.
- Fix: a fixed grace of **8 seconds** after `notifications/initialized` before any wake is written. The owner said up to 10 s of delay is acceptable.
- The grace applies to every Operator launch (fresh start, resume, mode switch) and to every wake type.
- Not part of this change: guessing Claude Code's readiness from its behaviour, or changing what "delivered" means.

## Global Constraints

- The grace is **8.0 seconds**, the default of a `HarnessMcp` constructor parameter `channel_grace_s: float`, so tests can set it.
- The grace runs once per MCP session, before the first `channel()` call; a feed restarted after a failure (`channel_retry_s`) does not wait the grace again.
- No wake is written, and `channel.delivered` is not called, before the grace has passed.
- Run tests only with `scripts/test.sh` (3 GB, at most 4 workers). Never bare `pytest`.
- Commit after the task with the message it gives, on a branch (`fix/operator-channel-grace`); `main` is PR-only.

## Review Focus

1. **The session ends during the grace** (Claude Code exits within 8 s). Expected: `serve()` cancels the pump task as it does today, with no error logged and no wake written. Test: `test_channel_session_closed_during_grace_writes_nothing` (Task 1).
2. **A tool call during the grace.** Expected: tools work at once; only wakes wait. Test: `test_tools_answer_during_channel_grace` (Task 1).
3. **A feed failure after the grace.** Expected: retried after `channel_retry_s`, not after another 8 s. Covered by the existing `test_channel_pump_survives_malformed_wakes_and_errors` once it passes `channel_grace_s=0` and still finishes well under the 5 s wait.
4. **The session report from `WsChannel`** (session id and resumability) now reaches the backend about 8 s later, because it is sent when the feed connects. Expected: acceptable, nothing reads it inside the first seconds. No test; the reviewer checks that `backend/app/operator/` code that reads the report does not assume it arrives at launch.
5. **Many wakes queued at launch.** Expected: all replayed after the grace, in the backend's replay order. This is the backend's existing replay; no new test.

---

### Task 1: Hold the wake feed for a startup grace

**Files:**
- Modify: `backend/app/operator/mcp_server.py` (`HarnessMcp.__init__` near line 199, `_pump_channel` near line 302)
- Test: `backend/tests/operator/test_mcp_server.py`
- Modify: `docs/guide/operator.md` (one sentence after line 9)

**Interfaces:**
- Produces: `HarnessMcp(api, slug, channel, channel_retry_s: float = 2.0, channel_grace_s: float = 8.0)`. `_main()` keeps calling `HarnessMcp(api, slug, channel)`, so production gets 8.0.

- [ ] **Step 1: Make the existing channel tests skip the grace**

In `test_channel_wake_is_written_and_acknowledged` and `test_channel_pump_survives_malformed_wakes_and_errors`, construct `HarnessMcp(..., channel_grace_s=0)`. Add a `calls` counter to `FakeChannel.__call__` (incremented on each call) for the new tests.

- [ ] **Step 2: Write the failing tests**

Each sends `initialize` and then `notifications/initialized` like the existing channel test, with `FakeChannel([wake])`.

```python
async def test_channel_waits_the_grace_before_the_first_wake(api, owner):
    # channel_grace_s=0.5
    # within 0.3 s of `initialized`: asyncio.wait_for(s.recv(), 0.3) raises TimeoutError,
    #   channel.calls == 0 and channel.acked == []
    # then s.recv() (wait_for 5 s) returns the channel notification for the wake,
    #   and channel.acked == [wake id]

async def test_tools_answer_during_channel_grace(api, owner):
    # channel_grace_s=5
    # right after `initialized`, s.call("get_workflow") returns a non-error result
    # and channel.calls == 0

async def test_channel_session_closed_during_grace_writes_nothing(api, owner):
    # channel_grace_s=5; leave the Session right after `initialized`
    # channel.calls == 0 and channel.acked == []; no exception escapes the `async with`

def test_channel_grace_defaults_to_eight_seconds():
    # inspect.signature(HarnessMcp).parameters["channel_grace_s"].default == 8.0
```

- [ ] **Step 3: Run them to verify they fail**

Run: `scripts/test.sh tests/operator/test_mcp_server.py -q`
Expected: FAIL. The constructor rejects `channel_grace_s` (TypeError), and the default test fails with KeyError.

- [ ] **Step 4: Implement the grace**

Add `channel_grace_s: float = 8.0` to `HarnessMcp.__init__`, store it, and mention it in the docstring: "the first `channel()` call waits `channel_grace_s` after `initialized`, because Claude Code drops a channel notification that arrives while it is still starting". In `_pump_channel`, `await asyncio.sleep(self.channel_grace_s)` once, before the `while True` loop. Add a one-line comment naming the cause (ticket 26's wake was lost 0.47 s after a relaunch).

- [ ] **Step 5: Run the tests to verify they pass**

Run: `scripts/test.sh tests/operator/test_mcp_server.py -q`
Expected: all pass, with the file's run time not noticeably longer than before (no test waits 8 s).

- [ ] **Step 6: Document it**

In `docs/guide/operator.md`, after the paragraph at line 9, add: "When the Operator starts or restarts, wakes wait about 8 seconds before reaching it, so that a session still starting does not drop them; a wake waiting from before a restart, such as a ticket going live, arrives then."

- [ ] **Step 7: Run the full backend suite**

Run: `scripts/test.sh -q`
Expected: all pass (1595 before this change plus the 4 new tests).

- [ ] **Step 8: Commit**

```bash
git add backend/app/operator/mcp_server.py backend/tests/operator/test_mcp_server.py docs/guide/operator.md docs/superpowers/plans/2026-11-15-operator-channel-startup-grace.md
git commit -m "fix(operator): hold channel wakes for 8 s after startup so a relaunched session does not drop them"
```

Then push the branch, open a PR with `gh pr create`, and file the eyeball task below after the commit. Do not claim the live behaviour works before the owner checks it.

**Eyeball (owner):** with the `harness` Operator running, merge a ticket's PR, pull, and restart the backend. About 8 s after the Operator relaunches, its pane shows "Ticket N is live: ... Rebuild your workflow with it." and the session takes a turn on it.

## Change after the final review

The review found that sleeping before the first `channel()` call also delays `WsChannel`'s session report (sent on connect) by the grace. In an `operator_os_user` setup, that turned a session exiting on its own within 8 s into "not resumable" (`service.py` `_close`), and left Stop without its SIGKILL fallback in that window (`_killer` needs the report's pid). So the feed now opens at `initialized` and only the writing of each wake waits until `channel_grace_s` after it (`writable_at`). A wake is still acknowledged only after it is written. Test: `test_channel_feed_opens_at_once_during_the_grace`.

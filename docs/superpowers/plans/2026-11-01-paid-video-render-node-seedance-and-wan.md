# Paid Video Render Node Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A built-in `video_render` node that renders one clip through Seedance 2.5 (Together) or Wan 2.7 (DeepInfra), shows its estimated price on the write-approval card before anything is spent, and writes it2v's run ledger into Storage folders.

**Architecture:** The engine gains a generic, free quote step: a write node may compute a `Quote` before the approval, and the quote rides on the card, the Telegram page and the approval event. The render node is a built-in (repo-reviewed, runs in the backend process, so it reaches its own frames host without the sandbox's `lan` question). Its pure parts (ledger, hosting, provider clients) are separate modules under `backend/app/render/`. A small `unhost` node deletes a hosted predecessor clip when the owner clicks "keep". The Display window learns to play a clip from a Storage folder.

**Tech Stack:** Python 3 / FastAPI / asyncio / pydantic / httpx (tests: pytest, pytest-asyncio, respx); React + TypeScript (tests: vitest).

**Spec:** `docs/superpowers/specs/2026-10-31-paid-video-render-node-seedance-and-wan-design.md`

## Global Constraints

- Tests only through `scripts/test.sh` (backend) and `scripts/test-web.sh` (frontend); never bare `pytest`/`vitest`.
- No test spends money: every provider call goes through respx with `assert_all_mocked=True`; no test reaches the network.
- One approval buys at most one provider submission. No batch mode. No automatic retry of a submission.
- An ambiguous submit (timeout, 5xx, connection lost after sending) is recorded `billed: "unknown"` and never resubmitted. Polls and downloads may retry.
- Prices (USD per second of output): Seedance `480p` 0.115, `720p` 0.249; Wan `720P` 0.10, `1080P` 0.15.
- Seedance: `seconds` integer string 4–30; endpoint `https://api.together.xyz/v2/videos`; model `ByteDance/Seedance-2.5`; job polled at `GET {API}/{id}` until `status` is `completed` or `failed`; clip at `outputs.video_url`.
- Wan: endpoint `https://api.deepinfra.com/v1/inference/Wan-AI/Wan2.7-I2V`, synchronous POST (timeout 900 s); `duration` integer 2–15; `first_clip` 2–10 s and the new `duration` strictly greater than the predecessor's; defaults `duration: 5`, `resolution: "720P"`, `prompt_extend: false`, `watermark: false`; prompt ≤ 5000, negative_prompt ≤ 500, seed 0–2147483647; exactly one of `first_frame` / `first_clip`.
- Secrets by name only: `TOGETHER_API_KEY`, `DEEPINFRA_TOKEN`. Never logged, never in an event.
- Hosted files: name `sha256(bytes).hex() + ext`; served at `https://antoniobruchidev.mooo.info/f/<name>`; swept when older than 86400 s; types `.png .jpg .jpeg .webp .mp4` only.
- Ledger layout exactly as it2v: `runs/NNN-name.json`, `runs/NNN-name.result.json`, `runs/NNN-name.attempts.jsonl`, clip `NNN-name.mp4` in the clips folder.
- Commit after each task with the message the task gives. UI claims are listed for eyeball tasks after the commit, never asserted from a filed task.

## Review Focus

1. A frame file deleted or renamed between the card and the approval: the node fails before hosting or submitting, `billed: false`, nothing published. (Task 5, `test_frame_gone_after_approval_spends_nothing`.)
2. A spec whose frame field is an `https://` URL or `../` path instead of a frames-folder file: refused at the quote, before the card, with a message naming the field. (Task 5, `test_quote_refuses_url_or_escaping_frame`.)
3. The job completes but the clip download fails: the result says `ok: false`, `billed: true`, keeps `job_id` and `video_url`, and the next run resumes the download without a submit. (Task 5, `test_download_failure_then_resume_downloads_without_submit`.)
4. The provider reports a cost different from the table: both `cost_estimate` and `cost_reported` are in the result. (Task 5, `test_reported_cost_recorded_beside_estimate`.)
5. The frames host is unreachable from the backend (hairpin NAT): the hosted check fails before submit, `billed: false`, the message says which URL did not serve. (Task 5, `test_unserved_hosted_url_spends_nothing`.)

---

### Task 1: Quote step before the write approval

**Files:**
- Modify: `backend/app/nodes/base.py` (add `Quote`, `NodeType.quote`, `NodeType.spends_money`, `NodeType.secret_names`)
- Modify: `backend/app/nodes/registry.py` (`export` adds `"spends_money"` and `"secrets"`)
- Modify: `backend/app/engine/runner.py` (`_gate`, `_tool_gate`, `_write_decision`, `write_gate`)
- Test: `backend/tests/engine/test_quote_gate.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Quote: cost_usd: float; lines: tuple[str, ...] = ()` in `app.nodes.base`.
  - `NodeType.quote(self, ctx: RunContext, inputs: dict, config: BaseModel) -> Quote | None` (default `None`). May raise `NodeError` to fail the node before any card. Must not spend or publish.
  - `NodeType.spends_money: ClassVar[bool] = False`; `NodeType.secret_names(self) -> list[str]` (default `[]`).
  - `RunManager.write_gate(..., quote: Quote | None = None)`.
  - Event `write_approval_requested` payload gains `"quote": {"cost_usd": float, "lines": [str]}` when a quote exists.
  - Page text: when a quote exists it starts, after the `<title> wants to run…` sentence, with `Price: $X.XX (estimate).` then each line followed by `. `.

- [ ] **Step 1: Write the failing tests** in `test_quote_gate.py`, using the fixtures and a test-only node type registered in the test (a write node whose `quote` returns `Quote(1.245, ("resumes nothing",))`, and one whose `quote` raises `NodeError("bad spec")`):
  - `test_quote_rides_on_the_card_and_page`: `req.payload["quote"] == {"cost_usd": 1.245, "lines": ["resumes nothing"]}`; the opened page text contains `"Price: $1.25 (estimate). resumes nothing. "`.
  - `test_quote_error_fails_before_any_card`: run fails with node error `"bad spec"`; no `write_approval_requested` event; `manager.escalations.opened == []`.
  - `test_tool_call_gets_the_same_quote`: the node called as a tool by an `llm_call` (reuse `tests/nodes/test_llm_tools.py` helpers) produces a `write_approval_requested` with the same `quote`.
  - `test_read_node_quote_is_never_called`: a read node whose `quote` would raise still completes.
  - `test_export_carries_spends_money_and_secrets`: `registry.export()` entries have `"spends_money"` and `"secrets"` keys; builtins export `False` and `[]`.
- [ ] **Step 2: Run** `scripts/test.sh tests/engine/test_quote_gate.py` — Expected: FAIL (`Quote` not defined).
- [ ] **Step 3: Implement.** In `_gate` and `_tool_gate`, after the code-gate check and only when `node_type.effect(config) == "write"`, call `quote = await node_type.quote(NodeContext(self, live, nid, iteration), inputs, config)`; a `NodeError` propagates (fails the node; in `_tool_gate` convert to `ToolRefused(str(e))`). Pass `quote` through `_write_decision` into `write_gate`. Format the dollar figure with `f"{cost_usd:.2f}"`.
- [ ] **Step 4: Run** `scripts/test.sh tests/engine` — Expected: PASS (existing write-gate tests unchanged).
- [ ] **Step 5: Commit** `git commit -m "feat: a write node can quote its price on the approval card"`

### Task 2: it2v ledger

**Files:**
- Create: `backend/app/render/__init__.py`, `backend/app/render/ledger.py`
- Test: `backend/tests/render/test_ledger.py`

**Interfaces:**
- Produces (all take `runs: Path`, the mounted runs folder):
  - `ID = re.compile(r"^(\d{3})-[a-z0-9][a-z0-9-]*$")`; `class LedgerError(ValueError)`.
  - `check_id(runs, run_id: str) -> None` — raises when the id does not match `ID`, or another `NNN-*.json` spec with the same number and a different name exists.
  - `read_spec(runs, run_id) -> dict | None`, `read_result(runs, run_id) -> dict | None`.
  - `write_spec(runs, spec: dict) -> Path` — overwrites `runs/<id>.json` (indent 2, trailing newline).
  - `write_result(runs, run_id, fields: dict) -> Path` — appends any existing result as one JSON line to `<id>.attempts.jsonl`, then writes (it2v `write_result`).
  - `update_result(runs, run_id, fields: dict) -> Path` — merges into the existing result in place, no archive.
  - `predecessor(runs, chain_from: str, duration: int) -> dict` — returns the predecessor's result; raises `LedgerError` with it2v's messages when it is missing, not `ok`, its `duration` is outside 2–10, or `duration <= predecessor duration`.

- [ ] **Step 1: Write the failing tests**: `test_check_id_refuses_bad_pattern`, `test_check_id_refuses_number_taken_by_other_name` (`012-a.json` exists → `check_id(runs, "012-b")` raises; `"012-a"` passes), `test_write_result_archives_previous`, `test_update_result_does_not_archive`, `test_predecessor_rules` (one case per rule, `duration` 6 after a 5 s clip passes, 5 after 5 raises).
- [ ] **Step 2: Run** `scripts/test.sh tests/render/test_ledger.py` — Expected: FAIL (module missing).
- [ ] **Step 3: Implement** the functions above; JSON with `indent=2` and a trailing newline, as it2v writes.
- [ ] **Step 4: Run** the tests — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat: it2v run ledger for the render node"`

### Task 3: Hosting frames and clips

**Files:**
- Create: `backend/app/render/hosting.py`
- Test: `backend/tests/render/test_hosting.py`

**Interfaces:**
- Produces:
  - `HOSTED_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".mp4"}`; `MAX_AGE_S = 86400`.
  - `hosted_name(src: Path) -> str` — sha256 of the bytes + lower-cased suffix; raises `ValueError` for another type.
  - `host(src: Path, hosted: Path, base_url: str) -> str` — copies to `hosted/<name>` when absent (write to a temp name in `hosted`, then `os.replace`), touches the mtime when present, returns `base_url.rstrip("/") + "/" + name`.
  - `sweep(hosted: Path, now: float, max_age: float = MAX_AGE_S) -> list[str]` — deletes regular files with a hosted type older than `max_age`; never follows symlinks or descends into folders; returns the deleted names.
  - `unhost(hosted: Path, name: str) -> bool` — deletes `hosted/<name>` when `name` is a plain hosted name; `False` when absent.
  - `async check_served(url: str, client: httpx.AsyncClient) -> None` — `GET` with `Range: bytes=0-0`, follow no redirects; raises `ValueError(f"{url} did not serve: HTTP {code}")` unless 200/206.

- [ ] **Step 1: Write the failing tests**: `test_same_bytes_same_name_no_second_copy`, `test_refuses_other_types`, `test_sweep_deletes_only_old_hosted_files` (a 25 h old `.png` goes, a 1 h old one and a `.txt` stay, a symlink is untouched), `test_unhost_refuses_paths` (`"../x.png"`, `"a/b.png"` → `False`, nothing deleted), `test_check_served_raises_on_404` (respx).
- [ ] **Step 2: Run** `scripts/test.sh tests/render/test_hosting.py` — Expected: FAIL.
- [ ] **Step 3: Implement** as specified.
- [ ] **Step 4: Run** the tests — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat: content-addressed hosting for render frames and clips"`

### Task 4: Provider clients

**Files:**
- Create: `backend/app/render/providers.py`
- Test: `backend/tests/render/test_providers.py`

**Interfaces:**
- Produces:
  - `class SpecError(ValueError)`; `class Ambiguous(Exception)` (the request may have been accepted; carries `.detail`); `class Rejected(Exception)` (refused before a job existed; carries `.detail`).
  - `@dataclass class Outcome: video_url: str | None; job_id: str | None; cost_reported: float | None; status: str; error: str | None`.
  - `class Provider(Protocol)`: `name: str`, `secret: str`, `frame_fields(payload) -> list[tuple[str, str]]` (JSON-pointer-ish key path, value) for every frame reference, `with_urls(payload, urls: dict[str, str]) -> dict`, `validate(payload) -> None` (raises `SpecError`), `estimate(payload) -> float`, `async submit(payload, token, client) -> Outcome` (raises `Rejected` / `Ambiguous`), `async poll(job_id, token, client) -> Outcome` (Together only; Wan raises `NotImplementedError`), `seconds(payload) -> int`.
  - `SEEDANCE: Provider`, `WAN: Provider`, `PROVIDERS = {"seedance": SEEDANCE, "wan": WAN}`.
  - Wan `submit` sends `build_payload` defaults applied; returns `Outcome(status="completed", video_url=body["video_url"], job_id=body.get("request_id"), cost_reported=body.get("inference_status", {}).get("cost"))`.
  - Classification for both: HTTP 4xx → `Rejected`; HTTP 5xx, `httpx.TimeoutException`, `httpx.TransportError` after the request was sent → `Ambiguous`. `poll` never classifies as `Rejected`.

- [ ] **Step 1: Write the failing tests**: validation tables ported from `it2v/scripts/dispatch_together.py::validate` and `it2v/scripts/deepinfra_wan.py::validate` (one parametrized test per provider, each it2v rule one case, message substring asserted); `test_estimates` (`SEEDANCE` 720p 4 s → 0.996; `WAN` 720P 5 s → 0.5); `test_4xx_is_rejected`, `test_5xx_and_timeout_are_ambiguous` (respx); `test_poll_returns_completed_outcome`; `test_with_urls_replaces_only_frame_fields`.
- [ ] **Step 2: Run** `scripts/test.sh tests/render/test_providers.py` — Expected: FAIL.
- [ ] **Step 3: Implement** with `httpx.AsyncClient` passed in (the test seam). Frame fields: Seedance `media.frame_images[i].input_image`; Wan `first_frame`, `last_frame`. Never log headers.
- [ ] **Step 4: Run** the tests — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat: Seedance and Wan clients with money-safe error classes"`

### Task 5: The `video_render` node

**Files:**
- Create: `backend/app/nodes/builtin/video_render.py`
- Modify: `backend/app/nodes/builtin/__init__.py` (append `VideoRender` to `BUILTIN_NODES`)
- Modify: `backend/app/nodes/base.py` (`StorageMount` gains `storage_id: str = ""`)
- Modify: `backend/app/engine/runner.py` (`storage_mounts` fills `storage_id=w.storage_id`)
- Modify: `backend/app/main.py` (set `VideoRender.secrets = app.state.secrets` and `VideoRender.client_factory` at startup; reset to `None` at shutdown, beside `CodespaceNode.service`)
- Test: `backend/tests/nodes/test_video_render.py`

**Interfaces:**
- Consumes: `Quote` (Task 1); ledger (Task 2); hosting (Task 3); `PROVIDERS`, `Outcome`, `Rejected`, `Ambiguous`, `SpecError` (Task 4).
- Produces:
  - Type `video_render`, family `"media"`, title `"Video render"`, `spends_money = True`, `effect` → `"write"`, `network` → `(True, False)`, `secret_names()` → `["TOGETHER_API_KEY", "DEEPINFRA_TOKEN"]`.
  - Config: `provider: Literal["seedance", "wan"]`, `hosted_base_url: str = "https://antoniobruchidev.mooo.info/f/"`, `poll_every_s: float = 15`, `poll_limit_s: float = 3600`.
  - Inputs: `spec` (json); storage ports `runs` (read-write), `clips` (read-write), `frames` (read), `hosted` (read-write).
  - Outputs: `result` (json, the final ledger entry plus `"hosted_name"` when a predecessor clip was hosted), `clip` (json `{"storage": <clips storage_id>, "path": "<id>.mp4"}`), `cost` (number, the estimate).
  - Class attributes set by the app: `secrets: SecretStore | None`, `client_factory: Callable[[], httpx.AsyncClient] | None`.

Behaviour (the tests pin each line):
- `quote`: validates the spec shape (`id`, `brief`, `payload`, optional `chain_from`, `notes`), `check_id`, every frame field is a relative path inside `frames` with a hosted type and the file exists (no `http(s)://`, no `..`, no absolute), `provider.validate` on the payload with placeholder URLs, `predecessor` rules and its clip exists in `clips` for a chain; returns `Quote(estimate, lines)` where lines include the provider and model, `"re-spends on a run that already succeeded"` when `read_result(...).ok` is true, and `f"resumes job {job_id}: no new charge"` with `cost_usd=0.0` when a provisional `status: "submitted"` result with a `job_id` exists for this id and the stored spec's payload equals the incoming payload.
- `run`, resume case: poll and download only; never calls `submit`.
- `run`, new submission, in this order: re-check every frame file (missing → `NodeError`, result `billed: false`, nothing hosted); `sweep(hosted)`; host frames (and the predecessor clip for a chain, as Wan `first_clip`); `check_served` each URL (failure → `NodeError`, `billed: false`); `write_spec`; draw and write back a Wan seed when absent (`secrets.randbelow(2147483648)`); `write_result(..., {"ok": False, "status": "submitting", "billed": "unknown", "cost_estimate": est})` **before** the request leaves; `submit` exactly once; on `Rejected` → `update_result` `billed: false, status: "rejected", error`; on `Ambiguous` → `update_result` `billed: "unknown", status: "ambiguous"` and `NodeError`; on acceptance (Seedance) → `update_result` `status: "submitted", job_id`, then poll (poll errors retry until `poll_limit_s`, then `NodeError` with the result left `submitted`); on completion download to `clips/<id>.mp4` (an existing clip is first renamed to `<id>.takeK.mp4`, K the next free integer from 1); final `update_result` `ok: true, billed: true, video_url, job_id, local_path: "assets/clips/<id>.mp4", cost_estimate, cost_reported, seconds|duration, resolution, hosted_url` (when a clip was hosted).
- A missing secret fails the node before the card (raised from `quote`).

- [ ] **Step 1: Write the failing tests** (respx, `assert_all_mocked=True`; the four storage ports as `tmp_path` folders through a stubbed `ctx.storage_mounts`):
  - `test_quote_prices_seedance_and_wan` (0.996 for 720p/4 s; 0.5 for 720P/5 s)
  - `test_quote_refuses_url_or_escaping_frame` (Review Focus 2)
  - `test_quote_warns_respend_on_success`
  - `test_rejected_card_sends_nothing` (through `RunManager`: decide reject → zero respx calls, no files in `runs`)
  - `test_one_approval_one_submit` (Seedance: exactly one POST)
  - `test_ambiguous_submit_is_unknown_and_not_resubmitted` (POST times out → one POST, result `billed: "unknown"`, node failed)
  - `test_poll_failure_retries_poll_never_submit` (two poll 500s then completed → one POST, three GETs)
  - `test_stopped_mid_render_leaves_provisional_then_resume_polls_without_submit` (stop during poll → result `status: "submitted"` with `job_id`; next run with the same spec quotes `0.0` with the resume line and makes zero POSTs)
  - `test_wan_provisional_written_before_request` (the result file says `status: "submitting"` when respx sees the POST)
  - `test_frame_gone_after_approval_spends_nothing` (Review Focus 1)
  - `test_unserved_hosted_url_spends_nothing` (Review Focus 5)
  - `test_download_failure_then_resume_downloads_without_submit` (Review Focus 3)
  - `test_reported_cost_recorded_beside_estimate` (Review Focus 4)
  - `test_chain_hosts_local_clip_as_first_clip` (Wan payload sent has `first_clip == base + sha256(clip)+".mp4"`, result has `hosted_url`, output `result["hosted_name"]`)
  - `test_redo_archives_result_and_renames_clip` (`.attempts.jsonl` gains one line; old clip becomes `.take1.mp4`)
  - `test_seed_written_back_into_spec`
  - `test_missing_secret_fails_before_card`
- [ ] **Step 2: Run** `scripts/test.sh tests/nodes/test_video_render.py` — Expected: FAIL.
- [ ] **Step 3: Implement** `VideoRender` as specified.
- [ ] **Step 4: Run** `scripts/test.sh` — Expected: PASS (whole backend suite).
- [ ] **Step 5: Commit** `git commit -m "feat: video_render node, priced, one submission per approval, it2v ledger"`

### Task 6: `unhost` node

**Files:**
- Create: `backend/app/nodes/builtin/unhost.py`; Modify: `backend/app/nodes/builtin/__init__.py`
- Test: `backend/tests/nodes/test_unhost.py`

**Interfaces:**
- Consumes: `hosting.unhost` (Task 3); `result["hosted_name"]` (Task 5).
- Produces: type `unhost`, family `"media"`, effect `"read"`; inputs `result` (json), `action` (text), storage `hosted` (read-write); config `keep_label: str = "keep"`; output `removed` (boolean).

- [ ] **Step 1: Write the failing tests**: `test_keep_removes_the_hosted_clip`, `test_other_action_keeps_it`, `test_no_hosted_name_is_a_no_op` (`removed` is `False` in the last two).
- [ ] **Step 2: Run** `scripts/test.sh tests/nodes/test_unhost.py` — Expected: FAIL.
- [ ] **Step 3: Implement** with `hosting.unhost(mount.host, name)`.
- [ ] **Step 4: Run** the tests — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat: unhost a chained clip when the owner keeps the take"`

### Task 7: The price on the card, and secrets for built-ins in the inspector

**Files:**
- Modify: `frontend/src/types.ts` (`NodeTypeInfo.spends_money?: boolean`, `NodeTypeInfo.secrets?: string[]`)
- Modify: `frontend/src/store/run.ts` (`PendingWrite.quote?: { cost_usd: number; lines: string[] }`, read from the event payload)
- Modify: `frontend/src/components/WriteApprovalDialog.tsx` (a `.wa-price` block above the inputs: `Price: $X.XX (estimate)` and one line per quote line)
- Modify: `frontend/src/components/Inspector.tsx` (`SecretFields` for `info.secrets` when `info.library` is null)
- Modify: the stylesheet holding `.wa-config` (add `.wa-price`)
- Test: `frontend/src/test/WriteApprovalDialog.test.tsx`, `frontend/src/test/runStore.test.ts` (or the existing reducer test file)

- [ ] **Step 1: Write the failing tests**: the reducer keeps `quote` from `write_approval_requested`; the dialog shows `Price: $1.25 (estimate)` and the line `re-spends on a run that already succeeded` for a quote of `{cost_usd: 1.245, lines: [...]}`; no price block without a quote; the inspector shows secret fields for a built-in whose `secrets` is `["TOGETHER_API_KEY"]`.
- [ ] **Step 2: Run** `scripts/test-web.sh` — Expected: FAIL.
- [ ] **Step 3: Implement.** The price block comes first in the dialog, before the inputs, in a size the owner cannot miss.
- [ ] **Step 4: Run** `scripts/test-web.sh` — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat: the approval card shows the quoted price"`. Eyeball claims to file after the commit: the price is the first thing on the card on desktop and phone; secrets fields appear on a Video render node.

### Task 8: Display plays a clip from Storage

**Files:**
- Modify: `backend/app/nodes/builtin/display.py` (optional input `clip` (json))
- Modify: `frontend/src/components/DisplayWindow.tsx` (when the last run's inputs hold a `clip` `{storage, path}`, render `<video controls preload="metadata">` with the storage download URL the Storage view already builds; markdown stays below)
- Test: `backend/tests/nodes/test_basic_nodes.py` (Display accepts `clip`), `frontend/src/test/DisplayWindow.test.tsx`

- [ ] **Step 1: Write the failing tests**: a Display with buttons and a `clip` input still waits and emits the click; the window renders a `video` element whose `src` is the download URL for `{storage: "clips", path: "017-a.mp4"}` in the current workflow; a `clip` whose `path` contains `..` or is absolute renders no video.
- [ ] **Step 2: Run** `scripts/test.sh tests/nodes/test_basic_nodes.py` and `scripts/test-web.sh` — Expected: FAIL.
- [ ] **Step 3: Implement.** Reuse the URL helper from `frontend/src/components/storage/StorageView.tsx` (move it to a shared module if it is local). No change to `markdown.ts`: it stays the boundary, with no media.
- [ ] **Step 4: Run** both suites — Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat: the Display window plays a clip from a Storage folder"`. Eyeball claim: a rendered take plays in the Display window, with the verdict buttons under it.

### Task 9: Operator guidance and follow-ups

**Files:**
- Modify: `.claude/skills/operator/SKILL.md` (a short "Paid render" section: spec shape and id rule, frames as paths in the frames folder, the wiring `operator → video_render → display(buttons: keep, another take, revise)` and `video_render.result + display.action → unhost`, the four Storage nodes and their access, that a rejected card arrives as `write rejected: <note>`)
- Modify: `docs/superpowers/followups.md` (under "A trust switch": it must skip no node whose type has `spends_money`)

- [ ] **Step 1: Write the sections.** No test.
- [ ] **Step 2: Commit** `git commit -m "docs: operator guidance for paid renders"`

## Calls made in this plan (beyond the design)

- Built-in node, not library: repo-reviewed code, runs in the backend process, gets secrets from the store, and reaches the frames host without the sandbox's `lan` question. The design left this to the builder.
- A resume still shows a card, priced $0.00 with "resumes job …: no new charge". The design allowed skipping it; a card costs nothing and keeps one rule: every run of this node asks.
- Wan is synchronous, so its provisional entry is written before the POST (`status: "submitting"`); a Wan run that dies mid-request cannot be resumed, only recorded `billed: "unknown"`.
- A redone take's clip is kept as `<id>.takeK.mp4`, matching the take files already in it2v.
- Unhosting is a separate `unhost` node fed by the render result and the Display click, so the render node never fires on a click.

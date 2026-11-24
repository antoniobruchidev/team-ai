# Follow-ups

Open items found after a stage merged, not yet planned. Move an item into a plan when one takes it.

## Phone

- **Layout when the phone is upright** (2026-10-27, eyeball #24): the side panels cover most
  of the screen, leaving about half as canvas, and the minimap covers most of that.
- **Export through the phone's share menu** (`navigator.share` with the file) instead of a
  download.

## Operator terminal pane

- **`server:harness - no MCP server configured with that name` at startup** (2026-10-26, when
  running as harness-operator). Cosmetic: wakes still arrive (the run-end wake and the
  approval page both reached the operator in the walk-through). Probable cause: a startup
  race, since the harness-operator cannot write `__pycache__` into the repo and its MCP
  server compiles from source on every start. Not verified.

## Node library

- **Prompt-injection detection node.** Until it exists, every write call waiting for the owner
  is the filter.
- **A trust switch per workflow** (or per node) to skip the write approval for a node the owner
  trusts. It must skip no node whose type has `spends_money`: a paid render asks every run.
- **Tracebacks show the wrong source line** (2026-10-28, run bbc152327688,
  `lib:read-markdown@1`). An error raised at line 13 of the node's code showed
  `self._real.write("LOG " + line + "\n")` for that frame: the line number is right, the text
  is line 13 of the runner's `BOOTSTRAP`. Cause (checked in `subprocess_runner.py`): the
  bootstrap runs as `<string>` and `exec(payload["code"], ns)` compiles the node code under
  the same filename, so traceback looks the line up in the bootstrap's source. Fix: compile the
  node code under its own filename (e.g. `compile(code, "<node>", "exec")`) and register its
  text in `linecache` so the right line prints.

## Sandbox

- **Expressions can still freeze the backend.** An approved, pathological expression on a huge nested input (tens of MB) can freeze the backend for tens of seconds; memory stays bounded. Proposed fix: evaluate expressions in a long-lived sandboxed worker process with a timeout and memory limit, restarted on overrun.
- **Home network gaps.** LAN devices with global IPv6 addresses and the router's public IP (hairpin NAT) stay reachable with `lan` off. Multicast and broadcast destinations are not dropped (unverified whether pasta relays them).
- **The Storage cap is not a quota.** It is checked about every second and once at the end, so a fast writer can overshoot by up to a few GB before it is stopped. The 2 GB free-disk floor doesn't account for the cap.
- **Pasted Operator code can skip approval.** If the owner copies Operator code into a library version and drops a non-default limits value it used, the code publishes without asking. Closing it needs the gate to remember seen code by its body alone.
- **Concurrent uploads** into one managed Storage node can together pass its cap (each is checked against the size before the others write).
- **Messages that name the wrong cause.** A full disk under a read-write Storage folder is reported as "scratch space full". Rarely, two simultaneous out-of-memory kills give the wrong memory message.
- **Caught late, not refused early.** An unwired storage input, or a library output typed `storage`, passes validation and fails at run time with `storage <port>: not mounted`.
- **Telegram retry page.** After a failed package install, the "Tap Approve to retry" page drops the `network: on` line.
- **Storage previews.** Image kinds other than png, jpeg, gif and webp (bmp, avif, tiff, heic) show a broken preview instead of only a download link. The card relists on every run status change, not only when a run ends.
- **Blocked home-network connections hang** until they time out (dropped, not rejected).
- **Tests to add.** A real-sandbox test that code cannot flush the nft rules or delete routes; a real IPv6 ULA drop probe; the installer's kill-on-timeout branch; uppercase and missing file extensions on downloads. Real tests leave an empty `teamai-sbxtest.slice` behind.

## Tickets

- **Codespaces node (brainstorm next).** A node that runs work in a GitHub Codespace.
- **A crash between GitHub creating the issue and the backend recording it** can leave the ticket `open`, so a resend makes a second issue. Record the intent before the request, or look for an existing issue first.
- **Edit has no revision guard.** Two tabs editing one ticket overwrite each other without either seeing it. Send the base revision and answer 409 on a mismatch, as Send does.
- **An open ticket detail does not refresh.** Only the list polls, so a detail keeps showing `returned` after the operator revises, or `sent` after the poll marks it merged, until the owner picks the ticket again.
- **The GitHub token probe does not check the Issues write permission.** A read-only token is accepted and fails at the first Send.
- **A token stored before the operator got its own OS user stays readable** by the operator's Bash until the owner presses Forget; the GitHub dialog refuses new tokens then but does not suggest Forget.
- **`Bash(git push origin claude/*)` also matches `claude/x:other`**, which pushes to (or deletes) another unprotected branch. Branch protection still guards `main`; a push wrapper that checks the refspec would close it.
- **The first real Send to Claude is the end-to-end test** of the workflow: issue, session, a pull request opened by Claude's app (not a link), your approval, merge, pull, closed and woken.

## Phone voice

- **Wake causes never expire.** A voice message that gets no reply leaves an `owner` cause pending, so the next unrelated reply buzzes. Clear causes when the operator stops or restarts.
- **The wake replay in `wake.py` parses `value_json` without a guard.** A corrupt row breaks the channel replay. The backend writes that column itself, so this is unlikely.
- **Desktop dialogs are not on the phone.** The human-input and write-approval dialogs, toasts and Display windows show only on the canvas. On the phone the operator handles them.
- **The Stop hook's transcript fallback** (used only when `last_assistant_message` is missing) does not skip sidechain entries and can read a transcript that lags.
- **The transcriber's stderr drain stops** on a single stderr line over 1 MB with no newline. The timeout kill recovers.
- **An indented hint directly under a menu's last choice** is joined onto that choice's label.
- **A voice message sent mid-turn may tag the wrong reply.** Causes collect per workflow and are cleared by the next reply. If Claude Code runs the queued message as a separate turn, the turn that actually answers it is silent. Check in the live test; if so, carry an `owner` cause over to the next reply.
- **The transcriber lock wait has no limit**, and **buzzes in flight are not drained at shutdown**.
- **`python -m` puts the repo root first on the import path** for both the Stop hook and the MCP server. `-P` would fix it, but needs Python 3.11 or later in the operator venv.
- **A key press can land between a clip's paste and its Enter.** The two writes are 150 ms apart. A key press only comes from an owner tap.

## Cloud build

- **Recheck the Routine API version header.** `ROUTINE_API_VERSION` in `backend/app/build/routine.py` targets an experimental API; compare it with https://platform.claude.com/docs/en/api/claude-code/routines-fire.
- **The Routine prompt lives in the guide** (`docs/guide/routine-prompt.md`). The prompt is set at claude.ai/code, so a change there is not picked up from the repo; paste the new text into the Routine by hand.
- Deferred from the final review:
  - M5: the first design approval may adopt an existing `feat/<slug>` branch that equals main.
  - `begin_launch` should assert `plan_commit`.
  - `session_url` is checked by prefix only.
  - Any 422 on `create_branch` is treated as "name taken".
  - URL segments are unescaped in the GitHub service.
  - The `TODAY` constant is computed at import time in the tests (a midnight flake).
  - An orphan branch is left if main moves between create and commit.
  - A newer PR after a closed-unmerged one is not recorded.
  - Telegram failures are not retried.
  - The deny glob in the workflow is only string-tested; confirm it with a live dispatch after merge.
  - The BuildDialog Start button waits for `routineStatus` even for actions.
  - TicketsBadge does not count approved or `launch_unknown` plans.
  - The head check and the plan commit are not atomic: a push between `branch_sha` and `put_file` ends up under the approved commit. Harden by checking the new commit's parent equals `head_commit`.
  - The workflow's `commit` input takes 40 lowercase hex only, stricter than the store's pattern; it fails safe.

## Codespaces

Residuals from the Codespace node, Preview and the build route (see `docs/guide/codespaces.md`).

- **The build tool fence allows `gh pr create`**, copied from the Actions workflow, while the Routine prompt tells the agent to open the pull request with `gh api`. A Codespace build may need the prompt adjusted.
- **A Codespace's own token can push to any branch but `main`.** Previews strip it from their processes; that is not a boundary. The `main` ruleset is.
- **A missing or corrupt `codespaces.json` loads as empty**, which could make TeamAI forget live Codespaces. The 30-minute idle timeout with retention 0 still deletes them.
- **The node's same-job pre-check races** when two starts of one job run at once.
- **Shutdown does not cancel preview tasks.**
- **The in-Codespace preview start command is untested against a real Codespace.** It assumes ssh lands in the repo root and that the devcontainer's post-create step ran.
- **Every in-Codespace command assumes `gh codespace ssh` lands in the repo checkout.** Unverified; check on the first real run.
- **Kept node Codespaces (`keep: true`) are deleted by a backend restart's startup sweep.**
- **The preview login link is also in the Telegram message history** (`TelegramService.send` saves outgoing text). It only opens a throwaway TeamAI.
- **Node settings `keep`, `time_limit` and `ref` are not in `code_texts`.** The run-time approval card shows them.
- **`keep_awake` may wake a Codespace whose delete failed.** The next reap retries the delete.
- **Fine-grained token permission names and machine names are unverified.** Check GitHub's "Permissions required for fine-grained personal access tokens" page and `gh api repos/<owner>/<repo>/codespaces/machines`, then write them into the guide.

## Known gaps from the paid render build

- Storage wires of built-ins without `code_texts` are not part of the approval.
- Download ignores `StorageMount.cap_bytes`.
- Ledger and clip FIFO-swap hardening (`O_NONBLOCK` + `fstat`).
- The hash check runs after hosting publishes.
- The it2v validation tables and the provider facts (prices, limits, response shapes) were written from the plan without access to it2v's scripts. Recheck them against it2v and the providers' current docs before real use.
- `hosting.unhost` / `_NAME` accepts non-hash names.
- PhoneView has no approval surface; phone approvals go via the Telegram page.

## Packaging

- **The installer does the Operator setup.** When TeamAI gets an install package, its install step runs what `scripts/setup-operator-user.sh` does: the `harness-operator` user and its closed home, `/var/lib/harness/operator` and `/var/lib/harness/repos`, the owner's group membership, both sudo rules, and the four `HARNESS_OPERATOR_*` lines in `.env`. It asks once which user owns TeamAI (or takes the installing user). Left as first-run steps: the Operator's Claude `/login` and the owner's re-login for the group. Decide whether the package ships its own `claude` for the Operator or keeps the copy step. (The note about running the Operator as the owner as a developer-only mode is moot: that setup, 2a, is gone and every Operator runs as `harness-operator`.)

## Settings

- **An installer that creates `config/models.yaml` only when it is missing.** There is no installer yet; the Settings window writes nothing that depends on one.
- **Keep YAML comments on save.** A save from the Models tab drops comments in `config/models.yaml` and `config/local-models.yaml`. A round-trip writer (for example `ruamel.yaml`) would keep them.
- **LLM nodes hide unpriced models.** The owner wants this once a budget applies to every run, so it belongs to the piece 3 budget (one budget per workflow), not to the Models tab.

## Operator agents

- **Credential proxy for every Operator agent.** OpenCode part done (key proxy, branch `feat/opencode-key-proxy`); Claude Code's login and Codex remain open. Today an OpenCode Operator can read its own provider's API key, and the Claude Code Operator its own login. Both run as `harness-operator`, which edit-mode shell commands run as too. The fix: the backend holds each credential and runs a loopback proxy that adds it to each request, and the agent gets only the proxy's address and a dummy credential. It covers OpenCode's provider keys, Claude Code's login (for example through `ANTHROPIC_BASE_URL`), and Codex and other paid subscriptions once they have adapters. Decided 2026-11-16; see `docs/superpowers/specs/2026-11-16-operator-agents-design.md`.
- **Federated credential source.** Let the proxy take credentials from a federated source instead of `.env`. See "Federation, next" in `docs/superpowers/specs/2026-11-16-codex-operator-design.md`.
- **Count in-flight requests against the cap.** Today concurrent requests on one Start can each pass the cap check, so spend can go over the cap by the requests already running. Reserve an estimate when a request starts, and settle it from the usage when it ends.
- **Work dirs the operator user can write to.** The per-workflow work dirs end up mode 2775: the operator root is setgid and the owner's umask is 0002. The backend writes `mcp.json`, `settings-*.json` and `operator-prompt.md` there with O_TRUNC, so `harness-operator` could plant a file or link at one of those names in advance. `fs.protected_hardlinks=1` mitigates the hard-link case. Proposed fix: create the work dirs 2750, and write by unlinking first, then opening with O_EXCL|O_NOFOLLOW. This affects Claude Code too and predates the operator-agents branch. (The boot cleanup of a leftover OpenCode server reads nothing from these dirs: it uses the database.)
- **Operator status reads the owner's Claude session files.** `OperatorService._session_file` reads the owner's `~/.claude/sessions/<pid>.json` before the agent reports. In 2b that directory holds the owner's own Claude sessions, so a reused pid could put a wrong state or session id into status. Read the operator user's session file instead, or drop the lookup.
- **Show the subscription allowance.** Claude Code and Codex both run on a plan with a 5-hour and a weekly allowance. Codex reports it (`account/rateLimits/updated`: used percent and reset time for each window); show it on the Operator node, and Claude Code's too if it can be read.
- **Codex model suggestions.** The Model field has no suggestions for Codex. Its app-server lists the models the login can use (`model/list`); offer those, as OpenCode's field offers `config/models.yaml`.
- **Codex adapter loose ends** (from the Part 2 reviews): a wake's cause can label the next reply when a turn posts nothing (limit or tool-only turn), as with OpenCode; a wake that arrives between `turn/completed` and the idle status is held and retried; a `turn/start` that times out may still run late.
- **Agent copies inside the operator's home.** `setup-operator-user.sh` copies Claude Code, OpenCode and Codex under `$OP_HOME/.local`, which `harness-operator` owns. Before a re-run, the Operator could swap `.local` or `.local/lib` for a symlink and steer root's `rm -rf` / `mv` elsewhere. Codex's copy is now staged in a root temp dir and is root-owned, but its parents are not. Fix: install the copies under a root-owned path (for example `/opt/harness-operator`) and point the sudo rule there.

## Run budget and RunPod pods

Deferred from the piece 3 build (none blocks use; each was judged minor by its effect).

- Money and bills: a non-numeric `totalAmount` from RunPod would skip the 24 h bill fallback; an ignored `_charge` result can delay a settle by an hour; bill reads drift by up to one 60 s tick; the ceiling message lists no pods, and its final cost is taken before the pod bills arrive.
- Pods: changing a live provider's kind isn't refused; the pagination loop in `list_pods` has no repeat-cursor guard; `pod_id` isn't URL-quoted; an adopted pod's unparseable `createdAt` falls back to now without a warning; `_misses` entries aren't cleared when a record resolves another way; `stop_run` inside `run_finished` can delay closing a ping when RunPod is slow.
- Node channel: a non-pipe stdin-writer error leaves the child waiting until its time limit (its pods are still stopped); internal error text from a pod start reaches the child (secrets masked); the POD request queue is unbounded.
- Limits and pings: an answer landing while a ping is opening can leave an hourly page; `budget_pings.budget_usd` goes stale when the budget is lowered under an open ping; the ping text is rewritten on every cost event while a ping is open; the Operator's `list_runs` has no `before_id`.
- UI: the top-bar Runs menu lists the newest 50 runs (History has the rest); History doesn't refresh when a run starts or finishes; a pydantic 422 on the limits form shows "HTTP 422"; editing a service whose provider id is missing drops the reference on save; the limits card's "before" values are the current limits, not the ones at submit time.
- Tests and tidiness: unused `REASON_MAX`; `ceiling_problem` lives in the API layer; no test of an unfiltered multi-page `list_pods`, of a stop before the create returns, or of `ServiceDetails` saving a real provider/gpu.
- Install id: copying the data folder between checkouts makes two checkouts share an install id, and they would stop each other's pods (the RunPod guide warns about it).

## Node registry (piece 1)

Deferred from the final review of `feat/node-registry`; none blocks use.

- `use_version` reads the node type before the graph edit's own read; a concurrent retype in between is overwritten.
- `/api/nodes` re-reads `registry.json` once per library node type; read it once per export.
- `use_version` does not check that the new version's ports and config fit the old wiring (same as the canvas `Use vN`); only the issues list warns.
- One invalid entry in `registry.json` makes the whole registry read as empty (logged once); writes are refused, so nothing is lost.
- A registry proposal's "was" values are captured at submit; if the registry changes before approval, the page shows the older values (approval re-checks).
- If `registry.json` is unreadable when a node's last version is deleted, its entry stays (logged).
- `RegistryIndex` and `LibraryStore` lock per process only.
- `registry_name` is computed in three places (`api/library.py` twice, `library/node.py`).
- Index families with no library versions are left out of the registry route and `list_families`.
- Leftover `case: undefined as never` cast in `frontend/src/test/Proposals.test.tsx` (limits test).

## Node tests

- Plain-HTTP proxying: the test proxy carries HTTPS only.
- Tests for `code` proposals: only node proposals need a test.
- Hosts-only for workflow runs: the site allowlist applies to tests, not to runs.
- Sites proxy: IPv6 forms that embed IPv4 (NAT64 `64:ff9b::/96`, 6to4 `2002::/16`, `::a.b.c.d`) pass the private-address bar; LAN devices with global IPv6 on connected prefixes are reachable; `site_problem` accepts `.local`/`.lan`/`.home.arpa`/`.internal` and TLD-wide wildcards like `*.com`.
- Sites proxy edges: a connection accepted just before `close()` can escape cancellation; tabs pass the request-line control-character check; `_HOST` accepts leading or doubled dots; `MAX_NAME` is applied before stripping a trailing dot; the proxy warns once per tunnel into the run's warnings.
- The in-sandbox forwarder dies if `Thread.start()` raises at TasksMax; a raising `on_reach` in `finally` masks the run outcome; `ensure(hosts=)` drops the proxy log; the venv step starts an unused proxy.
- Test requests: `expected` and `config` are unbounded (DB bloat); a single large `expected` can push the stored checks past 256 KB; `sites` on a library-version test is ignored silently; `run_test` with neither spec nor library gives a raw 422.
- The Operator cannot withdraw a waiting test, which holds an open slot.
- If opening the escalation fails in `submit`, the record stays waiting with no page and counts toward the cap; a `recover()` failure at startup skips `prune()`.
- Prune keeps tests of pending proposals only, so a failed (re-approvable) proposal can lose its test record.
- `TEST_END` in `INFO_PORTS` reserves `test` as an Operator input name.
- Schema checks: a `$ref` string inside `const`/`enum`/`default` data trips the `$ref` walk (fails safe); a deeply nested schema raises RecursionError, not a validation error.
- UI: a sites-only failure reads "Failed: 2/2"; ports are unsorted in the panel (sorted on Telegram); MCP `run_test`/`get_test` descriptions do not mention `lan`/`host_ports` waiting (the skill does).
- Test gaps: a timeout or budget stop ending a test; a test that starts a pod; the `list_tests` happy path; a target with both spec and library over HTTP; two panel tests that click `Proposals 0` with a waiting test mocked may be order-sensitive.

## Local services

- The relay's log line names the real `host:port`, which the Operator reads in node logs.
- A setting named `__proto__` is accepted by the Settings page and the backend.
- An IPv6 zone id (`fe80::1%eth0`) is accepted as an address; relay behaviour with it is unchecked.
- A HostProxy tunnel slot can be held up to 60 s after the upstream closes first (`HALF_CLOSED_S`).
- `mask()` skips keys shorter than 4 characters (pre-existing).
- `_overlaps` scans every local service, so a long list can trip the generic "too many keys or ports" refusal.
- `tests: open` with a named but unset test key silently gives the node `key: None`.
- `DELETE /local/{id}/key` deletes a shared key name without the `_key_in_use` check (same as the provider routes).
- The shared file's header mentions local services, though they live only in the local file.
- Test gaps: PassthroughSandbox tests bind host ports 41000+ (possible flake under parallel workers); no API test for `run_problem` when a key is named but unset; the delete-with-forget and key Forget buttons; `parseSettings` drops leading zeros.

## Test storage

- An approved Storage read is not recorded in the test's `granted`.
- The approval page's overflow refusal tells the Operator to cut keys or ports, not storage reads.
- Scratch skips the 2 GB free-disk check; the worst case is 1 GB per open test across all workflows.
- Scratch cleanup's retry re-resolves full paths: safe because the node is dead by then (pid namespace, shutdown order, startup sweep); write the invariant down, or retry relative to a pinned parent fd.
- Scratch cleanup unlocks folders through `O_PATH` and `/proc/self/fd`, so it works on Linux only.
- `subprocess_runner` and `envs` still remove their own temp folders with `rmtree(ignore_errors=True)`, which leaves a folder a node locked.
- `test_storage` imports `CODE_WAITS` from the runner.
- Test gaps: a library version that names a read; the "storage is not configured" message; the card's fallback order for several unresolvable reads.

## Master nodes

Left from the master-nodes branch (2026-11-20).

- **Box card:** a write waiting inside a box has no Approve button on the box card, and its
  dialog title shows the path id instead of "Box › write". A box shows no unset-secret notice
  or inner grants in the Inspector or Library view. Its Last run and History are empty; the
  nodes inside have them.
- **Phone:** the phone has no box view, so a Display inside a box opens there only while it
  waits for a button; a Display that only shows output cannot be opened.
- **Box view:** any read error closes it, not only 404/400. Opening from the Inspector skips
  the saved outer viewport, and the saved viewport is not cleared after use. `addNode` throws
  while a box is open (other edits do nothing). The `isTap` export adds a lint warning.
- **Proposals:** the dashboard shows nothing for a draft key without a spec. An inner library
  version bump shows only a type line. Older pending rows with no base say "none" instead of
  "a new box". Approve rebuilds the page, so one that grew past the page limit is rejected
  at approve. A process killed mid-approval can leave orphan versions and a stuck proposal.
- **Engine:** tool wires touching skipped nodes are dropped without a test. A wire type
  mismatch into a box can be reported twice. `box_ports` is recomputed on every access.
  `live_using_type` misses a master nested inside a master (delete is still guarded).
- **Housekeeping:** `tester.py` and `proposals.py` are large; long duplicated schema lines in
  `mcp_server.py`; a few paths have no test (Operator 403 on another workflow's group, a
  stale group result dropped without a toast, nested code-proposal paths).

## Service nodes

- **Storage mounts for the Docker node** (2026-11-20). Part 1 has none.
- **Container outbound blocking and lan blocking** (2026-11-20). A container with ports needs
  network on in Part 1, which includes the home network; the approval page says so ("network: on.
  home network: on").
- **Real-Podman check on the owner's machine.** After `sudo scripts/setup-operator-user.sh
  --podman`, run `scripts/test.sh tests/nodes/test_docker_service.py -q -rs`. Check that the
  startup sweep's `podman rm --filter` with no match logs nothing.
- **`--rm` may lose a fast crash's logs.**
- **App and host loopback ports are reachable by any local user directly,** skipping the
  proxy's request count.
- **Part 2 will turn the proxy's per-connection callback into agent wakes.**

## Box agents (2026-11-21)

- **Workflow isolation.** Every Operator's Claude Code session loads all of
  `.claude/agents/teamai/`, so one workflow's Operator could invoke another's box agent. It stays
  bounded by that box and its approved profile, and all Operators share one OS user and the
  owner. Isolating needs a per-slug project directory.
- Importing a workflow skips the agent profile check.
- An Operator group/ungroup moving an agent box gets a misleading "propose it" 403.
- `box_agent_uses` does sync file I/O and skips broken files.
- The agent code imports `runs._manager` / `_services`; the separator walk skips `lib:` boxes' insides.
- `RERUN_SCAN=1000` is a silent cap (document it); `BoxMcp._tool_list` catches `ApiError` only, not `httpx.HTTPError`.
- `forget()` racing a threaded load can leave a stale cache for up to 10 s (a generation counter would close it); a failed summary loses its pending count.
- A `box_agent` approval holds `profiles.lock` through the sync (waits on `operator.lock`); the workflow PUT profile check is unlocked (owner against owner).
- Tests: no test of the master-proposal sync path, of the Registry line on box switch, or of a name over 24 characters; the canvas duplicate test's config assertion compares against itself.
- A restarted service's log starts empty: the agent reads the new process's tail only.

## Settings → Models: the add-model row (owner, 2026-11-23)

Redo the form for adding a model to a provider. As it is:
- the first row has four fields with no visible labels (model id and the per-token prices: input,
  cache write, cache read, output), so the owner cannot tell which is which;
- the second row has labels for per image and per input image, and a third field sits between
  "per second" and "+ resolution", with no fourth field — the per-second price and the resolution
  list read as one confusing group.
Give every field a visible label (stacked, like the destination form), say the unit of each price
(per 1M tokens, per image, per second), and make "+ resolution" clearly switch per second from one
price to one price per resolution.

## Deployer

Left from the deployer branch (2026-11-23): two Minors of the whole-branch review, then the Minors each task review deferred.

- **The packager's default webhook name is cut to 24 characters** (`default_webhook(slug)`): a slug like `owner-analysis` becomes a name that is neither the slug nor the TeamAI webhook's, and in the live check a curl to the guessed name got `no such webhook`. The package row now shows the whole URL, but the default itself should be the slug whole, or the workflow's TeamAI webhook name.
- **Health before the first heartbeat.** Live, a freshly deployed row showed `healthy` while `last heartbeat` was still `never`: the instance's state and the beat time come from different writes. Decide whether `healthy` waits for a beat.

- **Grace on a stuck failed row** (final review M9). A deployment left `failed` (a push whose restart failed, say) cannot take a settings push, so the old secret of a rotated TeamAI webhook it holds stays accepted until it is updated, removed or forgotten.
- **Transport timeout test can flake** (final review M12). `test_unreachable_and_timeout_messages` allows 2.5 s for a 0.3 s timeout that takes about 2.3 s (SIGTERM, then a 2 s grace): close under load.
- Task 1: tar member count unbounded before size check; stderr last-line from first 64 KB only; stale .v<N>.* staging dirs not pruned; .locks/<slug> left after remove; destinations values not shape-checked; current/previous written before restart; conditional-expression statement; logs skips installed(); tests: stale passthrough comment, no argv success test, no tests for 1 GB cap / missing unit template / held lock
- Task 1: TEAMAI_DEPLOY_TIMEOUT_S can lengthen too (harmless: env not settable over restricted ssh/sudo); timeout kills only the direct child
- Task 2: usermod -p '*' and shell only on a new user (existing nologin team-ai breaks forced command); failed sshd -t on a rerun deletes a working drop-in; no EXIT trap for temp drafts; local form doesn't check @includedir; AppArmor profile is unconfined+userns for all bwrap users (docs sentence) and no message when apparmor_parser missing; missing /etc/os-release raw error; tests don't cover AppArmor condition / Delegate line / daemon-reload order / python gate
- Task 3: known_hosts_path uses the loose verb regex for server names; public() bare FileNotFoundError when .pub missing; ssh-keygen inherits stdin; ensure() synchronous; "Host key verification failed" also for a missing/empty pin (UI wording); test_transport.py:327 dead `or` branch; key_in helper adds nothing
- Task 3: _stop signals only the direct child (no process group; SIGKILL not relayed by sudo); timeout test bound 2.5 s vs 2.31 s actual — flake risk under load; _stop uses private proc._transport; IPv6 scope ids accepted (harmless)
- Task 4: update methods silent on missing row (return rowcount?); DeploySecrets test only re-tests base class
- Task 4: updated_at > 5.0 check weak; WebhookSecrets._read still raises on a corrupt file (pre-existing)
- Task 5: GET /servers spawns sudo -n every call (cache if the UI polls); 500s may carry OSError paths; servers.py imports private _stop / re-implements _exec; duplicate deploy_server_locks init; GET local/setup creates an unused SSH key; tests don't exercise [host]:port known_hosts, no-token request, draft cleanup on a non-HostKeyChanged failure
- Task 5: a valid-but-unknown server name still adds one lock entry (uncapped count); import order nit in test_deployer_servers.py
- Task 6: /hooks/../ paths appended verbatim; "<server> " prefix check is a string heuristic
- Task 7: _install skips install when host current == N even on a fresh deploy (files from another install reused)
- Task 7: pre-migration failed rows have NULL healthy_version (refused, conservative); no update-side test for unused-key scrubbing
- Task 7: a push-restart-failed row (pushed settings never beat) can be started after an interrupted stop; test sets state=stopping directly
- Task 8: needs_approval's skip branch is dead and passes an unvalidated pseudo-row; guard path-only match over-blocks; destination-delete check outside the deploy lock
- Task 8: settings-changed-after-ask refusals (missing destination, address unset) reject as final instead of pending
- Task 9: no duplicate-Content-Length test; servers behind one NAT share the 4-per-IP cap
- Task 10: an extra kind's apply `result` merges into the wake value unscrubbed (no host text today); dead TransportError catch in the deploy step
- Task 11: pydantic "Value error," prefix (clean once in message(), separate change); theme.css end-of-file appends may conflict with the library session
- Task 11: failed Check-again scan leaves stale fingerprint and hides Check again; re-check 502 needs a "check the server is up" line
- Task 12: update proposal on a failed row asks for the full deploy key set (backend ignores extras)

## Test runs (2026-11-23)

- The full backend suite at `WORKERS=2` now reaches the 3 GB scope cap near the end (OOM-killed at 97%); `WORKERS=1` passes in about 12 minutes. Find what grows a worker to about 800 MB (likely a fixture or a module-level cache that is never released).
- Each full run leaves about 850 MB under `/tmp/pytest-of-<user>/`. Killed runs are never cleaned, so `/tmp` filled up and the storage tests answered 507. Clean old `pytest-*` dirs in `scripts/test.sh` before a run, or point `--basetemp` at one directory that is reused.

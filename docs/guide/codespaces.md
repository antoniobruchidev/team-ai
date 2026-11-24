# Codespaces

TeamAI is a ComfyUI-style canvas for agentic workflows. A GitHub Codespace is a cloud machine that GitHub starts from a branch of a repo. TeamAI uses Codespaces in three places: the `Codespace` node, `Preview` on a plan ticket, and the `Codespace` route of `Start build`. This page covers what each does, the setup, the push gap and what gets cleaned up.

## What it costs

- A build on the `Codespace` route runs Claude Code inside the Codespace under a token from `claude setup-token`, so it draws on your Claude subscription allowance, the same as the Actions route with the subscription switch.
- The Codespace itself is billed by GitHub. Your personal account has a free monthly quota of core hours and storage; hours beyond it are charged to you. Check the numbers on your GitHub billing page.
- TeamAI runs at most two Codespaces at once and deletes each as soon as its job is over (see Cleanup).

## The Codespace node

The node (family `code`) starts a Codespace on a ref, runs your commands there one after another, optionally starts a server, and deletes the Codespace.

Settings:

- `repo`: empty means this repo's origin; otherwise `owner/name`.
- `ref`: the branch or tag to start from (default `main`). A wired `ref` input overrides it.
- `commands`: bash commands, run in order through `gh codespace ssh`. The first one that exits non-zero stops the list and the node returns `status: failed`.
- `serve`: a command started in the background after the commands succeed (`nohup`, output in `/tmp/serve.log`).
- `port` (1024 to 65535) and `public`: with a `serve` command and a port, the node returns `https://<codespace>-<port>.app.github.dev`. That link is private (GitHub asks you to sign in) unless `public` is on; `public` makes the port visible to anyone with the link.
- `time_limit_minutes`: 1 to 360, default 60. The Codespace's deadline; the reaper deletes it after that.
- `machine`: default `basicLinux32gb`. See Setup for checking machine names.
- `keep`: keep the Codespace after the run (GitHub retention of 24 hours instead of 0) and do not delete it when the node ends.

The output `result` is JSON: `status` (`done` or `failed`), `codespace` (name), `results` (per command: `command`, `exit_code`, `output_tail`, the last 8000 characters), `url` and `kept`. A Codespace that serves, or that has `keep` on, is left running until its deadline or the 30-minute idle timeout; any other is deleted when the node ends, also on failure or when the run is stopped.

Approval: the node is a `write` node, so it waits for you like any other write step. Its commands, `serve`, repo, machine, port and visibility are code the approval covers: change one and the approval is asked again. The commands run in the Codespace with no push token (`GITHUB_TOKEN` is unset there and the git credential helper is cleared), but they run with network access and whatever the repo's devcontainer installs. Read them before you approve.

## Preview

A plan ticket whose pull request is open shows `Preview` in the Tickets window. It starts a Codespace on the pull request's branch (machine `basicLinux32gb`, 60 minutes), then:

1. reads the branch head commit;
2. runs `scripts/test.sh` and `scripts/test-web.sh` there;
3. writes a fresh random owner token into a throwaway TeamAI and starts its backend and Vite;
4. waits up to two minutes for the frontend to answer.

The ticket shows `Preview starting…` while this runs, then `Open preview`, the commit and a tests line (`backend: pass · web: fail`, for example). A failing test does not stop the preview. A failure to start shows `Preview failed:` with the reason and deletes the Codespace.

`Open preview` goes to `<preview url>/login?token=...`, which signs the browser in to the throwaway TeamAI. The preview runs with device approval off (`HARNESS_DEVICE_APPROVAL=false`): its link is a one-off token on a private GitHub-forwarded port, and nobody sits at that throwaway TeamAI to press Allow. That link is also sent to Telegram when the preview is ready. The token opens only that throwaway TeamAI, which holds none of your secrets. Before you get there, GitHub asks you to sign in to GitHub, because Codespace ports are private: **the browser on your phone must be signed in to the GitHub account that owns the Codespace**. The preview URL is not a public page.

`Stop preview` deletes the Codespace. A preview also ends when its pull request is merged or closed without merging, when its 60 minutes pass, or when the backend restarts (a preview still `starting` at startup is marked failed, `preview interrupted by a restart`, and its Codespace deleted).

## The build route

`Start build` has a choice between the automatic route (Routine, then Actions) and `Codespace`. With `Codespace` the dialog shows the fixed route line "Route: Codespace (draws on your subscription allowance and GitHub Codespaces hours)". It never falls back to another route, and an automatic launch never picks it.

The backend starts a Codespace (machine `standardLinux32gb`, 360 minutes) on the ticket's branch, refuses the build if the head is not the approved plan commit, writes the Routine prompt and the fire payload into the Codespace and starts `claude -p` there in the background, with the Claude token piped in (never on a command line). The tool fence is copied from the Actions workflow: tests, git add/commit/status/diff/log, push only to the ticket's own branch, `gh pr create`, and no edits under `.github/`. The ticket becomes `building` and its link is `https://github.com/codespaces`.

The Codespace is deleted when the ticket's pull request opens (the reaper checks every minute), when the ticket leaves `building`, or at 360 minutes. If it ends without a pull request, the ticket shows "Codespace build ended without a pull request" and `Start build` is offered again.

## Setup, once

1. **`gh` on the backend host**, installed and on the PATH of the backend process. TeamAI calls `gh codespace ssh` and `gh codespace ports`. It passes the token in `GH_TOKEN` itself, so `gh auth login` is not needed.
2. **A GitHub token that can manage Codespaces.** By default TeamAI uses the token from the `GitHub` tab of Settings. The `Codespaces` tab (Settings, in the top bar) takes an optional separate one, so you can give this route its own permissions and revoke it alone.
   - Fine-grained token: I could not verify the exact permission names from the code. Open GitHub's "Permissions required for fine-grained personal access tokens" page, find the Codespaces endpoints (create a Codespace in a repository, get, delete and list your Codespaces) and give the token exactly those permissions on this repo, then write the names here once you have them. If a fine-grained token cannot manage Codespaces on a personal repo, use the fallback below.
   - Known-good fallback: a classic personal access token with the `codespace` scope, entered in the `Codespaces` tab. A classic token is not limited to one repo, so use it only in this tab.
3. **The Claude token** for the build route: run `claude setup-token` and enter the result in the `Codespaces` tab of Settings. Make it just for this route so you can revoke it alone.
4. **Machine names.** The defaults (`basicLinux32gb` for the node and previews, `standardLinux32gb` for builds) are taken from GitHub's documentation, not verified against your repo. Check them with `gh api repos/<owner>/<repo>/codespaces/machines` (using any token that can read the repo) and change the node's `machine` setting if a name is not listed. The preview and build machines are fixed in `backend/app/codespaces/preview.py` and `backend/app/build/launch.py`.
5. **The devcontainer.** `.devcontainer/devcontainer.json` installs Python, Node and sshd, forwards ports 7440 and 7441, and runs `scripts/cloud-setup.sh --force` and installs Claude Code after create. Previews and builds rely on it.

Both tokens are stored owner-only and never shown again; `Forget` clears one.

## The push gap

A Codespace is started with its own GitHub token, and that token can push to any branch of the repo except `main`. TeamAI removes it from the processes it starts for previews and node commands (`GITHUB_TOKEN` and `GH_TOKEN` are unset and the git credential helper cleared), but that is not a boundary: code running in the Codespace can still reach the token Codespaces gives the machine. The build route and the node are not stopped from pushing a branch. What stops a bad change from reaching `main` is the `main` ruleset (a pull request with your approving review). Keep it on.

## Cleanup

TeamAI keeps a registry of the Codespaces it made (`codespaces.json` in the data directory, owner-only) and deletes only those. It never lists, touches or deletes any other Codespace of yours.

- Every Codespace TeamAI creates has an idle timeout of 30 minutes and a retention of 0 (GitHub deletes it when it stops), except a node with `keep`, which gets 24 hours.
- A failed start (create, wait for `Available` up to 10 minutes) deletes the Codespace at once.
- A sweep runs at startup and every minute. It deletes a Codespace whose deadline has passed or whose job is over: a preview whose ticket no longer has an open pull request or `Preview` on, a build whose ticket is no longer `building` on the `Codespace` route or already has its pull request, and a node job from an earlier backend process.
- Every 20 minutes it runs `true` over ssh in each live Codespace so the idle timeout does not stop it before its own deadline. With retention 0 an idle stop would delete it.
- A deletion that fails stays in the registry and is retried on the next sweep. Check github.com/codespaces now and then; two running TeamAI Codespaces block a third.

## Known gaps

- The build tool fence is copied from the Actions workflow and allows `gh pr create`, while the Routine prompt tells the agent to open the pull request with `gh api`. A Codespace build may need the prompt adjusted.
- A Codespace's own token can push to any branch but `main`. Previews strip it from their processes, but that is not a boundary. See The push gap.
- A missing or corrupt `codespaces.json` reads as empty. That could make TeamAI forget live Codespaces; the 30-minute idle timeout with retention 0 still deletes them.
- The node's check for an existing Codespace of the same job and the start are separate steps; two concurrent starts of one job can race (the limit of two Codespaces holds).
- Shutting the backend down does not cancel running preview tasks.
- Every command run inside a Codespace assumes `gh codespace ssh` lands in the repo checkout. This is unverified; check it on the first real run. The preview start command is also untested against a real Codespace.
- A node Codespace with `keep: true` is deleted by a backend restart's startup sweep.
- The preview login link is also stored in the Telegram message history (the send saves outgoing text). It only opens a throwaway TeamAI.
- The node settings `keep`, `time_limit` and `ref` are not part of the code text; the approval card at run time shows them.
- The keep-awake pass may wake a Codespace whose delete failed. The next reap retries the delete.

# One-Command Installer: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One `curl` command installs TeamAI on a clean Ubuntu or Debian computer and walks the person through the subscription, VPN, voice, terminal password and phone.

**Architecture:**
- `scripts/install.sh` is the one file the site serves. It checks the machine, installs packages, downloads the release into `/opt/teamai`, makes the Python environment, then hands over to Python.
- `backend/app/installer/` holds the walkthrough, upgrade and uninstall. Every system command goes through one `System` object, so tests replace it.
- `/usr/local/bin/teamai` runs the same package later.

**Tech Stack:** bash, Python 3.11+ (stdlib, httpx, PyYAML, and `segno` for the QR code: new, pure Python, BSD), systemd user services, pytest.

**Spec:** docs/superpowers/specs/2026-12-22-curl-installer-design.md

## Global Constraints

- Tests run **only** through `scripts/test.sh` (paths relative to `backend/`), one run at a time. No test changes the system, uses sudo or reaches the network. Never test the installer on the owner's computer.
- Work on branch `feat/curl-installer`, in a worktree. Commit after every task with its message, ending with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`. New files update `FILETREE.md` in the same commit (`/filetree:update`). The CHANGELOG lines go in with Task 13, except Task 1's fix.
- The repo is public: no real host, IP, account or token anywhere.
- Never run as root. Every sudo command is shown with its reason and needs a yes. Enter picks the safe choice.
- Nothing secret in the log, on a command line or in an error: tokens, passwords, pairing links.
- Systems: Ubuntu 24.04+, Debian 12+; x86_64 and arm64; Python 3.11+.
- Paths: program `/opt/teamai/app`; data `~/.local/share/teamai`; tokens and secrets `~/.config/harness`; tickets `~/.local/share/harness/tickets`; backups `~/.local/share/teamai-backups` (the latest two); log `~/.local/state/teamai/install.log` (600); service `~/.config/systemd/user/teamai.service`.
- **The program's path never changes between versions.** Claude Code files each conversation under the folder it ran in, and the Operator runs in the program folder. Versions swap by rename: `app.next` → `app` → `app.previous`. Never a versioned folder or symlink (`REPO` is resolved).
- Because of those renames, the Python environment holds only dependencies (never `pip install -e`), and everything runs as `backend/.venv/bin/python -m ...` with `backend/` as the working folder.
- Child commands run with `LC_ALL=C.UTF-8`, so output that is parsed is in English.
- Each step tells the person in one plain sentence what it does and why.

## Review Focus

1. **A Debian user without sudo.** Debian leaves the first user out of sudo when a root password was set. The installer must say how to fix it before changing anything. Task 4.
2. **Power lost, or terminal closed, in the middle of an upgrade.** The next run must find the half-done switch and put the old version back. Task 11.
3. **A system upgrade replaces Python**, so TeamAI's environment stops working. The same command must rebuild it, not say "already installed". Task 4.
4. **The person answers no to a sudo command.** That step ends with a clear line and the command to resume; it never continues as if the command had run. Tasks 4 and 5.
5. **The download stops half way.** Leftovers in `app.next` are thrown away on the next run, never used. Task 4.

## Files

| File | Responsibility |
|---|---|
| `scripts/install.sh` | Checks, packages, download, environment, hand-over |
| `scripts/build-release.sh` | Release files: built frontend, checksum, pinned dependencies |
| `backend/app/hostprep.py` | Sandbox permissions text shared with the deployer |
| `backend/app/installer/system.py` | `System`: running commands, sudo consent, questions, log |
| `backend/app/installer/state.py` | `Paths`, the installer's record, `.env` editing |
| `backend/app/installer/service.py` | systemd unit, start, stop, health |
| `backend/app/installer/subscription.py` | Claude and Codex for the Operator |
| `backend/app/installer/vpn.py`, `voice.py`, `phone.py` | Tailscale; transcribe; password, pairing |
| `backend/app/installer/merge.py`, `upgrade.py`, `uninstall.py` | Settings merge; switch and rollback; removal and restore |
| `backend/app/installer/cli.py`, `__main__.py` | Commands and the order of steps |
| `backend/tests/installer/` | Tests, with `fakes.py` |

---

### Task 1: Sandbox permissions, shared and corrected

**Files:** Create `backend/app/hostprep.py`. Modify `backend/app/deployer/setup.py:75-117`, `CHANGELOG.md`. Test: `backend/tests/deployer/test_setup.py`.

**Interfaces — Produces:** `DELEGATE_BLOCK: str` and `APPARMOR_BLOCK: str`, bash text run as root. Both need `ID` and `VERSION_ID` set by the caller.

- [ ] **Step 1: Write the failing test**

```python
def test_a_bwrap_profile_of_the_distro_is_left_alone(tmp_path):
    (tmp_path / "bwrap-userns-restrict").write_text("profile bwrap /usr/bin/bwrap flags=(attach_disconnected) {\n}\n")
    proc = _run_apparmor_block(tmp_path, _apparmor_block(_remote()))
    assert proc.returncode == 0, proc.stderr
    assert not (tmp_path / "teamai-bwrap").exists()
    assert (tmp_path / "teamai-pasta").exists()
```

Also `test_our_bwrap_profile_is_removed_when_the_distro_has_one`: with both files present, `teamai-bwrap` is gone afterwards and `apparmor_parser -R` was called for it (extend `_run_apparmor_block` to echo `-R` too).

- [ ] **Step 2:** Run `scripts/test.sh tests/deployer/test_setup.py`. Expected: the two new tests FAIL.
- [ ] **Step 3:** Move both blocks to `hostprep.py`; use them in `setup.py`. The bwrap part looks for another profile exactly as the pasta part does. Match `/usr/bin/bwrap` followed by a space, `{` or end of line, in files other than ours.
- [ ] **Step 4:** Run again. Expected: PASS.
- [ ] **Step 5:** CHANGELOG, Fixed: "Preparing a deploy server on Ubuntu 26.04 no longer adds a second sandbox rule beside the one Ubuntu ships." Commit: `fix: leave the distro's own bwrap profile alone`

### Task 2: The Operator's user without Claude Code

**Files:** Modify `scripts/setup-operator-user.sh`. Test: `backend/tests/operator/test_setup_script.py`.

**Interfaces — Produces:** `setup-operator-user.sh --codex PATH` works with no Claude Code; new flag `--no-claude` skips the Claude copy even when the owner has it. The sudo rule lists `claude` only when it was copied now or earlier.

- [ ] **Step 1: Write the failing tests**

```python
def test_codex_only_rule_has_no_claude(tmp_path):
    out = print_sudoers("--no-claude", "--codex", str(fake_codex_npm(tmp_path)), root=tmp_path / "root")
    first = out.splitlines()[0]
    assert ".local/bin/claude" not in first
    assert first.endswith("NOPASSWD: /usr/bin/kill, /var/lib/harness-operator/.local/bin/codex")

def test_no_claude_and_no_codex_is_refused(tmp_path):
    r = subprocess.run(["bash", str(SCRIPT), "--print-sudoers", "--no-claude"], capture_output=True, text=True,
                       timeout=30, env={"PATH": "/usr/bin:/bin", "SETUP_OPERATOR_TEST_ROOT": str(tmp_path)})
    assert r.returncode == 2 and "--codex" in r.stderr
```

Also:
- `test_no_claude_keeps_the_rule_of_an_earlier_copy`: with `claude` under the test root, the rule still lists it.
- `test_codex_login_stays_closed_when_the_home_is_open`: the `--owner-reads-home` part closes `.codex/auth.json` as it closes `.claude/.credentials.json`, both also checked by reading them as the owner in step 8 of the script (assert on the script's text, as the neighbouring tests do).

- [ ] **Step 2:** Run `scripts/test.sh tests/operator/test_setup_script.py`. Expected: the new tests FAIL, the rest pass.
- [ ] **Step 3:** Implement. Without `--no-claude`, behaviour and output stay exactly as today. The closing text prints only the sign-in lines for what was installed.
- [ ] **Step 4:** Run again. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: set up the Operator's user for Codex alone`

### Task 3: Which agent a new workflow's Operator uses

**Files:** Modify `backend/app/config.py`, `backend/app/store/runs.py:419-530`, `backend/app/main.py` (where `RunStore` is made), `.env.example`, `docs/guide/operator.md`. Test: `backend/tests/store/` beside the existing workflow settings tests.

**Interfaces — Produces:** `Settings.default_operator_agent: Literal["claude_code", "opencode", "codex"] = "claude_code"` (`HARNESS_DEFAULT_OPERATOR_AGENT`); `RunStore(..., default_agent: str = "claude_code")`.

- [ ] **Step 1: Write the failing tests:** with `default_agent="codex"`:
  - `get_workflow_settings("new")["operator_agent"] == "codex"`;
  - still `"codex"` after `set_notify_phone("new", True, "owner")`, after the budget setter and after the mode setter (each inserts a row, and the column's own default is `claude_code`);
  - a workflow whose agent was set to `claude_code` keeps it.
- [ ] **Step 2:** Run them. Expected: FAIL on the unknown argument.
- [ ] **Step 3:** Implement: the three inserts that omit `operator_agent` (lines 439, 491, 519) write the default explicitly; `ON CONFLICT` never touches it.
- [ ] **Step 4:** Run `scripts/test.sh tests/store tests/operator`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: choose the agent new workflows' Operators use`

### Task 4: `scripts/install.sh`

**Files:** Create `scripts/install.sh`, `backend/tests/installer/__init__.py`, `backend/tests/installer/test_install_sh.py`.

**Interfaces — Produces:**
- `VERSION="X.Y.Z"` on its own line, which `build-release.sh` checks.
- Test-only variables: `TEAMAI_TEST_ROOT` (prefix for `/opt`, `/etc/os-release`, `/etc/passwd` lookups) and `TEAMAI_TEST_TTY` (a file in place of `/dev/tty`).
- Hand-over: `exec /opt/teamai/<dir>/backend/.venv/bin/python -m app.installer install`, from `<dir>/backend`, with `/dev/tty` as input. `<dir>` is `app` on a fresh install or resume, `app.next` for an upgrade.

Order, all inside `main`, called on the last line:
1. Not root; a terminal exists; Linux with a working `systemctl --user`; x86_64 or aarch64; Python 3.11+ (or none yet, on a supported system).
2. Foreign TeamAI: port 7440 in use, user `harness-operator` exists, or `~/.config/harness` exists, each only when `~/.config/harness/.teamai-installer.json` is absent.
3. An unfinished switch (`/opt/teamai/upgrade.json`): run `python -m app.installer recover` (Task 11) before anything else, from the first of `app`, `app.previous`, `app.next` whose Python works, then go on.
4. Version against the installed one (`sort -V`): older refuses; newer asks; same with a working environment hands over directly.
5. `sudo` exists and `sudo -v` works.
6. Packages: `git curl ca-certificates python3 python3-venv bubblewrap passt nftables iproute2`. Only missing ones, in one `apt-get install`. On other systems: list them, wait, check again.
7. `sudo install -d -o "$USER" -m 755 /opt/teamai`; remove any `app.next`; `umask 022`; `git clone --depth 1 --branch "v$VERSION"` into `app.next`.
8. Frontend: `teamai-frontend-$VERSION.tar.gz` and `.sha256` from `https://github.com/antoniobruchidev/team-ai/releases/download/v$VERSION/`; `sha256sum -c`; unpack to `app.next/frontend/dist`.
9. `python3 -m venv`; `pip install --require-hashes -r backend/requirements.lock`; check with `python -c 'import app.main'`.
10. Fresh install: rename `app.next` to `app`.

- [ ] **Step 1: Write the failing tests.** Helper `run_installer(tmp_path, *, stubs: dict[str, str], answers: str = "", os_release: str = UBUNTU_2404) -> Result` puts stub commands first on `PATH`, each logging its arguments to `calls.log`. Tests and assertions:

| Test | Asserts |
|---|---|
| `test_cut_short_does_nothing` | every prefix of the script that ends at a line boundary before the last line exits with no call logged |
| `test_root_is_refused` | `id -u` 0: exit 1, "your normal user", no sudo call |
| `test_no_terminal_is_refused` | exit 1, no sudo call |
| `test_mac_is_refused` | `uname -s` Darwin: "not supported yet" |
| `test_old_python_is_refused` | 3.10: names 3.11, no sudo call |
| `test_manual_clone_is_left_alone` | `~/.config/harness` without the marker: exit 1, no sudo call, folder unchanged |
| `test_kept_data_is_accepted` | the same folder with the marker continues |
| `test_port_in_use_is_refused` | no sudo call |
| `test_user_without_sudo_gets_the_fix` | `sudo -v` fails: output holds `usermod -aG sudo`, nothing under `/opt` |
| `test_only_missing_packages_are_installed` | `apt-get install` lists exactly the missing ones |
| `test_no_to_packages_stops` | answer `n`: no `apt-get` call, exit 1, prints how to resume |
| `test_other_linux_waits_for_packages` | Fedora: no `apt-get`; continues once stubs report them present |
| `test_bad_checksum_stops` | exit 1, no `app` folder |
| `test_leftover_download_is_discarded` | a file planted in `app.next` is gone after the run |
| `test_broken_environment_is_rebuilt` | same version, `import app.main` fails: a new venv is made, hand-over happens |
| `test_older_version_is_refused` | nothing downloaded |
| `test_fresh_install_hands_over_from_app` / `test_upgrade_hands_over_from_app_next` | the exact last command |

- [ ] **Step 2:** Run `scripts/test.sh tests/installer`. Expected: FAIL, no script.
- [ ] **Step 3:** Write the script. Questions go to and come from the terminal, never standard input.
- [ ] **Step 4:** Run again, and `bash -n scripts/install.sh`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: the installer's first stage`

### Task 5: Running commands, asking, remembering

**Files:** Create `backend/app/installer/__init__.py`, `system.py`, `state.py`; `backend/tests/installer/fakes.py`, `test_system.py`, `test_state.py`.

**Interfaces — Produces:**

```python
class Declined(Exception): ...          # the person said no to a sudo command
class StepFailed(Exception): ...        # str() is the sentence shown to the person

@dataclass(frozen=True)
class Result: code: int; out: str; err: str

class System:
    def run(self, argv: list[str], *, input: str | None = None, timeout: float = 60, env: dict[str, str] | None = None) -> Result: ...
    def attach(self, argv: list[str]) -> int: ...      # the child gets the terminal
    def sudo(self, why: str, argv: list[str], *, attach: bool = False, input: str | None = None) -> Result: ...
    def say(self, text: str) -> None: ...
    def yes(self, question: str, default: bool = True) -> bool: ...
    def choose(self, question: str, options: list[tuple[str, str]], default: str) -> str: ...
    def ask(self, question: str, *, secret: bool = False) -> str: ...
    def hide(self, value: str) -> None: ...            # masked as *** in the log from now on

@dataclass(frozen=True)
class Paths:                                           # Paths.default() for real use; tests pass tmp paths
    root: Path; app: Path; next: Path; previous: Path; data: Path; config: Path
    tickets: Path; backups: Path; log: Path; unit: Path; command: Path; operator_files: Path; journal: Path

class State:      # config/.teamai-installer.json, mode 600, written atomically
    @classmethod
    def load(cls, paths: Paths) -> "State": ...
    def save(self) -> None: ...
    version: str; agents: list[str]; owner_reads_home: bool; serve_port: int | None
    voice: Literal["", "local", "remote"]; skipped: list[str]; added_profiles: list[str]

def env_get(path: Path, key: str) -> str | None: ...
def env_set(path: Path, values: dict[str, str | None]) -> None: ...   # None removes the line
```

`system.py` and `state.py` import only the standard library (Task 11 relies on it). `fakes.py` gives `FakeSystem(answers: list[str], results: dict[str, Result])`: `results` is keyed by a prefix of the joined command, `calls` records every command, and an unlisted command succeeds with empty output.

- [ ] **Step 1: Write the failing tests:**
  - `sudo` prints the reason and the whole command before asking; a `n` raises `Declined` and runs nothing.
  - Enter returns the default in `yes` and `choose`; a wrong answer asks again.
  - A hidden value never reaches the log, from output, errors or `say`; the log file is mode 600.
  - A command's environment has `LC_ALL=C.UTF-8`.
  - `env_set` keeps comments, order and unrelated lines; replaces an existing or commented-out key once; removes on `None`; leaves mode 600; round-trips values with spaces, `#`, `=` and quotes through `dotenv_values`.
  - `State.load` with no file gives defaults; an unreadable file raises `StepFailed` naming it.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: the installer's prompts, log and record`

### Task 6: The service, the sandbox and the `teamai` command

**Files:** Create `backend/app/installer/service.py`, `cli.py`, `__main__.py`, `test_service.py`, `test_cli.py`.

**Interfaces**
- Consumes: Task 1's blocks; Task 5's types.
- Produces: `unit_text(paths) -> str`; `prepare_host(sys, paths, state) -> None`; `start(sys, paths) -> None`; `stop(sys, paths) -> None`; `wait_healthy(timeout_s: float = 90) -> bool`; `owner_api(paths, method: str, path: str, body: dict | None = None) -> Any` (urllib, loopback, no proxy, raises `StepFailed`). `service.py` is standard library only, plus `app.hostprep`.
- Produces: `cli.main(argv: list[str], sys: System | None = None, paths: Paths | None = None) -> int` with `install`, `setup`, `open`, `status`, `uninstall`; `STEPS: list[Step]`, where `Step(name: str, done: Callable[[Ctx], bool], run: Callable[[Ctx], None], needs_phone: bool = False)` and `Ctx(sys, paths, state)`.

The unit:

```ini
[Unit]
Description=TeamAI
After=network-online.target

[Service]
WorkingDirectory=/opt/teamai/app/backend
Environment=HARNESS_DATA_DIR=%h/.local/share/teamai
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/opt/teamai/app/backend/.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 7440
Restart=on-failure
TimeoutStopSec=20

[Install]
WantedBy=default.target
```

- [ ] **Step 1: Write the failing tests:**
  - The installer's record is saved before TeamAI first starts, so an install stopped half way is recognised as ours and resumed, not refused as a manual clone.
  - `unit_text` equals the text above for the default paths.
  - `prepare_host` uses one sudo call for the shared blocks and one for `loginctl enable-linger`; on Debian it adds no AppArmor profile; profiles it added land in `state.added_profiles`.
  - Data folder is made with mode 700; `.env` comes from `.env.example` with mode 600 and an existing one is kept; `workflows/` loses access for others.
  - `start` succeeds only after `/healthz` and `/api/sandbox` answer. With `available` false it shows `reason`, asks to continue, and records `sandbox` in `state.skipped`.
  - Not healthy in time: `StepFailed` with the last 20 lines of `journalctl --user -u teamai`, with tokens masked.
  - `install` runs steps in order, skips those whose `done` is true, and on `Declined` or `StepFailed` exits 1 and says to run the same command again.
  - `setup` offers subscription, phone, voice and password by name. `status` prints version, running, sandbox and phone address and no token.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. `/usr/local/bin/teamai` is a root-owned four-line script: `cd /opt/teamai/app/backend`, then `exec .venv/bin/python -m app.installer "$@"`; if that Python doesn't work, it prints the curl command as the repair.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: run TeamAI as a service, and the teamai command`

### Task 7: The subscription

**Files:** Create `backend/app/installer/subscription.py`, `test_subscription.py`.

**Interfaces — Produces:** `CODEX: dict[str, tuple[str, str]]` (architecture → address, integrity); `fetch_codex(sys, dest: Path, arch: str) -> Path` (the native binary); `operator_setup(sys, paths, state) -> None` (runs Task 2's script with the remembered flags; Task 11 calls it too); `signed_in(sys, agent: str) -> bool`; `run(ctx: Ctx) -> None`.

Fixed values, from the npm registry on 2026-12-22:

| Architecture | Address | Integrity |
|---|---|---|
| x86_64 | `https://registry.npmjs.org/@openai/codex/-/codex-0.169.1-linux-x64.tgz` | `sha512-KmlHQ/lB9jcn8Yy5z/tWCpSPsqBvI3pU+0PUPccr+pKiiU2NJSCvZcAD7s3dmIFq5ZvGYtGcSn2KdFFdaPQICg==` |
| aarch64 | `https://registry.npmjs.org/@openai/codex/-/codex-0.169.1-linux-arm64.tgz` | `sha512-6vRE7ZxkngT6L5JQ9WUQ2UnztS6hqyfcQiFqvk0yhcvWsrZLJNiiDZcKzGbLfJK2sDy7tSt9uWdP1cIgMHIkaw==` |

About 420 MB unpacked: say so before downloading, and delete the download once copied.

- [ ] **Step 1: Write the failing tests:**
  - `supported()` from `codex_config` accepts the version in both addresses, so a later bump of one without the other fails.
  - A wrong integrity raises `StepFailed` and leaves no file. Unpacking uses `filter="data"`; an archive with `../x` is refused.
  - "codex": the script gets `--no-claude --codex <binary>`; `.env` gets the four `HARNESS_OPERATOR_*` values and `HARNESS_DEFAULT_OPERATOR_AGENT=codex`; the reading question is not asked; the person is told the super-operator needs Claude Code.
  - "claude" with no `claude`: names `https://claude.ai/install.sh`, asks, runs it, and continues only when `~/.local/bin/claude` exists.
  - "claude": asks "May the super-operator read the Operators' conversations, so it can supervise them?"; Enter passes `--owner-reads-home`; `n` does not; both are remembered.
  - Signing in runs `claude auth login` or `codex login --device-auth` as `harness-operator` in the terminal. `signed_in` reads `loggedIn` from `claude auth status`, and the exit code of `codex login status`; the account in their output never reaches the log.
  - Not signed in afterwards: offers again; "continue" records `subscription` in `skipped`.
  - Codex's sandbox test fails: the person is told, `codex-sandbox` is recorded, and `HARNESS_CODEX_SANDBOX_OK` is never written.
  - "later" changes nothing but `skipped`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. Before writing the sandbox test, confirm its command with `codex sandbox --help` on 0.169.1 in a virtual machine; it should run `/usr/bin/true` in the read-only sandbox as the Operator's user.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: connect Claude or Codex from the installer`

### Task 8: The VPN

**Files:** Create `backend/app/installer/vpn.py`, `test_vpn.py`.

**Interfaces — Produces:** `serve_port(config: dict, dns_name: str) -> tuple[int, bool] | None` (port, already ours); `run(ctx) -> None`, which sets `HARNESS_PUBLIC_URL` and `state.serve_port`.

- [ ] **Step 1: Write the failing tests:**
  - `serve_port`: empty config gives `(443, False)`; 443 used by another service gives `(7443, False)`; a 443 or 7443 entry whose root proxy is `http://127.0.0.1:7440` gives that port and `True`; both taken by others gives `None`.
  - Missing Tailscale: names `https://tailscale.com/install.sh` and asks.
  - `BackendState` other than `Running`: runs `sudo tailscale up` in the terminal, then checks again.
  - Serves with `sudo tailscale serve --bg --https=<port> http://127.0.0.1:7440`, in the terminal so that Tailscale's own link to turn on HTTPS is visible. No call ever contains `funnel` or `reset`.
  - The address is `https://<DNSName without the last dot>`, with `:7443` when needed. It is written only after `/healthz` answers there, tried for 60 s (a first certificate takes a while).
  - `None` from `serve_port`: explains and records `phone` as skipped.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement, reading `tailscale status --json` and `tailscale serve status --json`.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: set up phone access over Tailscale from the installer`

### Task 9: transcribe on a computer without a graphics card

**Repo: `/media/dev/transcribe`**, on its own branch and pull request, following its `CLAUDE.md` and test command. Can run beside Tasks 1 to 8.

**Files:** Modify `src/transcribe/config.py`, `setup_cmd.py`, `app.py:28,237`, `cli.py`, `README.md`, `CHANGELOG.md`. Test: `tests/test_setup.py`, `tests/test_config.py`, `tests/test_app_clips.py`.

**Interfaces — Produces:** `Settings.clip_timeout_s: float = 120`; `transcribe setup --service` (writes and enables the unit without asking); tag `v0.1.0`.

- [ ] **Step 1: Write the failing tests:**
  - On `cpu` the suggested model is `Systran/faster-whisper-small` and the saved `clip_timeout_s` is 240; on a GPU they are large-v3 and 120.
  - A model the person chose earlier stays the suggestion on a second run.
  - The clip route gives up after `settings.clip_timeout_s`.
  - `--service` writes the unit, runs `systemctl --user enable --now transcribe`, and asks no question about it.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5: Measure.** On CPU only, limited to 4 threads, time `small` with `int8` on a 5-minute speech recording, three times. Expected: 120 s or less, so 240 leaves double. The phone app gives up at 270 s (`TRANSCRIBE_TIMEOUT_MS`), so the limits can't simply grow: if it takes longer, stop and bring the numbers to the owner.
- [ ] **Step 6:** Commit: `feat: a lighter default model on CPU, and setup --service`. The owner merges and approves the tag.

### Task 10: Voice, password, pairing, finish

**Files:** Create `backend/app/installer/voice.py`, `phone.py`, `assets/voice-test.ogg`, `test_voice.py`, `test_phone.py`. Modify `backend/pyproject.toml` (add `segno`).

**Interfaces**
- Consumes: Task 9's tag and `--service`; `scripts/shell-password.sh`; `POST /api/devices/pair-code`, `GET /api/devices`, `POST /api/devices/{id}/rename`.
- Produces: `voice.run(ctx)`, `phone.password(ctx)`, `phone.pair(ctx)`, `phone.finish(ctx)`.

The test clip is about 60 seconds of made-up English text spoken by espeak-ng, Opus, under 500 KB. No real person's voice.

- [ ] **Step 1: Write the failing voice tests:**
  - A service answering `/healthz` on 7390 is offered first. Another computer's address and token can be typed; the token is hidden.
  - Installing says the size first, installs `uv` from `https://astral.sh/uv/install.sh` when missing, then runs `uv tool install git+https://github.com/antoniobruchidev/transcribe@v0.1.0` and `transcribe setup --service` in the terminal.
  - An AMD card (`/dev/kfd`) prints the extra step and suggests typing `cpu`.
  - An existing token named `teamai` is revoked before a new one is made. `.env` gets the address and token; the log has no token.
  - On CPU, `HARNESS_VOICE_TIMEOUT_S=250` is written; on a graphics card it is not.
  - The clip goes through the service. Empty text is a failure. On CPU, when five times the time taken is over 240 s, the person is warned that long recordings may fail.
  - Any failure records `voice` in `skipped` and the install goes on. Declining prints the "On this phone" explanation from the spec.
- [ ] **Step 2: Write the failing phone tests:**
  - A refused password (exit 1) asks again; `HARNESS_SHELL_HANDOFF=1` is written only after exit 0; skipping leaves it out.
  - TeamAI restarts once, after the password step and before pairing.
  - Pairing sends `{"base": <public address>, "typed": true}`, shows a QR code and the link on the terminal only, waits for a device id that was not there before with status `allowed`, then renames it. After 10 minutes it offers a new code. Skipping works.
  - The app text names `https://antoniobruchi.dev` for Android and "contact Antonio" for iPhone.
  - `finish` runs `xdg-open` only with `DISPLAY` or `WAYLAND_DISPLAY` set, otherwise prints the link. The summary lists each skipped item with `teamai setup`, the data folder, upgrade, uninstall and the restart.
- [ ] **Step 3:** Run. Expected: FAIL.
- [ ] **Step 4:** Implement. The sign-in link goes to `xdg-open` through a private temporary HTML file (mode 600, deleted after opening), so the token is not on a command line other users can read.
- [ ] **Step 5:** Run `scripts/test.sh tests/installer`. Expected: PASS.
- [ ] **Step 6:** Commit: `feat: voice, terminal password and phone pairing in the installer`

### Task 11: Upgrade and rollback

**Files:** Create `backend/app/installer/merge.py`, `upgrade.py`, `test_merge.py`, `test_upgrade.py`. Modify `cli.py`: `install` run from `app.next` upgrades, and `recover` is a new command.

**Interfaces**
- Consumes: Tasks 5 to 7.
- Produces: `merge_entries(base: dict, mine: dict, new: dict) -> dict`; `merge_settings(sys, paths) -> None`; `upgrade(ctx, to: str) -> None`; `recover(ctx) -> None`.

`merge_entries` works per entry (a provider or service by name, a model by `id`): an entry changed or removed by the person against `base` keeps their version; everything else comes from `new`. `base` is the file at the installed tag (`git show HEAD:config/...` in `app`). `.env`, `config/local-*.yaml` and `.claude/agents/teamai/` are copied as they are.

Order of an upgrade:
1. Live runs or Operators (`GET /api/workflows`): name them and ask. Check free space for the backup.
2. `merge_settings` into `app.next`.
3. Write the journal `{from, to, backup, phase}`; stop TeamAI; back up with `cp -a --reflink=auto`: data, `~/.config/harness`, tickets, `/var/lib/harness/operator`.
4. Rename `app` → `app.previous`, `app.next` → `app`; start; `wait_healthy`.
5. Healthy: `os.execv` the new `app`'s Python, which re-runs `operator_setup` when needed, saves the version, removes the journal and trims backups to two.
6. Not healthy: stop, rename back, restore the backup, start, and say what failed.

After step 4's rename, the running Python's own files have moved. So `upgrade.py` imports only the standard library and Task 5 and 6's modules, all at the top; `merge.py` (PyYAML) is imported and finished before the rename.

- [ ] **Step 1: Write the failing merge tests:** the person's price change survives while a new shipped model arrives; the person wins where both changed; an entry they removed stays removed; an untouched entry gets the shipped change; a file they never touched equals the shipped one.
- [ ] **Step 2: Write the failing upgrade tests**, with real folders under `tmp_path` and `FakeSystem`:
  - Success: the new version is in `app`, the journal is gone, and a third backup removes the oldest.
  - Not healthy: `app` holds the old version, and data the new version changed is back as it was.
  - `test_recover_from_every_phase`: stop after each numbered step in turn, call `recover`, and find the old version in `app`, its data intact and no journal.
  - Too little space: refuses before stopping TeamAI.
  - `operator_setup` fails: the new version stays, `subscription` is in `skipped`.
  - `test_upgrade_imports_nothing_late`: in a fresh interpreter, importing `app.installer.upgrade` loads no `yaml` or `httpx`.
  - `test_the_program_path_does_not_change`: the unit and the `teamai` command are identical before and after.
- [ ] **Step 3:** Run. Expected: FAIL.
- [ ] **Step 4:** Implement. Restore moves the current data aside and deletes it only once the old version is healthy.
- [ ] **Step 5:** Run. Expected: PASS.
- [ ] **Step 6:** Commit: `feat: upgrade TeamAI, and go back when it fails`

### Task 12: Uninstall, and coming back

**Files:** Create `backend/app/installer/uninstall.py`, `test_uninstall.py`. Modify `subscription.py` (call the restore) and `cli.py`.

**Interfaces — Produces:** `uninstall(ctx) -> None`; `restore_operator(ctx) -> None`, which this task makes `operator_setup` call when `data/operator-archive/` exists.

- [ ] **Step 1: Write the failing tests:**
  - The list of what goes and stays is shown first; `n` changes nothing.
  - Order: stop and disable the service; archive; remove the rest. A failed archive stops before anything of the Operator's is removed.
  - The archive holds repos, files, `.claude/projects` and `.codex/sessions`, owned by the person, mode 700. It never holds `.credentials.json` or `auth.json`.
  - Removes: unit, `/opt/teamai`, the command, user `harness-operator` with its home, `/var/lib/harness`, `/etc/sudoers.d/harness-operator`, exactly the profiles in `state.added_profiles`, the delegation file if the installer added it, and the serve entry with `tailscale serve --https=<port> off`. No `tailscale serve reset`.
  - `.env` and `config/local-*.yaml`, plus the edited shared settings, are saved to `data/settings-archive/`, and the next install puts them back.
  - Keeps data, `~/.config/harness` with its marker, tickets, backups. Deletes them only after `delete` is typed exactly; `yes` keeps them.
  - `restore_operator` gives everything back to the new Operator user and asks for a new sign-in.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `scripts/test.sh tests/installer`. Expected: PASS.
- [ ] **Step 5:** Commit: `feat: uninstall TeamAI, keeping the data`

### Task 13: Release files and documents

**Files:** Create `scripts/build-release.sh`, `backend/requirements.lock`, `docs/guide/install.md`, `backend/tests/installer/test_release.py`. Modify `README.md`, `docs/guide/setup-and-run.md`, `docs/guide/operator.md`, `docs/guide/phone-voice.md`, `CHANGELOG.md`, `FILETREE.md`.

**Interfaces — Produces:** `scripts/build-release.sh X.Y.Z` → `teamai-frontend-X.Y.Z.tar.gz` and `.sha256` in `dist-release/` (gitignored). It uploads nothing.

- [ ] **Step 1: Write the failing tests:**
  - The script refuses when `X.Y.Z` differs from `VERSION` in `install.sh`, `backend/pyproject.toml` or `frontend/package.json`, or when the checkout has changes.
  - `requirements.lock` names every dependency in `pyproject.toml`, each pinned with `==` and hashes.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. Make the lock with `uv pip compile --universal --generate-hashes --python-version 3.11`. The archive holds `frontend/dist` with the hand-gesture model.
- [ ] **Step 4:** Documents: README's Install leads with the command and keeps the manual steps; `install.md` covers each step, upgrade, uninstall and the supported systems. Changelog, Added: "Install TeamAI with one command, which also connects Claude or Codex, phone access, voice and the terminal password. `teamai setup`, `teamai status` and `teamai uninstall` manage it afterwards." and "The Operator can be set up with Codex alone, without Claude Code."
- [ ] **Step 5:** Run the backend suite, `scripts/test.sh`. Expected: PASS.
- [ ] **Step 6:** Commit: `feat: release files and guide for the installer`. Open the pull request; the owner merges.

### Task 14: Clean machines, then the handover

**Files:** Create `scripts/vm-test.sh`, `docs/superpowers/plans/2026-12-22-curl-installer-vm-results.md`.

**Interfaces — Produces:** `scripts/vm-test.sh <image> <scenario>`: a throwaway machine under `/media/storage`, 4 GB of memory, one or two at a time, from official cloud images checked against their published checksums.

Owner, once: install the virtual machine tools (`qemu-system-x86`, `qemu-utils`, `cloud-image-utils`).

- [ ] **Step 1:** Publish a pre-release tag and its files, after the owner says yes. Point the script at it with `VERSION` only.
- [ ] **Step 2:** On Ubuntu 24.04, Ubuntu 26.04, Debian 12 and Debian 13, run and record: install without subscription or phone; `available` and `network` both true; reboot, and `/healthz` answers with nobody signed in; stop during the download, then resume; upgrade; an upgrade made to fail; uninstall; reinstall over kept data.
- [ ] **Step 3:** On Ubuntu 26.04, confirm Task 1: only one bwrap profile, and the sandbox works.
- [ ] **Step 4:** On one Debian machine, a user without sudo sees the fix. On one Ubuntu machine, voice on CPU works from install to transcribed clip.
- [ ] **Step 5:** arm64: no such machine is available here, so the summary for the site says "arm64: not tested yet" unless the owner provides one.
- [ ] **Step 6:** Owner, in one virtual machine: Claude sign-in, Codex sign-in, start both Operators, pair a real phone, send one voice message, upgrade, and see that the Operator still remembers the conversation.
- [ ] **Step 7:** Owner approves the release: version bump, tag, GitHub release with both files. Build the Android preview APK from that tag and check its signature with `apksigner verify --print-certs`.
- [ ] **Step 8:** Commit the results: `test: installer results on clean machines`. Then send the site session the script's path, tag, exact command, supported systems and APK.

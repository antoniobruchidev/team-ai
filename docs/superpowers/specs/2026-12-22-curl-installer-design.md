# Install TeamAI with one command: design

Date: 2026-12-22. Status: for the owner's approval.

## Why

Installing TeamAI today means following the README across several sections: system packages, a clone, a Python environment, the frontend, `.env`, a sudo script for the Operator's user, a sign-in, Tailscale, a password, a phone link. The owner wants a person to paste one command from antoniobruchi.dev and be walked through all of it.

The first users are unknown. This design assumes a stranger who can paste a command into a terminal but is not a developer, on an ordinary Ubuntu or Debian computer without a special graphics card.

## What the owner decided

- One `curl` command from antoniobruchi.dev runs an installer.
- The installer runs the sudo commands for the Claude or Codex subscription setup.
- It shows the steps to configure the VPN when one is needed, then goes on to device pairing and the terminal password.
- When the person wants to pair a phone, it asks whether a speech-to-text service is present and offers to install it, for voice commands.
- On a computer without a graphics card, voice defaults to Whisper's `small` model, is tested with a longer clip, and gets more time to answer.
- The installer asks whether the super-operator may read the Operators' conversations, with yes as the default.

Everything else below was proposed to the owner in conversation or is marked **(my call)**. The owner approves it by approving this document.

## Goals

1. On a clean supported computer, one command leads to TeamAI open in the browser, signed in, on `example-loop`.
2. The Operator starts with the subscription the person chose: Claude, Codex or both.
3. A person who wants the phone ends with it paired, the terminal password set and, if they want it, voice working.
4. TeamAI runs in the background and comes back after a reboot, before anyone logs in.
5. Running the same command again resumes an unfinished install, or upgrades a finished one, without losing data.

## Non-goals

- macOS and Windows.
- Automatic package installation outside Ubuntu and Debian.
- Installing from an unreleased branch, or a developer setup. The README keeps the clone steps for that.
- Telegram, GitHub, provider keys, Podman, OpenCode, Codespaces, gestures. Settings and the guides cover them.
- Unattended installs. The installer needs a person at a terminal.
- Automatic updates.

## Anti-goals (a failure even if it works)

- Running the whole installer as root, or running a sudo command the person has not been shown.
- A half-finished install that can only be fixed by hand.
- An upgrade that loses workflows, settings, keys or sign-ins.
- A token, password or pairing link in a log file.
- Touching a TeamAI the installer did not install, such as a developer's clone.
- Claiming success without checking that TeamAI answers.

## The command

`curl -fsSL https://antoniobruchi.dev/install/teamai.sh | bash`

- The script lives in this repo at `scripts/install.sh` **(my call)**. The site serves an unchanged copy taken from a release tag.
- The script carries the version it installs. A new TeamAI release therefore reaches people when the site takes the new copy.
- All work happens in a function called on the last line, so a download cut short runs nothing.
- Its input comes from the terminal (`/dev/tty`), because the pipe occupies standard input. With no terminal, it explains itself and exits before changing anything.
- It refuses to run as root and says to run it as the normal user.

## Supported systems

| System | What happens |
|---|---|
| Ubuntu 24.04 and newer, Debian 12 and newer; x86_64 and arm64 | Full automatic install |
| Other Linux with systemd and Python 3.11+ | Lists the missing requirements, waits, checks again, continues |
| Linux without a working systemd user session (some containers, WSL without systemd), older Python | Explains and stops |
| macOS, Windows | "Not supported yet", and stops |

These checks come before any change.

## The walkthrough

Each step says in one plain sentence what it does and why. Enter picks the safe choice. Every sudo command is shown with its reason and needs a yes. A step already done is detected from the real state of the machine and skipped with a short line.

### 1. Check the machine

- System, architecture, free disk space, and port 7440.
- If port 7440 is used, or a TeamAI from another folder is set up on this computer (its Operator sudo rule or service exists), the installer says so and stops. A systemd user unit `teamai.service` that this installer did not write counts as one.
- If `~/.config/harness` exists and no TeamAI from this installer created it, it belongs to a manual clone, which may be stopped. The installer says so and stops, so it never adopts or deletes that clone's keys. An earlier install leaves a marker there, which is how kept data is recognised **(my call)**.
- Missing packages: git, curl, Python with venv, `bubblewrap`, `passt`, `nftables`, `iproute2`. Shows the `apt` command and runs it after a yes.
- Ubuntu 24.04 and newer stop `bwrap` and `pasta` from creating user namespaces. The deployer's generated host setup (`backend/app/deployer/setup.py`) allows those two programs alone, without weakening the system-wide setting, and also sets up cgroup delegation and lingering. The installer does the same, sharing that logic where practical, with one correction: Ubuntu 26.04 already ships a profile for `/usr/bin/bwrap`, and the deployer adds a second one without looking. A program that already has a profile keeps it, as the deployer does today for `pasta`. The deployer gets the same correction **(my call)**; the conflict was found by reading and must be confirmed on the 26.04 virtual machine.

### 2. Install and start TeamAI

- The program goes in `/opt/teamai`, owned by the installing user, readable by the Operator's user. A home folder would not work: Ubuntu keeps homes private, and the Operator's user must read `backend/app/operator/mcp_server.py`.
- Its path stays the same across upgrades: Claude Code files each conversation under the folder it ran in, and the Operator runs in the program folder.
- It is a git checkout of the release tag. The packager and the ticket check both read its commit.
- The built frontend is downloaded from the GitHub release and checked against its published checksum, so Node is not needed to run TeamAI **(my call)**. Each release from now on carries that file.
- Data goes in `~/.local/share/teamai` (`HARNESS_DATA_DIR`). Tokens and secrets stay in `~/.config/harness`, where TeamAI already keeps them.
- TeamAI runs as a systemd user service named `teamai`, listening on 127.0.0.1:7440, with lingering on so it starts at boot. Its environment must let it find the person's `claude`.
- The step succeeds only when `/healthz` answers and `GET /api/sandbox` reports both `available` and `network`. If the sandbox does not work, it shows the reason. The person can continue, and the final summary says that code nodes will not run.

### 3. Connect the subscription

- Asks: Claude, Codex, both, or later.
- If the chosen tool is missing, offers to install it: Claude Code with its official installer; Codex as its official native Linux build, so Node is not needed **(my call)**.
- Runs `scripts/setup-operator-user.sh` with sudo for the choice made, and writes the four `HARNESS_OPERATOR_*` lines it prints to `.env`.
- That script currently stops when Claude Code is missing. It must accept a Codex-only setup and still refuse a setup with neither tool. A Codex-only TeamAI offers Codex for a new workflow's Operator, never a Claude that cannot start. The super-operator needs Claude Code; without it, it is unavailable and says so.
- It must also accept the native Codex build in the layout the installer downloads.
- TeamAI accepts only Codex 0.169.x today (`SUPPORTED_MINOR` in `codex_config.py`). The installer downloads a fixed version that the release supports, checks its checksum, and uses it only for the Operator. The person's own Codex is neither used nor changed **(my call)**.
- For Codex, it also tests Codex's own sandbox as the Operator's user. If that fails, it explains why and that Codex Operators are not safe to run here yet. It never sets `HARNESS_CODEX_SANDBOX_OK=false` by itself; the summary points to the guide **(my call)**.
- When Claude Code is set up, asks: "May the super-operator read the Operators' conversations, so it can supervise them?" Yes is the default and passes `--owner-reads-home`. It says that this makes the conversations readable to the person's own account, while the Claude and Codex logins stay closed. The setup must verify that for both logins. The answer is remembered for upgrades and can be changed with `teamai setup`.
- The Operator is another user, so it can read what is open to others. Before the setup, the installer looks at the mode of the home folder. If others can enter or read it, it says so and offers `chmod o-rwx` (no sudo, no is the default). It says that the Operator cannot read the files in there only when that is true.
- After a system upgrade with a new Python, the same command and `teamai setup` run the Operator setup again, because its Python environment no longer works.
- Opens the sign-in for the Operator's user in the same terminal: `claude auth login` or `codex login --device-auth`. It then checks that the sign-in exists; if not, it offers to try again or continue.
- "Later" skips the step. The summary says the Operator cannot start yet and how to finish.

### 4. Phone: the VPN

- Asks: "Will you use TeamAI from a phone?" No skips to step 8.
- The VPN is Tailscale. If it is missing, the installer explains what it is, and offers to install it with Tailscale's official installer.
- Signs in with `sudo tailscale up`, showing the link it prints.
- Serves TeamAI over HTTPS inside the person's own tailnet with `tailscale serve`, on port 443, or 7443 when something else is already served on 443. It never uses Funnel and never replaces an existing serve entry. If the tailnet has HTTPS or Serve turned off, it shows Tailscale's own link to turn it on and waits.
- Writes the resulting address to `HARNESS_PUBLIC_URL`, and checks that it answers from this computer.
- Lists the phone's part: install Tailscale, sign in to the same account.

### 5. Voice

- Asks: "Do you want to talk to the Operator by voice?" No goes on.
- Looks for the owner's `transcribe` service at `http://127.0.0.1:7390`, or takes the address and token of one on another computer.
- If there is none, offers to install [transcribe](https://github.com/antoniobruchidev/transcribe), saying first how much disk the model takes (about 3 GB for the standard one) and that it works without a graphics card, more slowly and with more mistakes.
- Installs it with `uv tool install` from a fixed release tag, not a plain clone **(my call)**, installing `uv` when missing. Then runs `transcribe setup` in the terminal, which asks for device, language and model, downloads the model and tests it.
- On CPU, `transcribe setup` must suggest `small` instead of `Systran/faster-whisper-large-v3`. That is a change in the transcribe repo, made before its first tag.
- On CPU the installer also raises `HARNESS_VOICE_TIMEOUT_S` above its default of 60 seconds. The service itself gives up at 120 seconds, waiting included, so a longer limit in TeamAI needs a longer one there too. The builder measures `small` on an ordinary processor with a 5-minute recording, the longest the phone makes, and sets both limits from the result.
- An AMD card needs a file downloaded by hand. The installer explains it and suggests CPU as the easy choice.
- Makes sure its service runs at boot, creates a token named `teamai`, writes `HARNESS_VOICE_SERVICE_URL` and `HARNESS_VOICE_SERVICE_TOKEN`, and transcribes a test clip through the service: a short one on a graphics card, about a minute on CPU. From the time it took, it tells the person if long recordings are likely to fail.
- When voice is declined, says that the phone app can use the phone's own speech recognition ("On this phone", where Apple or Google may process the audio) and that the phone web page has no voice without the service.
- A failure here never blocks the rest of the install.

### 6. Terminal password

- Explains it: a second password the phone needs before it can run a command the Operator hands over or type to the super-operator.
- Runs `scripts/shell-password.sh`, repeating on a refused password, then sets `HARNESS_SHELL_HANDOFF=1`. The person can skip it; the setting then stays off.
- Restarts TeamAI once, so the settings from steps 3 to 6 apply before pairing.

### 7. Pair the phone

- Shows how to get the app: the Android file on the site's TeamAI page; on iPhone, contact Antonio for a TestFlight invite; or the phone's browser with no app.
- Shows a QR code and link in the terminal from TeamAI's own pair code, which works once and expires after 10 minutes. Offers a new one when it expires.
- Waits until the device appears as allowed, then names it. The person can skip.
- The QR code needs no online service.

### 8. Finish

- Opens the browser at `example-loop`, signed in with the owner link, or prints the link on a computer without a desktop.
- Prints a short summary: what works, what was skipped and the command to finish it, where the data is, how to upgrade and uninstall.
- Asks the person to restart the computer once. Membership of the Operator's group applies only after that.

## The `teamai` command

Installed at `/usr/local/bin/teamai` **(my call)**, small on purpose:

- `teamai open`: opens TeamAI signed in, or prints the link.
- `teamai setup`: runs the walkthrough again for skipped or changed parts (subscription, phone, voice, password).
- `teamai status`: version, whether it runs, whether the sandbox works, the phone address.
- `teamai uninstall`: see below.

## Running it again, and upgrades

- **Unfinished install:** continues at the first unfinished step.
- **Same version, finished:** says so and offers `teamai setup`.
- **Newer version:** shows both versions and asks. If a run is in progress or an Operator is live, it says that they will be stopped.
- **Older version than installed:** refuses.

An upgrade downloads and prepares the new version while the old one runs. It then stops TeamAI, backs up the data, settings, `~/.config/harness`, the tickets (`~/.local/share/harness/tickets`) and the Operator's files and memory (`/var/lib/harness/operator`), switches, starts and checks as in step 2. If the new version does not start healthy, it puts back the old program and the backup, starts it, and says what failed. When the computer stops during the switch or the start, the next run looks first: if the new version is in its place and works, the upgrade is finished and not undone, so that nothing made since is lost **(ruled during the build)**. Otherwise it goes back, after a yes, and sets aside what is there instead of deleting it. The latest two backups are kept in `~/.local/share/teamai-backups`, private to the user **(my call)**. It checks for enough disk space first.

Settings live inside the program folder today: `.env`, `config/local-*.yaml`, and `config/models.yaml` and `config/external-resources.yaml`, which Settings can edit and git tracks. An upgrade must keep the person's own changes and still bring in newly shipped models and prices. Where both changed the same entry, the person's wins. How is the builder's choice.

An upgrade re-runs the Operator setup when that script, the Claude binary or the release's Codex version changed, with the same flags as before. This happens only after the new version is healthy, so putting back the old version never has to undo it. If the Operator setup itself fails, the new version stays, and the summary says the Operator needs `teamai setup`. The Operator's repos and conversations are not touched by an upgrade, so they are not in the backup **(my call)**.

## Uninstall

`teamai uninstall` shows what it will remove and asks once.

- **Removes:** the service, `/opt/teamai`, the `teamai` command, the Operator's user, its home and sudo rule, any sandbox permissions the installer added, and the `tailscale serve` entry it created.
- **Keeps:** the data, settings, `~/.config/harness`, tickets and backups. Before the Operator's user goes, its repos, files and conversations are copied into the data folder, owned by the person; its Claude and Codex logins are not.
- **Deletes the kept data** only after a second question, where the person types `delete`.
- **Leaves alone:** Tailscale, Claude Code, Codex, transcribe and system packages, and says so.

A later install finds the kept data and uses it. It also puts the Operator's repos, files and conversations back under the new Operator user, so conversations resume; the person signs in to Claude or Codex again **(my call)**.

Folders of an earlier Operator whose user is gone are never deleted by an install or a setup, and by an uninstall only when an uninstall copied them just before or `delete` is typed: otherwise they are moved aside, whole, into `/var/lib/harness-operator.kept-<time>` and `/var/lib/harness.kept-<time>`, which only root can enter and nothing uses, and the uninstaller lists them **(my call)**.

## Safety

- The installer keeps a private log (mode 600) of steps and errors at `~/.local/state/teamai/install.log`, without tokens, passwords or pairing links.
- `.env` is mode 600.
- Every download uses HTTPS. The frontend file is checked against its checksum. The other official installers (Claude Code, Tailscale, uv) are named with their address before they run.
- Nothing is sent to Antonio: no telemetry.

## Testing

- Automated tests for the script's logic with stand-ins for system commands, run through `scripts/test.sh`, following `backend/tests/operator/test_setup_script.py`. None of them changes the system.
- Before the site shows the command, a full run on clean virtual machines of Ubuntu 24.04, Ubuntu 26.04, Debian 12 and Debian 13: install, reboot, interrupted install, upgrade, failed upgrade, uninstall, reinstall over kept data. The owner's own computer hides missing steps, so it does not count.
- Subscription sign-ins and a real phone need a person. The owner does those once in a virtual machine.

## Release and handover

Needed before the command goes live:

1. `transcribe` gets the CPU changes above and then its first release tag.
2. A TeamAI release that contains the installer, with a GitHub release carrying the built frontend and checksum. v0.3.0 cannot be used, as it has no installer.
3. An Android preview APK built from that same release, with its signing checked. The existing local APK is from 2026-12-12 and is too old.

The site session then gets: `scripts/install.sh`, the tag, the exact command, the supported systems table and the APK. Until then the site shows no command. Each later release repeats this handover.

The README's Install section leads with the command and keeps the manual steps.

## Left to the builder

- How the script is split, as long as the site serves a single file.
- How progress is recorded, provided the machine's real state wins over any record.
- How the frontend file is built and attached to a release.
- Exact wording, within "one plain sentence per step".

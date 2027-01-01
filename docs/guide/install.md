# Install TeamAI with one command

> **Not live yet.** The address below does not answer yet. Until it does, follow [Setup and run](setup-and-run.md).

```bash
curl -fsSL https://antoniobruchi.dev/install/teamai.sh | bash
```

Run it in a terminal, as your normal user, not as root. It asks questions and says what each step does. First it says that it checks whether you may use `sudo`, and runs `sudo -n true` and, if that is not enough, `sudo -v`, which may ask for your password. After that, it shows every `sudo` command before it runs, and waits for your yes. Where a question has a `[y/N]`, Enter means no.

To set up a copy you can change as a developer, follow [Setup and run](setup-and-run.md) instead.

## Which computers

| System | What happens |
|---|---|
| Ubuntu 24.04 or newer, Debian 12 or newer | It installs everything it needs. |
| Other Linux with systemd and Python 3.11 or newer at `/usr/bin/python3` | It lists the missing packages, waits while you install them, then goes on. |
| Linux without a systemd user session (containers, WSL without systemd), or an older Python | It says why and stops. |
| A Mac with macOS 15 (Apple or Intel chip), or macOS 26 or 27 (Apple chip) | It installs everything it needs, but was [tested only on GitHub's machines so far](../../README.md#on-a-mac-tested-only-on-githubs-machines-so-far). See [On a Mac](#on-a-mac). |
| A Mac with a newer macOS | Not tested yet. It says so in one line and goes on. |
| An older macOS, Windows | Not supported. It says so and changes nothing. |

The processor must be 64-bit: x86_64 or arm64 (`aarch64`). arm64 is not tested yet. The disk that holds `/opt` needs 2 GB free. The downloads for Codex and for voice need more.

The installer does not touch a TeamAI that was set up another way. If it finds one, or a systemd user service named `teamai` that it did not make, or finds port 7440 taken, it says so and changes nothing.

## On a Mac

> **Tested only on GitHub's machines so far**, not on anyone's own Mac. The README lists [which ones, and what was not tested](../../README.md#on-a-mac-tested-only-on-githubs-machines-so-far). Make a backup first.

Run the same command in the Terminal app, logged in at the Mac's own screen, with an administrator account. What differs from Linux:

- **git.** A new Mac has none. The installer opens Apple's own window that installs the "command line tools", waits until they are there, and goes on by itself. The download can take from a few minutes to an hour. If you closed that window, press Enter in the Terminal to open it again. If you have a working git from Homebrew, that is enough.
- **Disk space.** Besides the 2 GB for TeamAI, Apple's tools take about 2 GB if they are missing, and Codex about 420 MB.
- **Your password.** `sudo` asks for the password that you log in to this Mac with. Nothing shows while you type it. It can ask again after some minutes.
- **Python.** TeamAI brings its own, into `/opt/teamai/python`. A Python that you have is not used or changed. You do not need Homebrew.
- **When it runs.** TeamAI starts when you log in to the Mac, not before, and rests while the Mac sleeps. After a restart, log in once. macOS may tell you that a program can run in the background: that is TeamAI. If you switch it off in System Settings (General, Login Items & Extensions), it does not start any more.
- **The service** is a LaunchAgent, `~/Library/LaunchAgents/dev.antoniobruchi.teamai.plist`. Its log is `~/Library/Logs/TeamAI/teamai.log`, never more than about 10 MB with the older part.
- **Tailscale.** If it is missing, the installer shows [its download page](https://tailscale.com/download/mac) and waits while you install the app and sign in. The app works only while you are logged in.
- **Voice.** The installer does not set up transcribe on a Mac, because it has not been tried there. You can use one on another computer, or the phone's own speech recognition.
- **Other devices in your network.** macOS asks you before a program that runs in the background, as TeamAI does, may reach them, and it does not ask for the Terminal app. So the installer tests a voice service on another computer twice: from the Terminal, and through TeamAI itself after its restart. If macOS asks about the local network, click Allow. If TeamAI does not reach the service, open System Settings, Privacy & Security, Local Network, and switch it on there. It is probably listed by the name of its Python, such as `python3.13`. The same permission counts for all that TeamAI reaches in your home network, such as a model on another computer. After an upgrade that brings a new Python, macOS may ask again.
- **Making and removing the Operator's user.** macOS may ask whether the Terminal app may administer the computer: click Allow. If it refuses, the installer says so. Then switch the app on in System Settings, under Privacy & Security, Full Disk Access, quit it, open it and run the same command again. The setup also writes `/etc/ssh/sshd_config.d/010-teamai-operator.conf`, so that nobody logs in as that user over SSH, and puts its name in `/var/at/cron.deny` and `/var/at/at.deny`, so that it starts nothing at a set time. The installer tells you before it asks for `sudo`. The uninstall removes the file and the name.
- **Signing the Operator in.** Its programs run apart from your desktop, so they cannot open a browser. They show an address, which you open yourself. They start only through `sudo /private/var/lib/harness/bin/run-as-operator claude` (or `codex`), never with `sudo -u harness-operator`. The installer takes `HARNESS_OPERATOR_CLAUDE`, `HARNESS_OPERATOR_CODEX`, `HARNESS_OPERATOR_OPENCODE` and `HARNESS_OPERATOR_SUDO` out of `.env`, because they would go around that.
- **Links.** The sandbox accepts no folder that leads through a link. If your home or data folder is one, TeamAI uses the real folder behind it, and the installer says so. If you move it later, run the install command again.
- **Restarting.** You do not have to restart the Mac after the install, also not for the Operator's group.
- **If TeamAI does not answer,** `teamai open` says whether it is stopped or keeps failing, and shows the command that starts it or shows its log.

The steps, upgrade and uninstall below are otherwise the same. The sandbox and the Operator have some weaker limits on a Mac: see [Security](security.md) and [Operator](operator.md).

## Read the script first

You can look at the script before you run it:

```bash
curl -fsSL https://antoniobruchi.dev/install/teamai.sh -o teamai.sh
less teamai.sh
bash teamai.sh
```

It is `scripts/install.sh` in the TeamAI repository. From 0.5.1 on, the copy that the site serves also names the exact commit and the checksum of the web pages it installs, so a tag or a release that somebody changes later on GitHub is refused.

## What happens, in order

1. **It looks at your computer.** Nothing is changed yet.
2. **It installs the system packages** that are missing: git, curl, Python's venv, and the tools for the sandbox, with your account's own D-Bus where it has none. On a Mac that is only git, and TeamAI brings its own Python.
3. **It downloads TeamAI** into `/opt/teamai`, with the web pages already built, and checks their checksum. So you do not need Node. Then it installs the Python libraries, each with a fixed version and checksum.
4. **It prepares the sandbox** that code in your workflows runs in, and lets your services start with the computer. A Mac needs neither.
5. **It starts TeamAI** in the background, as your service (systemd's `teamai`, or a LaunchAgent on a Mac), on `127.0.0.1:7440`. If the sandbox does not work, it tells you why and asks whether to go on. Without it, code nodes do not run. If you say no, restart the computer and run the command again.
6. **It adds the command** `teamai` in `/usr/local/bin`.
7. **It connects your subscription** for the [Operator](operator.md).
8. **It asks: "Will you use TeamAI from a phone?"** If you say no, steps 9 to 12 are left out.
9. **Phone access** with Tailscale.
10. **Voice.**
11. **The terminal password.**
12. **Pairing your phone.**
13. **The end:** a summary of what works and what you skipped, then TeamAI opens in your browser, signed in. Try the workflow `example-loop` first: it needs no account.

On Linux, restart the computer once when it suits you. New permissions, such as your place in the Operator's group, apply only after that.

## What needs sudo

| Command | Why |
|---|---|
| `sudo apt-get update`, `sudo ... apt-get install` | The system packages (Ubuntu and Debian). |
| `sudo install -d ... /opt/teamai` | A folder for the program, which belongs to you and which the Operator can read. |
| `sudo bash -s` | The sandbox permissions. The script it runs is printed first. |
| `sudo loginctl enable-linger` | TeamAI starts with the computer, before you log in. |
| `sudo install ... /usr/local/bin/teamai` | The `teamai` command. |
| `sudo bash .../setup-operator-user.sh` | Makes the Operator's own user, `harness-operator`. |
| `sudo -u harness-operator ...`, `sudo sudo -u ... -g harness-operator ...` | Checks and signs in Claude or Codex for that user, and checks that your account cannot read the sign-in. |
| `sudo tailscale up`, `sudo tailscale serve` | Phone access only. |
| `sudo mkdir`, `sudo mv`, `sudo groupdel` | Only if an earlier Operator left folders or its group behind. The folders are moved aside, and the group is removed. |

On a Mac there are fewer:

| Command | Why |
|---|---|
| `sudo install -d ... /opt/teamai`, and `sudo /usr/bin/install ... -d /usr/local/bin` if that is missing | The folders for the program and for its command. |
| `sudo /usr/bin/install ... /usr/local/bin/teamai` | The `teamai` command. |
| `sudo /bin/bash .../setup-operator-user-macos.sh` | Makes the Operator's own user, `harness-operator`, and what starts its programs. Closes SSH, cron and `at` to that user. |
| `sudo /private/var/lib/harness/bin/run-as-operator claude` (or `codex`) | Signs in Claude or Codex for that user. |
| `sudo -u harness-operator ...`, `sudo sudo -u ... -g harness-operator ...` | Checks the sign-in, and that your account cannot read it. |
| `sudo tailscale ...` | Phone access, only if you have Tailscale without its app. |

An upgrade uses `sudo` to measure, copy and put back the Operator's folder in `/private/var/lib/harness`, and to set up its user again. An uninstall uses it to stop the Operator's programs, copy its files, run the same script with `--uninstall`, and delete the `teamai` command and the emptied `/opt/teamai`. Without an Operator, only that last part is left.

Commands that only look something up are listed together and asked once. Upgrade and uninstall ask for their own commands, also shown first. Tailscale's installer calls `sudo` itself.

## Stopping and going on

You can stop at any time with Ctrl-C. Run the same command again and it goes on from what is left. What is done already is not done again.

Once all is installed, the same command only checks. It may ask to look at the Operator's sign-in: Enter means no, and nothing is changed. If the check finds that TeamAI has to restart, it asks before it stops a run or an Operator at work.

**After you upgrade your system** to a release with a new Python (Debian 12 to 13, for example), run the install command again. It makes TeamAI's Python environment again, and then the Operator's, with the same `sudo` command as the first time.

The installer keeps a log in `~/.local/state/teamai/install.log`. Only you can read it, and tokens, passwords and pairing links are left out of it.

## Your subscription

It asks which one the Operator uses: Claude, ChatGPT (with Codex), both, or later.

- **Claude** needs Claude Code at `~/.local/bin/claude`. If it is not there, the installer offers to run Anthropic's own installer, `https://claude.ai/install.sh`. It also asks whether the [super-operator](operator.md) may read the Operators' conversations. Enter means yes. The Operator's sign-ins stay closed to it.
- **Codex** is downloaded for the Operator's user only (about 420 MB). A Codex of your own is not used or changed. The installer then tests Codex's sandbox. If it does not work on your computer, it says so: a Codex Operator is not safe to run there yet. See [Operator](operator.md).

The Operator runs as another user of the computer, so it can read what is open to all users. New systems close your home folder to others, but one made by an older system may still be open. The installer looks. If yours is open, it says so and offers to close it with `chmod o-rwx`, without `sudo`. Enter means no.

Then you sign in, in the same terminal, for the Operator's user. With Codex alone the Operator works, but the super-operator does not, because it needs Claude Code.

## Phone access

The installer uses [Tailscale](https://tailscale.com), a private network between your own devices. If it is missing, the installer offers to run `https://tailscale.com/install.sh`. You sign in with the link it shows. TeamAI is then served over HTTPS to your own network only, on port 443, or 7443 if 443 is in use. It never turns on Tailscale Funnel, which would put it on the internet.

On the phone, install Tailscale and sign in to the same account. You can give up this step and finish it later. Voice, the password and pairing wait for it.

## Voice

With voice, you record a message on the phone and it reaches the Operator as text. A free service called [transcribe](https://github.com/antoniobruchidev/transcribe) turns the recording into text, on a computer of yours. The installer can:

- use one that already runs on this computer;
- use one on another computer (you give its address and token);
- install it here, with the tool `uv`, which it offers to install too.

The model takes about 3 GB of disk with a graphics card, or about 500 MB for the small one that is suggested without one. Without a graphics card it works, more slowly and with more mistakes. With AMD graphics, you need a file that you download by hand, or you type `cpu`. The download can take half an hour or more, and nothing may move for long stretches. Ctrl-C is safe: run the command again later. The model is then downloaded from the beginning.

The installer sends a test recording of about a minute through the service. If it is slow, it warns you that long recordings may fail. A problem with voice never stops the install.

Without voice, the phone app can use the phone's own speech recognition ("On this phone"), where Apple or Google may process the audio. The web page in the phone's browser has no voice.

## The terminal password

A second password, at least 8 characters, that a phone needs before it can run a command on your computer. You can skip it. Then a phone cannot run commands.

## Pairing

The installer shows a QR code and a link. It works once, for 10 minutes. Keep both to yourself: whoever uses the code or the link first is let in. Scan the code with the app or the phone's camera, then give the phone a name.

- Android: get the app from the TeamAI page on [antoniobruchi.dev](https://antoniobruchi.dev).
- iPhone: contact Antonio for a TestFlight invitation.
- Without an app: use the phone's browser.

More in [Phone access](phone-access.md) and [The phone app](mobile-app.md).

## The `teamai` command

| Command | What it does |
|---|---|
| `teamai open` | Opens TeamAI in the browser, signed in. Without a desktop it prints the link. |
| `teamai setup` | Sets up or changes one part: subscription, phone, voice, password or pairing. |
| `teamai status` | The version, whether TeamAI runs, whether the sandbox works, and the phone address. |
| `teamai uninstall` | Removes TeamAI. |

## Upgrade

Run the same install command again. If there is a newer version, it asks whether to upgrade. It never goes back to an older one.

1. The new version is downloaded and prepared while the old one still runs. The backup needs free disk space, and `sudo` to copy the Operator's files. If there is not enough space, the upgrade stops before anything is backed up.
2. If a run or an Operator is at work, it asks before it stops them.
3. It stops TeamAI and makes a backup of your data, settings, tokens, tickets and the Operator's files. The Operator's repos and conversations are not in it, because an upgrade does not touch them.
4. It starts the new version and checks it.
5. If the new version needs it, or your Claude Code has changed, it sets up the Operator's user again, with `sudo`. If that fails, the new version stays and is not undone. The Operator may not start until you run `teamai setup` and choose the subscription.

Your changes to the settings are kept, and new models and prices are added.

Backups are in `~/.local/share/teamai-backups`, one folder per upgrade, named after the date and the old version. The latest two are kept. A backup is also kept beyond those two when the old version did not start after the installer went back to it. Backups hold your keys and tokens.

**If the upgrade fails**, the installer puts the old version and your files back, starts it, and says what went wrong. Do not try the same version again: wait for a newer one, or [report the problem](https://github.com/antoniobruchidev/team-ai/issues) with what the log says.

**If the computer stopped in the middle**, run the install command again: it puts things in order first. If the new version is already in place and works, the upgrade is finished, and everything you made since stays. Otherwise it goes back to the old version. It first lists what it sets aside and where, and asks.

Sometimes it keeps what it replaced, and tells you where. This happens when it goes back after an interruption, or when the old version does not start either. Look for:

- folders named `.<name>.teamai-<backup>` beside your data, tokens, tickets or Operator folder;
- a folder `<backup>.settings` beside the backup.

Delete them when you are sure you need nothing from them.

## Uninstall

```bash
teamai uninstall
```

It lists what it removes and asks. It removes the service, `/opt/teamai`, the `teamai` command, the Operator's user with its sign-ins, the sandbox permissions that the installer added, and TeamAI's address in Tailscale.

It keeps your data (`~/.local/share/teamai`), tokens and keys (`~/.config/harness`), tickets (`~/.local/share/harness/tickets`), backups and the log. Unless you type `delete` (below), the Operator's repos, files and conversations are first copied into `~/.local/share/teamai/operator-archive`, without its sign-ins. It leaves Tailscale, Claude Code, Codex, transcribe and system packages alone. On Linux your services still start with the computer; it shows the command to turn that off. On a Mac it also removes the LaunchAgent, its log and TeamAI's own Python, and leaves Apple's command line tools.

After your yes, it asks whether to type `delete`, which removes all that it would keep. It also removes the Operator's repos, files and conversations, with no copy. **This is final.** Enter keeps everything.

If the Operator's user was gone before the uninstall, there may be no copy of its folders. Unless you type `delete`, they are then moved to `/var/lib/harness-operator.kept-<time>` and `/var/lib/harness.kept-<time>`, which only root can enter. On a Mac they are in `/private/var/lib`.

If you install again later with the same command, the data and settings that you kept come back. The Operator's files come back only when you connect Claude or Codex again and allow the commands that restore them. If you choose "later", they stay in `operator-archive`, and `teamai setup` offers them when you choose the subscription. The installer never puts back folders that were moved to `*.kept-<time>`.

If the computer stops during an uninstall, run `teamai uninstall` again. It finishes also when the program is already half deleted.

## No sudo?

Some computers, often Debian, have no `sudo`, or your account may not use it. The installer stops and shows the command to run. On Debian it asks for the root password:

```bash
su - -c 'apt-get install -y sudo && usermod -aG sudo YOUR_USER_NAME'
```

On Ubuntu root has no password. Someone whose account is an administrator of that computer has to run `sudo usermod -aG sudo YOUR_USER_NAME`.

Then restart the computer and run the install command again.

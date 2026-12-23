# Installer results on clean machines

Date: 2026-12-23. Plan: `2026-12-22-curl-installer.md`, Task 14. Tool: `scripts/vm-test.sh`, which starts a fresh cloud image in QEMU, serves the release files from a test server, types the answers and checks the machine afterwards.

All releases were built from commit `09a082f1`. Later commits up to the pull request changed only the test driver and documents, unless a line below says otherwise. Every machine downloaded its packages itself.

## Results

Checks passed / failed.

| Scenario | Debian 12 | Debian 13 | Ubuntu 24.04 | Ubuntu 26.04 |
|---|---|---|---|---|
| Install on a clean machine | 21 / 0 | 21 / 0 | 21 / 0 | 21 / 0 |
| Failed upgrade, upgrade, uninstall and install again, uninstall with everything | 61 / 0 | 61 / 0 | 60 / 1, repeated 61 / 0 (a) | 61 / 0 |
| Power cuts in the upgrade and the uninstall, leftovers of a cut uninstall | 328 / 0 | - | - | 328 / 0 |
| Operator with the real Codex, not signed in; `/var/tmp` on its own disk; links swapped by the Operator during the setup | 29 / 1 (b) | - | - | 30 / 0 |
| Home folder open to others; the Operator's Python broken by a system upgrade | 39 / 0 | - | - | 39 / 0 |
| A `teamai.service` the person made | 22 / 0 | - | - | 22 / 0 |
| Our own service file torn by a power cut | 26 / 0 | - | - | 26 / 0 |
| Debian 12 upgraded to 13 with TeamAI on it | 26 / 0 | | | |
| Voice on the processor, `small` model, first stopped during its download | - | - | - | 11 / 0 (c) |

`-` means not run there.

- **(a)** After the failed upgrade, code in the sandbox once could not look up a name ("Temporary failure in name resolution"). Two later fetches in the same run worked, and so did both repeats. Four machines shared one line at the time; a lost answer is likely, not proven. A reviewer found no cause in the installer or TeamAI: the failed look-up took 10 seconds longer, as two tries without an answer do.
- **(b)** Codex leaves its own `/tmp/codex-daemon-<uid>` behind. Accepted: it goes when `/tmp` is emptied.
- **(c)** A first run (4 / 3) failed because the driver pressed Ctrl-C after a fast line had already finished the download. The driver was corrected.

An account without sudo was tried earlier, at `1d1be15d`, on Debian 12 and Ubuntu 26.04: 5 / 0 each.

## Backend test suite

At `207d3b03`: 7207 passed, 2 failed, 15 skipped, on a computer whose own network was at fault that day, so that its sandbox found no names. That explains the 15 skipped tests and one failure. Their four test files ran on a clean Ubuntu 26.04 machine instead: nothing skipped, all network tests passed.

Two tests failed once each, both from timing in code that the installer does not change, and passed when repeated: `test_answer_after_answered_is_409` (6 of 6) and `test_a_failed_start_kills_the_app_and_the_spawn_is_a_service` (5 of 5).

## Known behaviour

- After an upgrade from Debian 12 to 13, TeamAI does not run until the person runs the install command again. That repairs TeamAI and the Operator.
- An Operator program that keeps swapping folders can make the setup stop with an error. It cannot lead root elsewhere.

## What this does not show

- A real GitHub release and the address on the site: a test server stood in for both.
- Sign-ins to Claude and Codex, Tailscale, and a real phone. Claude Code was a stand-in.
- An upgrade from a release with other code or data: the two versions differed only in their number.
- Power cuts at every moment, on a real disk, or on Debian 13 and Ubuntu 24.04.
- Graphics cards, desktop systems, an Ubuntu release upgrade, and arm64, which is **not tested yet**.

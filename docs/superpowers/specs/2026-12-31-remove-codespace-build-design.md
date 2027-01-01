# Remove the Codespace build route and the saved Claude token

Status: draft for the owner's review, 2026-12-31. For the version after 0.4.0.
Replaces "The Codespace build route" and the Claude parts of "Credentials" in
[the Codespace design of 2026-10-29](2026-10-29-codespace-node-design.md).

## Intent

`Settings > Codespaces` asks for a Claude token made with `claude setup-token`. TeamAI
saves it on the owner's computer and uses it for one thing: the `Codespace` choice of
`Start build`. The field reads as if it were for Claude cloud sessions in general,
which such a token cannot start.

The owner decided on 2026-12-31 to remove both the route and the token for good.
Builds keep two routes, the Routine and GitHub Actions. This does not wait for
Anthropic's answer on the [Claude cloud session node](2026-12-31-claude-cloud-session-node-design.md).

## Goals

1. `Start build` no longer offers or accepts a Codespace.
2. TeamAI has no place to enter or keep a Claude setup-token, and no longer uses the
   saved one.
3. A token saved by an older version is deleted at the first start of the new one,
   and the owner is told once.
4. Nothing already running or already recorded breaks.

## Not touched

- The `Codespace` node and `Preview`.
- The optional GitHub token in the `Codespaces` tab. It serves both of those.
- The Routine and its trigger token.
- The Actions route and its GitHub secret `CLAUDE_CODE_OAUTH_TOKEN`, which GitHub
  keeps, not TeamAI.
- A `CLAUDE_CODE_OAUTH_TOKEN` that the owner set in the environment TeamAI starts in.
  The super-operator and the reviewer accept it as their login. It is not the saved file.

## Start build

- The dialog loses the `Run on` choice and the Codespace route line. It still shows
  which route will run: "claude.ai/code routine" or "GitHub Actions".
- `POST /tickets/{id}/build` takes `via` `auto` or `actions`. `codespace` is refused
  (422) and the ticket keeps its status, so a browser tab left open from the old
  version starts nothing.
- The launch code for the route goes, with its copy of the Actions tool list, the
  reading of the Routine prompt from the guide, and its tests. The Routine prompt page
  stays: people paste it into their Routine.

## What stays for old builds

An update can happen while a Codespace build runs. The Claude process there already
has its token, so deleting the file does not stop it. These parts stay:

- Tickets keep the recorded route `codespace` and stay readable.
- The Codespace is deleted when the pull request opens, when the ticket leaves
  `building`, or at its 360-minute limit, as today.
- A build that ends without a pull request is recorded in the ticket as today, and
  `Start build` is offered again with the two remaining routes. The page does not show
  that message today, though the guide says so; the guide text goes, the page stays.
- `Dismiss` still ends the build's Codespace.

The tests for these stay.

## The saved token

The file is `codespace_claude_token` in the tokens folder (`~/.config/harness`).

- **At every start**, if the file is there, TeamAI records that the notice is due and
  then deletes the file. In that order, a stop between the two loses nothing: the next
  start does both again.
- The file is not read, and its content never reaches a log or a message.
- If it cannot be deleted, TeamAI starts anyway, logs the kind of error and tries
  again at the next start. The notice waits until the file is gone, because it says
  that the token was deleted.
- **Settings:** `GET /codespaces/config` returns only `separate_github_token`. `PUT`
  refuses a body with `claude_token` (422, fixed text, the value is never repeated)
  and saves nothing from it. `DELETE /codespaces/config/claude_token` is gone.

The `Codespaces` tab keeps the GitHub token, with this line: "For the Codespace node
and Preview. Leave it empty to use the token from the GitHub tab."

## The notice

Shown once above the canvas, until the owner presses `OK`:

> TeamAI no longer keeps a Claude token. The one saved in Settings > Codespaces was
> deleted. A backup from an upgrade may still hold it. If you use that token nowhere
> else, for example not as the GitHub secret for builds, also revoke it in your Claude
> account: see "The old Claude token" in the Codespaces guide.

- Only for people who had a token saved. A new install never sees it.
- The server remembers `OK`, so it does not come back in another browser.
- Only the owner can read or close it, not the Operator.
- My call: it shows on the desktop page, not on the phone. The phone view is kept
  small on purpose, and nothing is urgent here.

## The copy in upgrade backups (question for the owner)

The installer's upgrade copies the whole tokens folder into
`~/.local/share/teamai-backups` before the new version starts, and keeps the latest
two backups, and longer when the old version did not start after going back. So a token
saved in the old version stays in a backup for some time. If the installer goes back to the old version, the token comes
back with everything else, as the installer promises.

Recommended: leave the backups alone and say it in the notice and the guide.
Revoking the token is what makes every copy useless. The alternative is to delete the
file inside the backups too, which changes a backup after it was made.

## Revoking

Corrected 2027-01-01. Claude Code has no command to list or revoke these tokens.
[Anthropic's help centre](https://support.claude.com/en/articles/10310342-how-do-i-log-out-of-all-active-sessions)
lists Claude Code sign-ins and tokens on claude.ai under Settings > Account > "Where
you're logged in", or else under Settings > Claude Code. It does not say whether a
setup-token has its own entry there. "Log out of all devices" ends all of them.

So the guide names both ways, and that a token lasts one year if it is not revoked. It also says how not to revoke
the wrong one: the GitHub secret for Actions builds is made with the same command, and
the entries look alike. Whoever is unsure makes a new token, puts it in the GitHub
secret, and then revokes the old ones. A Codespace build still running should end first. The owner checks the first path on
their own account before the release.

## Guides

- `docs/guide/codespaces.md`: two uses instead of three; the build route, its costs,
  its setup step and its known gaps go; a short section "The old Claude token" comes in.
- `docs/guide/tickets.md`, `docs/guide/story.md`, `docs/guide/settings.md`, `README.md` and
  `docs/superpowers/followups.md`: no Codespace build.
- The 2026-10-29 design gets a line at the top that points here. Its text stays as
  history. It calls the token "owner's decision" under a heading that says "my calls";
  the new line says that the owner has now decided against it.
- `CHANGELOG.md`: one line under Removed for the route, one under Security for the
  token, its deletion and the advice to revoke it.

## Checks

- Tests: `via: codespace` refused and the status kept; the file deleted at start and
  the notice due; no file, no notice; a failed deletion does not stop the start and
  shows no notice; `OK` closes it for good; the Operator is refused; `PUT` with a
  Claude token saves nothing and does not repeat it; a running Codespace build is
  still followed and cleaned up after the update.
- A search of the code finds no other place that takes or stores a setup-token.
- The dialog, the tab and the notice are checked by the owner's eye.

## My calls

- `.devcontainer` keeps installing Claude Code. A `Preview` runs a whole TeamAI, whose
  Operator needs the program, and I cannot test a change to it without a real Codespace.
- The notice is a small part of its own, not a general message system.

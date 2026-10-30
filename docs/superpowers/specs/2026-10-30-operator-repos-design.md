# Operator repos: local git storage for the Operator

## Intent

The Operator sometimes needs a project of its own, outside TeamAI: notes, sources and drafts
that grow over many sessions and deserve a history. The first one is a legal research on condo
fees in Italy; the owner gives the Operator the details in the pane. The Operator gets one
folder on this machine where it creates and commits git repos. The owner reads them by cloning
into their own storage. Nothing goes to GitHub.

## Goals

- A folder, `/var/lib/harness/repos`, where the Operator creates repos with
  `git init` and commits to them.
- The owner can clone any repo there into their own storage and `git pull` it later, as their
  own user. The owner's git reads the source through the Operator's user (a sudo rule for
  `git-upload-pack`), so nothing the Operator writes in a repo's settings ever runs as the owner.
- The Operator knows the folder exists and where a new repo goes.
- Setup is repeatable: it lives in `scripts/setup-operator-user.sh`.

## Non-goals

- No GitHub, no remote of any kind, no push from the Operator.
- No UI in TeamAI for these repos. The owner uses git and their own editor.
- No change to the research itself: what the Operator researches, and how, is the owner's
  conversation with it.

## Anti-goals (a failure even if it works)

- The Operator gaining any new access to the owner's files, the owner token, the tickets or the
  TeamAI checkout. Group membership runs one way: the owner gains access to the Operator's
  group-readable files, never the reverse.
- The owner's group membership exposing the Operator's home: its Claude Code login and its
  session transcripts.
- Anything the Operator writes into a repo (its `.git/config`, hooks, scripts) running as the
  owner through a clone or a pull. The Operator reads the web, so a prompt injection could aim
  for exactly that.
- Anyone besides the Operator writing into the repos folder (the owner's changes go back as a
  request to the Operator, not a push).

## Decided by the owner

- Storage is local; no GitHub.
- The owner's user (`carpez`, the script's `$OWNER`) joins the `harness-operator` group, and
  that is how they reach the repos.
- The owner clones a repo from the folder into their own storage.
- One folder for all repos, named per project (e.g. `condo-fees-italy`), not per workflow.
- Clone and pull go through a sudo rule for `git-upload-pack` as `harness-operator`, not through
  `safe.directory`.
- The setup goes into `scripts/setup-operator-user.sh`.

## The folder

- `/var/lib/harness/repos` (beside `/var/lib/harness/operator`, outside the Operator's home), owner `harness-operator`, group `harness-operator`, mode
  `2750`. The setgid bit keeps the group on everything created inside; the skill has the
  Operator create each repo with `git init --shared=0640`, so the group can read but never write its files
  whatever its umask (my call); others get nothing because the folder itself is closed to them.
- The group can read and enter, not write. Only the Operator commits.
- The Operator is one OS user for every workflow, so every workflow's Operator sees every repo
  here. That is accepted: the owner names the project when they ask for one.

## The setup script (new steps in `scripts/setup-operator-user.sh`)

1. The Operator's home becomes mode `700` (today `750`, group `harness-operator`): once the owner
   joins the group, 750 would let them read its Claude Code login and transcripts. Nothing needs
   the group there; the owner reaches the Operator only through sudo (my call).
2. Create the folder as above (`install -d -o harness-operator -g harness-operator -m 2750`).
3. Add `$OWNER` to the group (`usermod -aG harness-operator "$OWNER"`); skip when `id -nG`
   already lists it.
   The Operator's own git identity is set once (`user.name` "TeamAI Operator", `user.email`
   `harness-operator@localhost`), only when it has none, or its first commit fails (my call).
4. Add a second line to the existing sudoers file, validated with `visudo` as today:
   `$OWNER ALL=(harness-operator) NOPASSWD: /usr/bin/git-upload-pack` (the path from
   `command -v git-upload-pack`). No `safe.directory` entry is written.
5. Checks, after the steps above: the owner cannot read the Operator's home; the owner can enter
   the repos folder (as a group member; the check uses `sudo -u "$OWNER" -g harness-operator`,
   since the new membership is not active in any running session yet).
6. The closing message tells the owner to log out and back in (or `newgrp harness-operator`),
   adds `HARNESS_OPERATOR_REPOS=/var/lib/harness/repos` to the `.env` lines, and shows how to
   clone:

   ```
   git clone --upload-pack='sudo -n -u harness-operator git-upload-pack' \
     -c remote.origin.uploadpack='sudo -n -u harness-operator git-upload-pack' \
     file:///var/lib/harness/repos/<name> ~/<where you keep it>
   ```

   The `file://` URL makes git use the upload-pack transport (never reading the folder itself, so
   the group is not needed for it);
   `remote.origin.uploadpack` saves the same command in the clone, so `git pull` uses it too.

The Operator gets no new rights from any of this: it is in no admin group, and every sudo rule
lets the owner run one command as the Operator, never the reverse.

## The Operator side

- The backend gets a setting, `operator_repos` (`HARNESS_OPERATOR_REPOS`), unset by
  default. When set:
  - the Operator is launched with `--add-dir <that path>`, so its file tools work there as they
    do in its working directory;
  - the system prompt gets one sentence: its own git repos live in that folder, one per
    project, local only, never pushed.
- The `operator` skill gets a short section, "Your own repos": create a repo in that folder
  only when the owner asks for a project; name it after the project; commit as work lands with
  a plain message; never add a remote; never write elsewhere outside the TeamAI checkout; the
  owner reads by cloning.
- `--add-dir` and the prompt sentence apply in both modes: in `monitor` the Operator can read
  its repos but not commit, since Bash is denied there (my call). `system_prompt` takes the
  path as a new optional parameter.
- No new Claude Code permission rules for the folder: the Operator's OS user is the boundary
  (my call).

## Docs

- `docs/guide/operator.md`, "Operator as its own OS user": the home at 700, the new folder, the
  group membership, the `git-upload-pack` sudo rule (and why not `safe.directory`), the new
  `.env` line, and how to clone and pull. Say plainly that the Operator has no sudo rights.
- Note there that a repo's content is written by the Operator: the clone runs none of its
  settings or hooks, but running its scripts or installing its dependencies in your clone runs
  that code as you.

## Left to the builder

- Test shape for the new setting (argv contains `--add-dir` only when set; the prompt sentence
  only when set), following the existing tests for `files.py`.
- Exact wording of the skill section and the guide paragraph, in the style of their pages.
- No automated test for the shell script beyond what already exists for it; the owner runs it.

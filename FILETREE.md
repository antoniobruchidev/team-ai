# Project Filetree

_Auto-maintained by `/filetree:update`. Each entry carries a content hash; mismatched hashes indicate stale summaries._

## (root)/

- `.env.example` — Template of provider API key variables plus optional public URL and device approval settings. <!--hash:97cffbb9-->
- `.gitignore` — Lists local-only files and folders kept out of git, such as data, env files and caches. <!--hash:d114f364-->
- `.mcp.json` — Project MCP config registering the eyeball tool server for Claude Code. <!--hash:bd1fb24d-->
- `CHANGELOG.md` — Plain-language release history in Keep a Changelog format, with an Unreleased section. <!--hash:eba89cdf-->
- `CLAUDE.md` — Project instructions for Claude Code: test rules, ports, changelog and session conventions. <!--hash:b96e0543-->
- `LICENSE` — GNU Affero General Public License v3 text, the project's main license. <!--hash:be3f7b28-->
- `LICENSE-ADDITIONAL-TERMS.md` — Additional license term requiring the author attribution to stay visible in the user interface. <!--hash:d1c9cb64-->
- `README.md` — Project overview with setup, run, sign-in and workflow management instructions. <!--hash:d3f0070f-->

## .claude/

- `settings.json` — Claude Code project hooks for eyeball notifications, the cloud setup script and session events. <!--hash:eb6591f7-->

## .claude/skills/

- `LICENSE-superpowers` — MIT license text for the vendored superpowers skills. <!--hash:abf03903-->
- `VENDORED.md` — Lists the skills vendored from the superpowers plugin and how to refresh them. <!--hash:97c075ba-->

## .claude/skills/brainstorming/

- `SKILL.md` — Brainstorming skill; clarifies what the user wants before building anything new. <!--hash:6ef3058e-->
- `builder-check-prompt.md` — Prompt template for a fresh subagent that lists open questions in a design document. <!--hash:136e9c1d-->
- `visual-companion.md` — Guide on when and how to use the browser-based visual brainstorming companion. <!--hash:8dca065b-->

## .claude/skills/brainstorming/scripts/

- `frame-template.html` — HTML frame template for the brainstorm visual companion page, with theme and layout. <!--hash:f540bb8a-->
- `helper.js` — Browser helper for the brainstorm companion; handles WebSocket reconnects and queued events. <!--hash:e11d2648-->
- `server.cjs` — Node server for the brainstorm companion; implements WebSocket framing and HTTP serving. <!--hash:fdc79612-->
- `start-server.sh` — Starts the brainstorm companion server and prints its connection info as JSON. <!--hash:016a8e48-->
- `stop-server.sh` — Stops a running brainstorm companion server and marks its session as stopped. <!--hash:7cacfe94-->

## .claude/skills/dispatching-parallel-agents/

- `SKILL.md` — Skill for running independent problems through parallel, isolated subagents. <!--hash:3fa091b3-->

## .claude/skills/executing-plans/

- `SKILL.md` — Skill for executing a plan inline in the current session with one final review. <!--hash:391d4d99-->

## .claude/skills/executing-plans/scripts/

- `task-done` — Script that closes an inline plan task by running its tests and logging completion. <!--hash:e5fc6a99-->
- `task-start` — Script that begins an inline plan task by extracting its brief and recording the base commit. <!--hash:fab75b55-->

## .claude/skills/eyeball/

- `SKILL.md` — Skill for handing visual or interactive changes to a human to verify in the browser. <!--hash:a1f3c9f6-->

## .claude/skills/finishing-a-development-branch/

- `SKILL.md` — Skill for choosing how to integrate a finished branch once tests pass. <!--hash:fa8aecaf-->

## .claude/skills/operator/

- `SKILL.md` — Skill for the resident Operator of a Harness canvas workflow: wakes, tools and monitor limits. <!--hash:1fbd286d-->

## .claude/skills/receiving-code-review/

- `SKILL.md` — Skill for technically evaluating code review feedback before implementing it. <!--hash:950da7b7-->

## .claude/skills/requesting-code-review/

- `SKILL.md` — Skill for dispatching a code reviewer subagent on completed work before merging. <!--hash:68d338a5-->
- `code-reviewer.md` — Prompt template for a senior code reviewer subagent checking work against its plan. <!--hash:6d358b5d-->

## .claude/skills/subagent-driven-development/

- `SKILL.md` — Skill for executing a plan with a fresh implementer subagent and reviews for each task. <!--hash:e66d362c-->
- `implementer-prompt.md` — Prompt template for dispatching a subagent to implement one plan task. <!--hash:5c8ecd61-->
- `re-review-prompt.md` — Prompt template for re-reviewing a task's fix round against earlier findings. <!--hash:d49c1825-->
- `task-reviewer-prompt.md` — Prompt template for a reviewer subagent checking one task's spec compliance and code quality. <!--hash:5c619bc5-->

## .claude/skills/subagent-driven-development/scripts/

- `review-package` — Script that builds a review package with commit list, stat summary and net diff for a range. <!--hash:fa7625f0-->
- `sdd-workspace` — Resolves and creates the per-plan working directory for briefs, reports, review packages and the progress ledger. <!--hash:b4661eb6-->
- `task-brief` — Extracts one task's full text from a plan into a brief file for an implementer. <!--hash:b49fc546-->

## .claude/skills/super-operator/

- `SKILL.md` — Skill for the owner's super-operator: what it may inspect, its tools and forbidden actions. <!--hash:e75ba650-->

## .claude/skills/systematic-debugging/

- `CREATION-LOG.md` — Creation log for the systematic debugging skill, recording how its material was extracted. <!--hash:9aa03092-->
- `SKILL.md` — Skill requiring root-cause investigation before any bug fix is proposed. <!--hash:0774acb3-->
- `condition-based-waiting-example.ts` — Example TypeScript helpers that wait for a condition instead of using fixed test timeouts. <!--hash:703a06b6-->
- `condition-based-waiting.md` — Guide to replacing arbitrary sleeps in tests with condition-based waiting. <!--hash:70994f77-->
- `defense-in-depth.md` — Guide to validating data at every layer so an invalid-data bug becomes structurally impossible. <!--hash:e2483354-->
- `find-polluter.sh` — Bisection script that finds which test creates unwanted files or shared state. <!--hash:985f5d08-->
- `root-cause-tracing.md` — Guide to tracing a bug backward through the call chain to its original trigger. <!--hash:0e72e8f9-->
- `test-academic.md` — Quiz prompt checking that the debugging skill is read and recalled correctly. <!--hash:23a6ed7a-->
- `test-pressure-1.md` — Pressure scenario testing whether debugging discipline holds during an emergency production fix. <!--hash:8d13b467-->
- `test-pressure-2.md` — Pressure scenario testing debugging discipline under exhaustion and sunk cost. <!--hash:2d2315ec-->
- `test-pressure-3.md` — Pressure scenario testing debugging discipline under senior-engineer authority. <!--hash:89734b86-->

## .claude/skills/test-driven-development/

- `SKILL.md` — Skill requiring a failing test before writing code for any feature, bugfix or refactor. <!--hash:46838cc9-->
- `writing-good-tests.md` — Reference on writing tests that name the break they catch and exercise real code. <!--hash:c39b7376-->

## .claude/skills/using-git-worktrees/

- `SKILL.md` — Skill for setting up an isolated git worktree before feature work or plan execution. <!--hash:1381dacb-->

## .claude/skills/using-superpowers/

- `SKILL.md` — Entry skill requiring relevant skills to be invoked before any response or action. <!--hash:d8ed5975-->

## .claude/skills/using-superpowers/references/

- `antigravity-tools.md` — Tool mapping from skill actions to Antigravity CLI tools. <!--hash:2e1eac90-->
- `claude-code-tools.md` — Claude Code notes on running subagent-driven plans through a nested orchestrator subagent. <!--hash:be2e464c-->
- `codex-tools.md` — Tool mapping and setup notes for running the skills on Codex multi-agent. <!--hash:e4488fb2-->
- `gemini-tools.md` — Tool mapping from skill actions to Gemini CLI tools. <!--hash:d4c01efb-->
- `hermes-tools.md` — Tool mapping from skill actions to Hermes Agent tools. <!--hash:0f1fa57b-->
- `muse-tools.md` — Tool mapping from skill actions to Muse tools. <!--hash:a87d6d83-->
- `pi-tools.md` — Tool mapping from skill actions to Pi tools, with notes on optional subagent and task-list support. <!--hash:0c1f2171-->

## .claude/skills/verification-before-completion/

- `SKILL.md` — Skill requiring fresh verification evidence before claiming work is complete or passing. <!--hash:7d45333c-->

## .claude/skills/writing-plans/

- `SKILL.md` — Skill for writing bite-sized, fully specified implementation plans saved under docs/superpowers/plans. <!--hash:1be64991-->

## .devcontainer/

- `devcontainer.json` — Dev container definition with Python, Node and SSH features, forwarding ports 7440 and 7441. <!--hash:f43e523a-->

## .github/

- `CODEOWNERS` — Assigns review ownership of the .github directory to the owner account. <!--hash:c413de88-->

## .github/actions/test-python/

- `action.yml` — GitHub action that gives the Mac tests a Python 3.13 of their own, apart from the installer's. <!--hash:3d84e7d9-->

## .github/workflows/

- `claude-build.yml` — Manual GitHub Actions workflow that runs a Claude plan build as a fallback to the backend. <!--hash:23744c23-->
- `claude.yml` — GitHub Actions workflow that runs Claude Code on a ticket issue opened by the backend. <!--hash:80c472a0-->
- `macos-installer.yml` — GitHub workflow that builds a release and installs, upgrades and uninstalls TeamAI for real on three Mac types. <!--hash:54bb673d-->
- `macos-operator.yml` — GitHub workflow that sets up, attacks and removes the Operator's user on real Macs (15 on Apple and Intel chips, 26 and 27). <!--hash:e75775ae-->
- `macos-probe.yml` — GitHub workflow that checks on three real Mac types what TeamAI needs from macOS, starts the backend and attacks the sandbox. <!--hash:feff8d0c-->

## backend/

- `pyproject.toml` — Python project metadata, runtime dependencies and pytest settings for the backend. <!--hash:048a73ed-->
- `requirements.lock` — The libraries of TeamAI's Python environment, pinned with hashes, which the installer installs. <!--hash:79615622-->

## backend/app/

- `__init__.py` — Empty package marker for the backend app package. <!--hash:e69de29b-->
- `aio.py` — end_tasks: how a connection handler cancels and waits for its child tasks without losing its own cancellation <!--hash:2b6d3fcf-->
- `browser_sessions.py` — The browsers signed in: a cookie and a page key each, kept as hashes, with an end for a device, the phones or all. <!--hash:6a89e1b2-->
- `config.py` — Application settings read from HARNESS_ environment variables and the local .env file: paths, origins, ports and flags. <!--hash:da58e7d6-->
- `devices.py` — Tracks browser devices that sign in as owner, with pending, allowed or denied state and pair codes for phone linking. <!--hash:e22caffd-->
- `hooks_common.py` — Shared webhook receiver code: capped body reads, strict JSON parsing, signature checks and replay memory. <!--hash:991c399a-->
- `hostprep.py` — Root bash text that prepares a machine for the package sandbox (cgroup delegation and AppArmor), shared with the deployer's setup script. <!--hash:b311b122-->
- `main.py` — FastAPI application entry point that wires the routers, stores, phone notifier and background services together. <!--hash:9e0ac40a-->
- `nolinks.py` — The one way the backend reaches a Storage folder: opened once with no link followed, then used through the open folder. <!--hash:a3217fc3-->
- `posting.py` — Builds and sends signed webhook posts to owner-set destinations, with retries and a deterministic post id. <!--hash:b23f5285-->
- `raster.py` — Opens an image that a run, a workflow or an upload made, only as one of the usual picture formats. <!--hash:f6c244c9-->
- `templating.py` — Renders node text templates in a sandboxed Jinja2 environment and turns template errors into node errors. <!--hash:4da2d13c-->
- `tokens.py` — Creates, checks and revokes the access tokens for the owner, the phone, Operators, the super-operator and box agents. <!--hash:76799a6e-->
- `webhooks.py` — Webhook signing function and the size, timestamp and log limits shared by webhook intake and posting. <!--hash:b7c3898b-->

## backend/app/agents/

- `__init__.py` — Empty package marker for the backend agents package. <!--hash:e69de29b-->
- `definitions.py` — Writes each box agent and agent step as a Claude Code subagent file with its harness tools. <!--hash:789357e7-->
- `macacl.py` — Shares a folder between the owner and the Operator on macOS, through inheritable access entries instead of POSIX default ACLs. <!--hash:adfde393-->
- `profiles.py` — Defines agent profiles: allowed actions and built-in Claude tools, with name validation. <!--hash:51eeacd2-->
- `wakes.py` — Decides when box and agent-step events wake the workflow's Operator, with rate limiting. <!--hash:0f9592fb-->

## backend/app/api/

- `__init__.py` — Empty package marker for the backend API package. <!--hash:e69de29b-->
- `agent.py` — Box agent API that lets a box token reach its own box's workflow data and allowed actions. <!--hash:0dc5361e-->
- `agent_profiles.py` — HTTP routes to list, save and delete agent profiles; writes are owner-only. <!--hash:bf79dc6d-->
- `agent_steps.py` — Agent step API that lets a step token read its instructions and inputs for its own step. <!--hash:7b810402-->
- `boxes.py` — Group and ungroup endpoints that edit a saved workflow's nodes into or out of a box. <!--hash:5e020539-->
- `build.py` — Owner-only routes to read, set and forget the build routine's identifier and token. <!--hash:cb2354e1-->
- `canvas_gestures.py` — Voice gesture command broker that hands start or stop commands to one desktop canvas tab. <!--hash:cceb71af-->
- `codespaces.py` — Owner-only Codespaces routes: the optional GitHub token, and the notice about the deleted Claude token. <!--hash:eaadcf77-->
- `deployer.py` — Deployer API for servers and the owner's deploy, update, push, remove and stop actions. <!--hash:d37bfa11-->
- `destinations.py` — Owner-only API that lists and manages named deploy destinations, checking their names and URLs. <!--hash:e7d8cb6a-->
- `devices.py` — Settings Devices API to allow, deny, rename and forget network devices and mint pairing codes. <!--hash:e52467b2-->
- `github.py` — Owner-only GitHub settings API to store the token and choose the default auth method. <!--hash:f6add2d9-->
- `handed.py` — API that serves files the Operator handed to the owner, with safe content types. <!--hash:a154243a-->
- `hooks.py` — Webhook receiver that starts a workflow run from a signed POST to its named hook. <!--hash:6eea49e0-->
- `identity.py` — Authentication core: principals, owner and device cookies, and access checks for routes and sockets. <!--hash:b327a8c9-->
- `library.py` — Library API for node versions and proposals, showing each Operator only its own proposals. <!--hash:db2edca9-->
- `limits.py` — Workflow spend limit API that validates budget and ceiling amounts and their order. <!--hash:771c6716-->
- `login.py` — Sign-in and device cookie routes, the app's Bearer pairing route (POST /api/login/pair), and masking tokens in logged URLs. <!--hash:fdb35875-->
- `models.py` — Read-only API listing model providers and models with their media and prices. <!--hash:0c2dd5b9-->
- `nodes.py` — API listing node types and computing a node's input and output ports from its config. <!--hash:7b53dee4-->
- `operator.py` — Operator API for mode, wakes, Telegram pairing and live Operator streams. <!--hash:c707c6c4-->
- `package_health.py` — Receives signed failure and heartbeat posts from deployed packages. <!--hash:cc5dcf03-->
- `packages.py` — Package API for building packages and creating, listing and deleting deployed package instances. <!--hash:16c50037-->
- `proposals.py` — Approval API for pending proposals covering code, nodes, deploys, limits and other changes. <!--hash:66e87b2b-->
- `push.py` — Owner-only routes that store and remove Expo push tokens and switch a workflow's phone notifications on or off. <!--hash:9a69c949-->
- `runs.py` — Run API that starts, inspects, feeds inputs to and controls workflow runs. <!--hash:19d7cfff-->
- `secrets.py` — Owner-only secrets API that lists secret names and writes values, never returning them. <!--hash:ef9e26c1-->
- `settings_models.py` — Owner-only Settings API for model providers, model prices and their key files. <!--hash:8df377bd-->
- `settings_services.py` — Owner-only Settings API for paid services, their prices, keys and sites. <!--hash:2ae5bcd9-->
- `shell.py` — Shell handoff API and socket where the owner runs, cancels or closes commands the Operator hands over. <!--hash:28762524-->
- `shell_lock.py` — Shell lock API where a remote device unlocks, locks and checks its shell unlock state. <!--hash:5af0d4f0-->
- `storage.py` — HTTP routes for Storage node files: list, upload, download and delete, plus cleanup of folders no workflow owns. <!--hash:ce8e7fb7-->
- `superop.py` — Routes for the super-operator: owner start, stop, watch, text and menu keys, its own agent API, and its channel messages. <!--hash:b9159bca-->
- `telegram.py` — Owner-only routes to read, set and remove the Telegram bot token configuration. <!--hash:d693da85-->
- `tests.py` — Routes that submit workflow tests, list tests waiting for the owner, and approve or reject them. <!--hash:cc098bd3-->
- `thumbs.py` — Builds and caches small JPEG previews of stored files from images, video frames or drawn icons. <!--hash:e942a174-->
- `tickets.py` — Routes for plan tickets: create, review, approve, send, build and dismiss, through to Claude Code sessions. <!--hash:64172355-->
- `transcript.py` — The phone side of a conversation socket: first page, live entries, older pages and step details, with an optional access check; the Operator route <!--hash:3fd1b514-->
- `tv.py` — TV cast API: issue and revoke the short-lived TV tokens, the TV's own token renewal, the TV-token read routes, the Operator's TV camera and casting routes, and the `/ws/tv` live feed of one workflow. <!--hash:7e24bbb1-->
- `voice.py` — Routes that transcribe a clip (POST /api/voice/transcribe), send voice or reviewed text (operator/text) to a running Operator, and send key presses. <!--hash:2dae7a47-->
- `waits.py` — Route that lists the nodes of a workflow's live runs waiting for the owner, for the phone. <!--hash:04cfa5af-->
- `webhooks.py` — Owner routes that create, enable and list webhooks, each bound to a workflow and given a secret. <!--hash:d6f61bbc-->
- `workflows.py` — Routes that create, rename, validate and read workflows, including checks on storage held by containers. <!--hash:6afdd81d-->
- `ws.py` — WebSocket that streams a run's events to a client, answers pings, and limits operators to their own runs. <!--hash:928f9966-->

## backend/app/build/

- `__init__.py` — Empty package marker for the build module; holds no code. <!--hash:e69de29b-->
- `launch.py` — Decides how an approved plan ticket becomes a cloud Claude Code session, and names its design and plan paths. <!--hash:840d9715-->
- `routine.py` — Client that fires a claude.ai Routine over HTTP to start a cloud build session, with stored routine credentials. <!--hash:c805ef2e-->

## backend/app/codespaces/

- `__init__.py` — Empty package marker for the codespaces module; holds no code. <!--hash:e69de29b-->
- `lifecycle.py` — Decides which TeamAI Codespaces may stay alive and runs the periodic loop that deletes the rest. <!--hash:6e9eebcd-->
- `old_token.py` — Deletes the Claude token that TeamAI 0.4.0 or older saved, and keeps the mark for the one-time notice. <!--hash:83195fb8-->
- `preview.py` — Previews a plan ticket's pull request on a Codespace: tests its branch, then serves TeamAI there for review. <!--hash:c6d113ec-->
- `service.py` — Creates, runs commands in, keeps awake and deletes the GitHub Codespaces TeamAI uses. <!--hash:ca248df7-->

## backend/app/deployer/

- `__init__.py` — Empty package marker for the deployer module; holds no code. <!--hash:e69de29b-->
- `entries.py` — Describes a deploy server's services and named read-only folders, validating their addresses and paths. <!--hash:c6dba075-->
- `folders.py` — Keeps local snapshots of a deploy server's folders for canvas runs, fetching again only when they change. <!--hash:edc413b3-->
- `inputs.py` — Checks what a deploy needs before the owner is asked: keys, destinations, port, instance and approval text. <!--hash:4d3dc792-->
- `listener.py` — Separate internet-facing HTTP listener that serves only signed hook and package health posts, under connection limits. <!--hash:71bcc419-->
- `ops.py` — Runs deploy, update, rollback, settings, stop, start and remove operations on a server under a per-server lock. <!--hash:52b7343c-->
- `package_settings.py` — Builds the settings.json a deployed package reads: listen addresses, TeamAI link, agents, services and folders, never key values. <!--hash:53b4be65-->
- `proposals.py` — Turns deploy, update, settings and remove requests into owner-approved proposals before the Deployer runs them. <!--hash:961b3a52-->
- `servers.py` — Registry and setup wizard for deploy servers: scan, host-key confirmation, connection tests and transport for connected ones. <!--hash:a86ef2ef-->
- `settings.py` — Stores the Deployer's own settings, whether the package listener is on and its port, and per-deployment webhook secrets. <!--hash:687d4656-->
- `setup.py` — Generates the root setup script a deploy host runs once to create the team-ai user and install the deploy command. <!--hash:c524e99f-->
- `transport.py` — SSH and local-sudo transport that runs the deploy command's verbs with pinned host keys and no shell. <!--hash:33f03750-->

## backend/app/deployer/remote/

- `teamai_deploy.py` — Root-installed host helper that is the only command TeamAI may run on a deploy host, limited to fixed verbs. <!--hash:ef1c8068-->

## backend/app/engine/

- `__init__.py` — Empty package marker for the engine module; holds no code. <!--hash:e69de29b-->
- `boxes.py` — Unpacks group and master boxes into inner nodes before a run, skipping steps whose required inputs are unwired. <!--hash:cc7849f3-->
- `codegate.py` — Gates Operator-written code so it runs only once its exact text is approved by hash. <!--hash:92511823-->
- `codetext.py` — The text of a node's code that is approved and hashed, marked when two kinds of code could read the same. <!--hash:11e0525a-->
- `events.py` — Defines the run event types and the RunEvent record that is stored and streamed for each run. <!--hash:c2324db6-->
- `graph.py` — Workflow graph models for nodes, edges, positions and box agents, with validation and slug helpers. <!--hash:78a245cd-->
- `limits.py` — Watches each live run's cost against its budget and ceiling, sending owner heads-ups and stopping runs at the ceiling. <!--hash:a64358d1-->
- `paid.py` — Lists the canvas nodes in a workflow that can cost money, including token-priced models and non-local services. <!--hash:49113953-->
- `runner.py` — Runs workflow executions in the background, persists and fans out their events, and carries node tool calls. <!--hash:329a7ce0-->
- `scheduler.py` — Event-driven dataflow scheduler that fires nodes when their inputs are ready and wakes the Operator on its inputs. <!--hash:018bd229-->
- `wiring.py` — Maps a code node's Storage wiring to mounts, refusing storage that holds container data and runs short of disk. <!--hash:0385adb9-->

## backend/app/github/

- `__init__.py` — Empty package marker for the GitHub module; holds no code. <!--hash:e69de29b-->
- `service.py` — The owner's GitHub access: one token, the origin repository, and the REST calls that tickets need. <!--hash:c0008c2e-->
- `watch.py` — Polls GitHub for the pull request of each sent ticket and marks tickets merged or closed unmerged. <!--hash:7ddb8469-->

## backend/app/installer/

- `__init__.py` — Package marker for TeamAI's installer and the teamai command. <!--hash:81167bef-->
- `__main__.py` — Runs the installer's commands as `python -m app.installer`, never as root. <!--hash:54a9445c-->
- `cli.py` — The teamai command (install, setup, open, status, uninstall), the installer's steps in their order, and the end of an upgrade. <!--hash:ac0da702-->
- `mac.py` — What the installer does its own way on a Mac: launchd service, own Python, users, writing to the disk, Tailscale's app and the system's tools. <!--hash:49b8397f-->
- `mac_agent.py` — What launchd starts on a Mac: becomes TeamAI, with a child that keeps its log private and small. <!--hash:2fd111a0-->
- `merge.py` — Carries the person's settings into a new version, or keeps them while none is installed: their changed models, providers and services win, the rest is as shipped. <!--hash:ac19ad28-->
- `pack.py` — Copies the Operator's files into a tar on a Mac, as the Operator's user, with hard links as files and without sign-ins. <!--hash:534dec75-->
- `phone.py` — The end of the installer: the terminal password, pairing a phone with a QR code, opening the browser signed in through a private file, and the summary. <!--hash:c40b0ec6-->
- `service.py` — TeamAI's private files, sandbox permissions, background service (systemd, or launchd through mac.py), health check, owner API calls and the teamai command file. <!--hash:dfd7e17f-->
- `state.py` — Where TeamAI's files are, the installer's record of what it did, and .env reading and writing. <!--hash:18a4d24e-->
- `subscription.py` — Gets Claude Code and Codex, sets up the Operator's own user with them, signs it in and tests Codex's sandbox. <!--hash:2eb990b5-->
- `system.py` — Runs the installer's commands, asks before sudo, asks questions, writes the masked log and holds the lock. <!--hash:b74cc534-->
- `uninstall.py` — Removes TeamAI with one agreed list of sudo commands, archives the Operator's files and the settings, moves aside what it has no copy of, deletes the data only on request, and puts what it saved back at the next install. <!--hash:e716e810-->
- `unpack.py` — A program of its own that puts one part of an Operator archive back as whole repos, work folders or conversations, through no link and with no extra rights. <!--hash:6a2fc87d-->
- `upgrade.py` — Switches to a new version with a backup and a journal, goes back when it fails, and recovers an interrupted upgrade. <!--hash:fc2770f2-->
- `voice.py` — The installer's voice step: finds or installs the transcribe service, gets its token and tests it with a recording. <!--hash:8e932d88-->
- `vpn.py` — The installer's phone step: gets and signs in Tailscale, serves TeamAI inside the tailnet (never Funnel) and writes its address. <!--hash:26f6847e-->

## backend/app/installer/assets/

- `voice-test.ogg` — About a minute of made-up English spoken by a computer (espeak-ng), the installer's test recording for the voice service. <!--hash:286160e4-->

## backend/app/library/

- `__init__.py` — Empty package marker for the library module; holds no code. <!--hash:e69de29b-->
- `check_worker.py` — Isolated subprocess that judges a test's regex and schema checks so runaway patterns cannot freeze TeamAI. <!--hash:0d2ce718-->
- `envs.py` — Builds and caches one virtualenv per set of pinned library packages, installing them through a sandboxed pip. <!--hash:f677b5a8-->
- `inside_changes.py` — Lists the changes a master proposal makes inside a box, one line each, so the owner sees every change. <!--hash:e80cfe49-->
- `node.py` — Builds library node types from approved versions, running them in the sandbox with their secrets and services. <!--hash:24197abc-->
- `node_tests.py` — Node test definitions and checks: what the Operator runs a node on, the outputs it expects, and how they are matched. <!--hash:adbb3f0b-->
- `proposals.py` — Operator proposals for new node code or library nodes, held until the owner approves or refuses them. <!--hash:8eb30702-->
- `registry_index.py` — Index of library node families and variants, with the names and sorting used to show them. <!--hash:3ac801f6-->
- `spec.py` — Models for library node and master specs: ports, config schema, secrets, services and draft naming. <!--hash:ff5da5ce-->
- `store.py` — On-disk store of library node versions, numbered and never rewritten, with deleted numbers never reused. <!--hash:60b28633-->
- `test_storage.py` — Gives a node test its Storage mounts: read-only real folders the Operator names, scratch folders otherwise. <!--hash:8658bbce-->
- `tester.py` — Runs node tests as one-node runs, queues them for owner approval and records their pass or fail results. <!--hash:6b4e779a-->

## backend/app/nodes/

- `__init__.py` — Empty package marker for the nodes module; holds no code. <!--hash:e69de29b-->
- `base.py` — Base types for node implementations: ports, storage mounts, cost quotes and the NodeType contract. <!--hash:6539dfae-->
- `expressions.py` — Safe expression evaluator for condition, loop and guard nodes, parsed from the syntax tree rather than run with eval. <!--hash:7b6c1e0e-->
- `group.py` — Group node type: an unpublished box whose inner graph is unpacked into its nodes before each run. <!--hash:67bb703b-->
- `registry.py` — Registry of node types by name, refusing duplicates and reporting each type's ports and whether it spends money. <!--hash:da56f595-->
- `subprocess_runner.py` — Runs node code in a sandboxed subprocess with a host proxy, storage mounts, output capture and a forwarder for loopback. <!--hash:abc8ffee-->

## backend/app/nodes/builtin/

- `__init__.py` — Registers the built-in node classes, and the group node, into the node registry. <!--hash:ebafed8f-->
- `agent_step.py` — Agent step node: sends instructions and inputs to an Operator subagent and checks its text or JSON answer. <!--hash:8ff1dadd-->
- `app_service.py` — App node: runs an installed program in the sandbox as a long-lived service and exposes its approved ports. <!--hash:b43209ba-->
- `codespace.py` — Codespace node: runs commands in a throwaway GitHub Codespace, returns the result and deletes the Codespace. <!--hash:b01f656c-->
- `condition.py` — Condition node: routes its input to a true or false output by evaluating an expression. <!--hash:70f5bdf1-->
- `display.py` — Display node: shows markdown, clips or sandboxed HTML to the owner in a canvas window, optionally waiting for a button. <!--hash:ebfb6a03-->
- `docker_service.py` — Docker node: runs a pinned container under rootless Podman as a long-lived service with published ports and volumes. <!--hash:f28feb54-->
- `goal.py` — Goal node: defines the run's objective, success criteria and context for the nodes that read them. <!--hash:78ef83c0-->
- `guard.py` — Guard node: stops the run when an owner-set rule trips, records the reason and wakes the Operator. <!--hash:245af980-->
- `human_input.py` — Human input node: pauses the run and waits for a person to supply a text, JSON or boolean value. <!--hash:1bdb50cf-->
- `image_edit.py` — Image edit node: makes one approved paid still edit from a frame, guided by a text instruction. <!--hash:d8887cba-->
- `llm_call.py` — LLM call node: calls a language model with a templated prompt, optionally with tools, and streams its reply. <!--hash:271d72c8-->
- `loop.py` — Loop node: retries its input until an expression holds or the maximum iteration count is reached. <!--hash:9f32956e-->
- `operator.py` — Operator node: declares its wake ports, inputs, outputs and escalation timing for the workflow's Operator agent. <!--hash:9db9fe51-->
- `picker.py` — Picker node: lets the owner click one of a list of choices and emits that choice's original value. <!--hash:8dbb3f9b-->
- `python_code.py` — Python node: runs owner-approved Python in a sandbox, with its declared inputs, outputs and optional Storage folders. <!--hash:104e6f48-->
- `service_common.py` — Shared helpers for the App and Docker service nodes: reading service output, readiness probing and exposed-port checks. <!--hash:33bae693-->
- `storage.py` — Storage node: a folder sandboxed code can read or read and write, as a managed, local folder or deploy-server folder. <!--hash:eb875ddf-->
- `text.py` — Text node: emits static text, with goal values filled in from the run's goal. <!--hash:f1ffd7b0-->
- `unhost.py` — Unhost node: deletes a hosted video clip when the owner's Display action matches the keep label. <!--hash:b5dc95cb-->
- `video_render.py` — Video render node: makes one owner-approved paid clip through Seedance or Wan and downloads the result. <!--hash:430b8e6f-->
- `webhook_input.py` — Webhook input node: outputs the body of the webhook post that started the run, or a sample body otherwise. <!--hash:924be472-->
- `webhook_post.py` — Webhook post node: sends its input, signed, to a configured webhook destination and outputs the reply. <!--hash:7e9637d9-->

## backend/app/operator/

- `__init__.py` — Empty package marker for the operator module; holds no code. <!--hash:e69de29b-->
- `escalation.py` — Pages the owner over the harness Telegram bot on a growing schedule until they acknowledge or decide, persisted across restarts. <!--hash:2c968196-->
- `files.py` — Builds the files and argv the Operator is launched with: its prompt, permission rules, memory folder and MCP config. <!--hash:ec244884-->
- `handed.py` — Per-workflow store of files the Operator hands the owner, kept as a capped set of readable copies. <!--hash:8b7a4ee7-->
- `launcher.py` — Spawns the Operator's Claude process under a PTY as its own OS user through sudo, with I/O and signal handling. <!--hash:8d57e2fc-->
- `macproc.py` — Process owner, parent, start time and name on macOS, read from the kernel because there is no /proc. <!--hash:1e7dfe90-->
- `mcp_server.py` — Harness MCP server giving the Operator session its tools (including TV camera tools while casting) and wake channel over JSON-RPC. <!--hash:bdbf7121-->
- `replies.py` — Keeps each Operator turn's final reply and decides which replies notify the owner on the page and Telegram. <!--hash:756660b9-->
- `reply_hook.py` — Claude Code Stop hook that posts the final reply of an Operator or of Super to the backend without ever failing the session. <!--hash:b9c4f8e8-->
- `routing.py` — Routes the owner's inbound Telegram messages to a workflow and wakes its Operator, replying when no target exists. <!--hash:51b97b9e-->
- `service.py` — Starts, stops and reports the one resident Operator session per workflow, with terminal fan-out and leftover cleanup. <!--hash:8dbb7cd5-->
- `telegram.py` — Transport client for the harness Telegram bot that pages the owner, handling pairing, polling and sends. <!--hash:b059d4a0-->
- `wake.py` — Persisted queue of wake events for each Operator, formatting their messages and delivering them over the channel. <!--hash:a9213ac2-->
- `wake_feed.py` — Shared replay and delivery bookkeeping for Operator wake feeds, whether pulled or pushed to the agent. <!--hash:c85260d9-->

## backend/app/operator/agents/

- `__init__.py` — Selects the Operator agent (Claude Code, Codex or OpenCode) by the name stored for the workflow. <!--hash:cad4f16b-->
- `base.py` — Interface every Operator agent implements: its launch context, launched process, and how wakes and text reach it. <!--hash:7dfda318-->
- `claude_code.py` — Claude Code as the Operator: runs the CLI in a terminal, pulls wakes through its MCP channel and pastes text safely. <!--hash:12b81e69-->
- `codex.py` — Codex as the Operator: starts a background app-server and an attached terminal pane under the Operator's OS user. <!--hash:be25758e-->
- `codex_client.py` — JSON-RPC WebSocket client for the Codex app-server, classifying usage-limit and stale-turn errors. <!--hash:78e29d47-->
- `codex_config.py` — Builds the Codex config overrides for each Operator mode and pins the supported Codex version. <!--hash:8d5040d8-->
- `opencode.py` — OpenCode as the Operator: a background HTTP server holding the session, a terminal pane attached to it, and its conversation read for the phone. <!--hash:5de47716-->
- `opencode_client.py` — Small HTTP client for the OpenCode server API, raising errors that carry the HTTP status. <!--hash:68200aa2-->
- `opencode_config.py` — Writes the JSON config an OpenCode Operator starts with, keeping real provider keys out of it. <!--hash:df47fcff-->
- `server_proc.py` — Process helpers for background-server agents: free ports, process trees under sudo, leftover cleanup and the stop sequence. <!--hash:e80e099b-->

## backend/app/operator/proxy/

- `__init__.py` — Empty package marker for the Operator key proxy. <!--hash:e69de29b-->
- `credentials.py` — Interface the Operator key proxy uses to get a provider's real authentication header. <!--hash:dc09bdfa-->
- `grants.py` — Per-Start grants that map each Operator proxy token to its allowed provider, model, prices and spend. <!--hash:c292c3f6-->
- `server.py` — Loopback proxy that holds the real provider keys and forwards the Operator's calls within its grant and spend cap. <!--hash:e17d240f-->
- `usage.py` — Reads token usage from provider responses and streamed events, for the Operator proxy's cost accounting. <!--hash:838151f7-->

## backend/app/package/

- `__init__.py` — Docstring-only marker for the headless engine a deployed package runs on its server. <!--hash:fa749558-->
- `__main__.py` — Command-line entry for a deployed package: serves it, or lists and reads its runs. <!--hash:49425e55-->
- `agent_loop.py` — Tool-calling model loop for package agents, retrying transient provider errors and returning tool failures to the model. <!--hash:80adaeee-->
- `agent_tools.py` — Tools a package agent receives from its profile: a public-only web fetch and a size-capped scratch folder. <!--hash:fcd7931e-->
- `boxes.py` — Lets an agent inspect a failed box node in a package and report a summary, without stopping the run. <!--hash:5bf90dc7-->
- `engine.py` — Headless engine that runs a package's frozen workflow on a server, with no canvas, Operator or workflow store. <!--hash:478b09d2-->
- `home.py` — Validated settings model and file layout for a package's home on its server, including secrets and data folders. <!--hash:3ba169af-->
- `jobs.py` — Persisted job queue for a package's accepted webhook posts, run by a bounded number of workers and resumed after restarts. <!--hash:1c0edce6-->
- `outbox.py` — Durable outbox that queues a package's webhook posts, failure reports and heartbeats in its database and sends them with backoff. <!--hash:b84ae016-->
- `server.py` — Webhook server of a deployed package: signed job intake on hook routes and a health endpoint, bound to configured addresses. <!--hash:50aa600e-->
- `steps.py` — Answers a package's waiting agent steps through the model API and manages each run's scratch folders. <!--hash:0fde968f-->

## backend/app/packager/

- `__init__.py` — Empty package marker for the packager, which builds deployable workflow packages. <!--hash:e69de29b-->
- `build.py` — Builds a versioned package archive of one workflow, frozen with its dependencies, catalog subset and manifest, without secret values. <!--hash:4487d444-->
- `check.py` — Lists the reasons a workflow cannot be packaged, such as nodes needing a person or the owner's machine, or unapproved code. <!--hash:aba5353a-->
- `health.py` — TeamAI-side receiver of deployed package health posts that tracks instances, heartbeats and silences and raises incidents. <!--hash:5b145509-->
- `trim.py` — Drops display nodes with no outgoing wires from a workflow copy before packaging, since a server cannot show them. <!--hash:f3ee163f-->
- `unit.py` — Template for the systemd user unit that runs a package's serve command on its server. <!--hash:3e311341-->

## backend/app/pods/

- `__init__.py` — Empty package marker for the pods module that manages rented GPU pods. <!--hash:e69de29b-->
- `manager.py` — Starts, stops and tracks RunPod pods for workflow nodes, recording costs and cleaning up pods left behind by a crash. <!--hash:d7e2fa67-->
- `runpod.py` — Async RunPod REST client used by the pod manager to create, read, terminate and list pods and templates. <!--hash:b503782a-->

## backend/app/providers/

- `__init__.py` — Empty package marker for the model provider layer. <!--hash:e69de29b-->
- `anthropic_provider.py` — Anthropic model provider that streams replies and tool calls, handles paused server tools and reports token usage. <!--hash:442f3e6a-->
- `base.py` — Shared request, message, usage and event types that every model provider implements. <!--hash:6449b91f-->
- `catalog.py` — Loads the shared and local model catalogs, with their providers, models and prices, and computes call costs. <!--hash:1e65b281-->
- `catalog_store.py` — Reads and atomically writes the model catalog files, refusing stale saves and swapping the live catalog on reload. <!--hash:c554affa-->
- `fake.py` — Scripted fake model provider used in tests and for slow demo runs. <!--hash:f907d09b-->
- `hosts.py` — Decides whether a provider URL points at this machine or a private network. <!--hash:dff35300-->
- `keys.py` — Resolves provider API keys from saved settings, the env file or the process environment, and builds auth headers. <!--hash:ac6cf4f2-->
- `openai_compat.py` — Provider for OpenAI-compatible chat endpoints that streams text, tool calls and token usage. <!--hash:07ded5ca-->
- `registry.py` — Builds and caches the provider instance for a catalog entry, rebuilding it when its kind, URL or key changes. <!--hash:0bf48d00-->

## backend/app/push/

- `__init__.py` — Package for sending push notifications to the owner's phone. <!--hash:e69de29b-->
- `expo.py` — Client for Expo's push service: posts messages in chunks of 100 and returns the tickets. <!--hash:52977bae-->
- `notifier.py` — Sends a push when a node waits for the owner, and composes run hooks so one failing doesn't skip the next. <!--hash:f5b12285-->

## backend/app/render/

- `__init__.py` — Empty package marker for the render module that hosts generated frames and clips. <!--hash:e69de29b-->
- `hosting.py` — Copies rendered images and clips into a public folder under content-based names and sweeps expired files. <!--hash:57162ded-->
- `ledger.py` — Filesystem ledger of video render runs, holding each run's spec, result and attempt archive without following links. <!--hash:aab8d5c6-->
- `providers.py` — Clients for the paid video providers Seedance and Wan, with money-safety rules that never retry a submitted job. <!--hash:51fed3e9-->

## backend/app/sandbox/

- `__init__.py` — Entry point for the sandbox that runs workflow code: starts the Linux or the Mac one and holds the current sandbox. <!--hash:9aaee33d-->
- `command.py` — Builds the command line for one sandboxed run, including limits, network rules and the home-network block. <!--hash:099ebaa2-->
- `core.py` — Shared sandbox types and limits, mounts, the spawn interface and the environment interpreter check. <!--hash:e64fc17f-->
- `hostproxy.py` — HTTPS CONNECT proxy that lets node tests reach only allowed public sites and refuses private or local addresses. <!--hash:97a82304-->
- `interpreter.py` — Shared check of which Python may run in a sandbox and the folders it needs, plus the helper-command runner. <!--hash:13dd9d91-->
- `localrelay.py` — Unix-socket relay that pipes a sandboxed run's connections to the configured local service addresses and nothing else. <!--hash:f08eb43f-->
- `macnet.py` — Reads a Mac's own addresses and networks from ifconfig and holds an App's port on every address but loopback. <!--hash:822c666f-->
- `macos.py` — MacSandbox: runs each workload under a Seatbelt profile with a guard, a watcher, a network proxy and start checks. <!--hash:47f360e5-->
- `macprocs.py` — macOS process calls that find, measure and kill a run's processes, scratch cleanup, and the guard for a dead backend. <!--hash:f3abc533-->
- `macprofile.py` — Builds the Seatbelt profile and sandbox-exec command line of one sandboxed run on a Mac. <!--hash:e7eddb40-->
- `macwatch.py` — Watcher thread that enforces the Mac sandbox's memory, process, CPU, scratch and time limits. <!--hash:ab2d5c8e-->
- `netproxy.py` — Filtering HTTP proxy that is the only way out of a Mac sandbox with network, judging every address itself. <!--hash:3021fad9-->
- `paths.py` — Rules for which folders a Storage node may point at, the managed folder path, and opening a path with no link on the way. <!--hash:fe0f25aa-->
- `systemd.py` — Runs each sandboxed workload as a transient systemd user service in a shared slice, with memory and time limits. <!--hash:c5fb44a8-->

## backend/app/services/

- `__init__.py` — Empty package marker for the services module that holds the catalog of paid and local services. <!--hash:e69de29b-->
- `catalog.py` — Models and loads the catalog of providers and services with their prices, keys, sites and GPU settings. <!--hash:005a8f99-->
- `local.py` — Model for a local service's address and settings, limited to this machine, the home network or the tailnet. <!--hash:54ace530-->
- `names.py` — Naming helpers for services: slug and secret-name checks, and the secret name a local service key is stored under. <!--hash:b01ea5cf-->
- `sites.py` — Validates the site patterns a service may reach in node tests and matches host names against them. <!--hash:8b09726f-->
- `store.py` — Reads and atomically writes the shared and local services config files, refusing stale saves and rebuilding the catalog. <!--hash:ef3bcac0-->

## backend/app/serving/

- `__init__.py` — Empty package marker for the serving module that runs long-lived services for nodes. <!--hash:e69de29b-->
- `manager.py` — Manages long-running services that nodes start, exposing their ports, relaying their events and stopping them with the run. <!--hash:caaadf28-->
- `podman.py` — Builds rootless Podman run arguments for throwaway containers and checks that the containers user's Podman is usable. <!--hash:a44d17a5-->
- `proxy.py` — Port proxy that opens an approved outside port only on loopback or private addresses, forwarding to a service's loopback port. <!--hash:a51dc450-->
- `volumes.py` — Creates, lists, sizes and removes Podman named volumes through the containers user's wrapper, never pruning them. <!--hash:d96400d4-->

## backend/app/shell/

- `__init__.py` — Package marker for the Operator's shell handoffs, currently holding only the lock. <!--hash:5a914927-->
- `handoffs.py` — Shell commands the Operator hands the owner, run in a PTY only after the owner presses Enter alone, with output kept as a short tail. <!--hash:66d38a8e-->
- `lock.py` — Password lock for remote devices that unlock shell handoffs, with per-device and host-wide wrong-password limits. <!--hash:cf445743-->
- `password.py` — Command line that sets or clears the shell password remote devices use to unlock shell handoffs. <!--hash:6356e404-->

## backend/app/store/

- `__init__.py` — Empty package marker for the store module that persists app data. <!--hash:e69de29b-->
- `bus.py` — In-process publish and subscribe fan-out that delivers each payload to every queue subscribed to a key. <!--hash:41af00b9-->
- `destinations.py` — Owner-set webhook destinations, each a URL and signing secret, kept in a file only the owner can read. <!--hash:a047dc5b-->
- `private_file.py` — Atomic writer for JSON files that only the owner can read. <!--hash:4dcd8954-->
- `runs.py` — SQLite store for workflow runs, events, operator sessions, approvals and other run-related tables, with pruning and renames. <!--hash:e5dc660d-->
- `secrets.py` — Write-only secret store read only by node runs, plus a helper that masks secret values in log text. <!--hash:81dd1e7c-->
- `tickets.py` — Store for operator tickets: filing, revisions, returns and lifecycle states, with limits on open tickets and format checks. <!--hash:d5020e80-->
- `volumes.py` — Record that maps each workflow's storage node to the Podman volume name it owns, written atomically. <!--hash:38a25550-->
- `webhook_secrets.py` — Per-webhook signing secrets with rotation grace, so deployments that still hold an older secret keep being accepted. <!--hash:d99b654d-->
- `workflows.py` — Saved workflow store that reads and writes user workflow files, with shipped examples shadowed by user copies. <!--hash:1a8a3e76-->

## backend/app/superop/

- `__init__.py` — Empty package marker for the super-operator, the owner's agent that oversees every workflow's Operator. <!--hash:e69de29b-->
- `incidents.py` — Tracks failed-run incidents per workflow, counting fix attempts and handing the workflow to the owner after the third. <!--hash:fafe2e68-->
- `key.py` — Defines the reserved key "super" that names the super-operator and keeps it from being used as a workflow name. <!--hash:6856366a-->
- `mcp_server.py` — MCP server giving the super-operator its tools over the backend API, including Operator control, incidents and read-only views. <!--hash:85cc4767-->
- `packet.py` — Builds the review packet for one approval request from TeamAI's own records: facts, goal, code, claims and scan flags. <!--hash:123ba127-->
- `reviewer.md` — System prompt for the dogs-out reviewer: how to read a packet and when to approve, reject or pass. <!--hash:b7b6c593-->
- `reviewer.py` — Launches a fresh headless Claude Code session as the reviewer on the owner's subscription and reads its verdict. <!--hash:45614b57-->
- `reviews.py` — The dogs-out switch: holds approval requests of edit workflows, applies the money rule and the reviewer's verdict. <!--hash:96a0be11-->
- `scan.py` — Mechanical scan of requested code and text that flags shell, network, path, dynamic and environment use for the reviewer. <!--hash:53e46267-->
- `service.py` — Runs the super-operator's Claude session as the owner's user, delivering Operator messages as framed channel wakes. <!--hash:2bbfb418-->

## backend/app/transcript/

- `__init__.py` — Package for the phone conversation transcript <!--hash:e69de29b-->
- `claude.py` — Reads Claude Code's growing session file as transcript entries and channel frames; stdlib, entries.py and wake.py only <!--hash:621591e1-->
- `codex.py` — Codex items as transcript entries, and a thread's list kept in step: the history it was resumed with, then the live notifications <!--hash:e5c323a8-->
- `entries.py` — Transcript entry shape: clean, cut, brief and step titles (stdlib only) <!--hash:a1924019-->
- `opencode.py` — OpenCode messages as transcript entries, and a session's list kept in step: whole history first, then changes and reverts <!--hash:8ea09078-->
- `reply_check.py` — Checks that a Claude Code conversation holds the agent's reported reply; if not, marks it as unreadable (Operators and Super). <!--hash:014ec95f-->
- `store.py` — In-memory per-session transcript lists with paging, size ceiling and Bus frames, and the feed an adapter fills one through <!--hash:69f76e54-->
- `wake.py` — What TeamAI pushed to an agent as a transcript entry: the owner's Telegram words or one event line; shared by the readers <!--hash:c4c13a33-->

## backend/app/tv/

- `__init__.py` — Package marker for the TV cast backend. <!--hash:e69de29b-->
- `camera.py` — The TV's camera state per cast workflow: node-name matching, go-back/zoom/open/focus, edit reconciliation, the camera feed message and the registry of open feeds <!--hash:8da5b783-->
- `cors.py` — CORS for the TV routes only (/api/tv/): a TV page hosted on an origin listed in the tv_origins setting gets allow headers and a token-free preflight; any other origin gets none. <!--hash:9b7d2aed-->
- `feed.py` — Builds and filters the TV feed's messages: what a TV may see of a workflow bus payload or run event, and each node's ports. <!--hash:17f4480c-->
- `tokens.py` — In-memory short-lived TV tokens bound to one workflow, in chains the TV renews for up to 12 hours; revoking any token ends its chain, with revoke callbacks. <!--hash:8e5e57e1-->

## backend/app/voice/

- `__init__.py` — Empty package marker for the voice module that transcribes spoken commands. <!--hash:e69de29b-->
- `service_client.py` — ServiceTranscriber: sends voice clips to the separate transcribe service over HTTP, same interface and errors as Transcriber. <!--hash:360329d8-->
- `transcriber.py` — Keeps one faster-whisper transcription worker loaded and sends it audio clips one at a time. <!--hash:c8fd057b-->
- `worker.py` — Transcription worker process that reads audio requests from stdin and writes text or errors to stdout. <!--hash:c5436ab7-->

## backend/tests/

- `conftest.py` — Shared pytest fixtures that isolate test apps from real tokens, sandboxes and podman, and build test clients. <!--hash:49168a46-->
- `fake_telegram.py` — Fake Telegram Bot API over an httpx mock transport, recording calls and serving queued updates for tests. <!--hash:9c248658-->
- `fastapi_caches.py` — Empties FastAPI's module-level caches so closed test apps are freed and the test run stays under its memory cap. <!--hash:00ea3333-->
- `media_catalog.py` — Test model catalog with fixed image and video prices, so media tests do not depend on the real models file. <!--hash:3d897140-->
- `sandbox_fake.py` — Test-only passthrough sandbox that runs code without isolation, shared by tests that need a sandbox double. <!--hash:331c5415-->
- `serving_fake.py` — Fake service and node used by API tests of serving runs, which exits only when stopped. <!--hash:cd9fc312-->
- `test_aio.py` — Tests for end_tasks: whose cancellation propagates, and no exception reported as never retrieved <!--hash:bc8d82b2-->
- `test_config.py` — Tests settings: a relative data directory becomes absolute, and the default Operator agent is read and checked. <!--hash:cc9a22c8-->
- `test_devices_store.py` — Tests the device store and pairing codes behind device approval: pending state, listing and file permissions. <!--hash:cf7bc44e-->
- `test_example_workflow.py` — Runs the bundled example workflow end to end with the fake provider and checks it completes. <!--hash:cfef1e3c-->
- `test_health.py` — Tests the health endpoint and the single-page app fallback that serves the built frontend. <!--hash:f5220dfc-->
- `test_hooks_common.py` — Tests shared webhook helpers that parse JSON bodies strictly and read the post identifier header. <!--hash:e3a374f4-->
- `test_isolation.py` — Checks that tests never use the real tokens, env file, tickets or model config paths of the owner's machine. <!--hash:2c1cad46-->
- `test_nolinks.py` — Tests opening, making, writing and listing files with no link on the way. <!--hash:f55e3452-->
- `test_python_version.py` — Finds syntax and library calls newer than Python 3.11 in the code that ships, without needing a 3.11. <!--hash:4a7569d3-->
- `test_storage_access.py` — Fails when backend code near a Storage folder makes a raw file call that is not in its table of reasons. <!--hash:9683def4-->
- `test_templating.py` — Tests the prompt template renderer and the safe expression evaluator used by condition and loop nodes. <!--hash:38f0bf8b-->

## backend/tests/agents/

- `test_box_wakes.py` — Tests box-agent wakes: naming the current agent, waiting for a new agent file to settle, and dropping held wakes. <!--hash:9db125ad-->
- `test_definitions.py` — Tests box-agent names, titles and the rendered subagent file, including its tools and that no token appears in it. <!--hash:3a5d6280-->
- `test_definitions_api.py` — Tests that box-agent and step subagent files are rewritten when workflows, profiles or approved proposals change. <!--hash:0ec14c07-->
- `test_profiles.py` — Tests agent profile validation, storage, tool listing and that gaining a tool counts as widening access. <!--hash:28b37b0e-->
- `test_step_definitions.py` — Tests that each agent step renders as a scoped Claude Code subagent file and that its scratch folders are handled safely. <!--hash:f54dae10-->

## backend/tests/api/

- `runs_helpers.py` — Shared workflow builders and polling helpers used by the runs API and WebSocket tests. <!--hash:7c0487c3-->
- `test_agent_actions.py` — Tests box agent actions, checking each call against the agent profile stored when the call arrives. <!--hash:6b4afb0c-->
- `test_agent_api.py` — Tests that box tokens reach only the agent API and only their own box. <!--hash:aca1bc7d-->
- `test_agent_profiles_api.py` — Tests the agent profiles API: owner create, read, update and delete, and operator read-only access. <!--hash:b8acb6bb-->
- `test_agent_step_profiles.py` — Tests which agent profile an Operator may set or change on a workflow step, and what the owner may do. <!--hash:a3b18c8a-->
- `test_agent_steps.py` — Tests the agent step API, checking that a step token reaches only its own step and run. <!--hash:8662ac8c-->
- `test_apply.py` — Tests the apply route that moves a live run onto the current revision of its workflow. <!--hash:df52d2cc-->
- `test_box_agent_api.py` — Tests saving an agent on a box, including unknown profiles and operator restrictions. <!--hash:86094d5b-->
- `test_boxes_api.py` — Tests grouping, ungrouping and reading box inner graphs through the boxes API. <!--hash:860a1d16-->
- `test_browser_sessions.py` — Tests that a browser's cookie alone opens nothing, on every route and socket, and how sign-ins end. <!--hash:200702a3-->
- `test_budget_answer.py` — Tests the dashboard answer to a budget ping, the open ping on a run, and the stop route. <!--hash:2ae8a0eb-->
- `test_build_api.py` — Tests building an approved plan ticket: branch creation, commits, approval preview and wake-ups. <!--hash:51a0a98c-->
- `test_canvas_gestures.py` — Tests parsing voice gesture commands and routing them to one desktop canvas tab. <!--hash:dfeffa5b-->
- `test_code_gate_api.py` — Tests that code is approved only by the owner's save, and that operator edits are not auto-approved. <!--hash:f389e36f-->
- `test_deployer_servers.py` — Tests the Deployer servers API: adding, preparing, host-key pinning and connecting, with fake host binaries. <!--hash:4705212c-->
- `test_destinations_api.py` — Tests the destinations API: storing, listing and deleting destinations, keeping secrets out of reads. <!--hash:766d10f0-->
- `test_devices.py` — Tests device approval, so an owner sign-in from a new device is pending until the owner allows it. <!--hash:7e855a74-->
- `test_folder_approval.py` — Tests which folders a save, import, first start or proposal approves when a link takes the place of one. <!--hash:ac1f47da-->
- `test_github_api.py` — Tests the GitHub token API: saving, validating, refusing bad tokens and keeping them away from operators. <!--hash:7292e236-->
- `test_handed_api.py` — Tests the handed-file API, where an Operator hands a file to the owner with size, type and ownership checks. <!--hash:e99ce5d2-->
- `test_hooks.py` — Tests that a signed POST to a webhook path starts the matching workflow with the posted body. <!--hash:85f73a82-->
- `test_identity.py` — Tests request identity: owner and operator tokens, login, WebSocket auth, token file permissions and revocation. <!--hash:f5f4d5bb-->
- `test_last_run.py` — Tests the last-run view of a node, its logs, outputs and times, scoped to its own workflow. <!--hash:70fea6ea-->
- `test_library_api.py` — Tests the library API that registers code-backed node types, including failed environments and operator limits. <!--hash:77bb4398-->
- `test_limits_api.py` — Tests the per-workflow spend limits API, including ceiling checks and owner-only writes. <!--hash:530e027f-->
- `test_mode.py` — Tests that an Operator's writes are refused in monitor mode and allowed in edit mode, scoped to its workflow. <!--hash:f2daa8d7-->
- `test_operator_api.py` — Tests the Operator API, including clearing leftover operator tokens and MCP configs after a crash. <!--hash:cab44328-->
- `test_operator_codex_api.py` — Tests the Codex Operator over the API with a fake codex binary: start, resume, stop and boot cleanup. <!--hash:64c8b741-->
- `test_operator_opencode_api.py` — Tests the OpenCode Operator over the API with a fake opencode binary: start, resume, stop, wakes, replies and its conversation. <!--hash:c6087fb7-->
- `test_package_health_api.py` — Tests package instances and the signed health posts that deployed packages send back. <!--hash:873c5964-->
- `test_packages_api.py` — Tests building and downloading workflow packages, including operator scoping and monitor-mode refusal. <!--hash:8ef1f33b-->
- `test_picker_api.py` — Tests that the picker accepts only a choice that was shown and emits its value. <!--hash:7aba2838-->
- `test_proposals_api.py` — Tests proposal approval, including not publishing a second version after a backend restart mid-approval. <!--hash:1a22a525-->
- `test_push_api.py` — Tests the push token and notify routes, the delete-turns-it-off rule and the refusal of operator tokens. <!--hash:cee82e34-->
- `test_rename_api.py` — Tests renaming a workflow, including moving its storage folder and warning on failed moves. <!--hash:4866019d-->
- `test_reply_api.py` — Tests the reply route that delivers owner replies to an Operator, with access and length limits. <!--hash:5dae968f-->
- `test_run_history.py` — Tests paged run history for a workflow, newest first, with limit bounds. <!--hash:5a1b7071-->
- `test_runs_api.py` — Tests the runs API: starting, stopping, human input, step mode, run-from-here and event ordering. <!--hash:4e873c9d-->
- `test_sandbox_status.py` — Tests the sandbox status route, including why the network is unavailable and who may read it. <!--hash:93c742d6-->
- `test_secrets_api.py` — Tests the secrets API: secrets are never returned, operators cannot list or set them, and bad names are refused. <!--hash:3444f3ba-->
- `test_security_review.py` — Tests one by one the findings of the 2027-01-01 security review that the API can show. <!--hash:c236ac4d-->
- `test_serving_api.py` — Tests serving runs: one per workflow at a time, listing their services, and stopping a service. <!--hash:699ba396-->
- `test_settings_models.py` — Tests the model settings API: model listing, price fields, key state and owner-only writes. <!--hash:3ebebce2-->
- `test_settings_providers.py` — Tests the provider settings API: listing, creating and updating providers and their services, with drift checks. <!--hash:0e95d99e-->
- `test_settings_services.py` — Tests the services settings API: listing, creating and updating paid services without echoing keys. <!--hash:8ff042ba-->
- `test_shell_api.py` — Tests shell handoffs over HTTP and the socket: who may make, read, close and attach, and device locks. <!--hash:97c47b01-->
- `test_shell_lock_api.py` — Tests the shell lock API: unlock, lock, lockout after wrong passwords, and gating remote actions. <!--hash:e1a3df4f-->
- `test_storage_api.py` — Tests the storage API for workflow files: upload, list, download, delete and revalidated downloads. <!--hash:060a3155-->
- `test_storage_files.py` — Tests pipes, playlists posing as videos and open files on the Storage page. <!--hash:6f521a14-->
- `test_storage_races.py` — Swaps a folder in a Storage for a link while the Storage page and the image nodes use it: nothing outside may be touched. <!--hash:03d6b945-->
- `test_super_api.py` — Tests the super-operator API: its session, token reach, start and stop, and messages to workflow Operators. <!--hash:c44949c6-->
- `test_super_dogs_boot.py` — Tests how the dogs-out reviews service is wired into the app at startup and shutdown. <!--hash:15fa9177-->
- `test_super_remote.py` — Tests the super-operator from a paired device: the shell-unlock gate on start, dogs, text and menu keys, the app's output-only terminal, a browser typing while unlocked, and its conversation feed behind the unlock. <!--hash:88e4c3da-->
- `test_telegram_api.py` — Tests the Telegram settings API: saving and removing the bot token and refusing operator access. <!--hash:bc3ee4bd-->
- `test_tests_api.py` — Tests the workflow test API for running and approving tests, using a fake engine for the HTTP layer. <!--hash:d2fa7248-->
- `test_ticket_preview_api.py` — Tests the ticket preview routes: owner-only access, reuse of an existing preview, and open-PR checks. <!--hash:99463b1f-->
- `test_tickets_api.py` — Tests the tickets API with GitHub faked: operators file and read tickets, owners edit open tickets. <!--hash:5785ee07-->
- `test_transcript_api.py` — Tests for the conversation feed: access, channel frames, paging, session end, the reply check and the waiting status <!--hash:224d4180-->
- `test_tv_camera.py` — Tests for the TV camera: name matching, transitions, reconcile, message and TvCasts <!--hash:4c86f867-->
- `test_tv_camera_routes.py` — Tests for the Operator's TV camera routes and the camera message on the TV feed. <!--hash:f2426648-->
- `test_tv_cors.py` — Tests cross-origin access to the TV routes: the comma-separated setting, the published TV page by default, listed and unlisted origins, preflight without a token, the token still required, and no CORS outside /api/tv/. <!--hash:99bb38b1-->
- `test_tv_forwarded.py` — Tests that forwarded requests never count as this machine: the owner token meets the device gate, operator tokens are refused, a TV token still reaches the feed socket. <!--hash:89739c16-->
- `test_tv_log.py` — Tests that TV tokens in `?tv=` are blanked in uvicorn's request and socket log lines, other lines are untouched, and the filter is installed once. <!--hash:6e2cc431-->
- `test_tv_routes.py` — Tests the TV read routes for media, handed files, blobs and a node's last run: TV token only, `?tv=` query, and refusal of owner or other-workflow tokens. <!--hash:28439fe4-->
- `test_tv_tokens.py` — Tests TV tokens: issue, expiry, revoke, owner-only, renewal chains and their 12-hour limit, the renew route, and refusal by every ordinary route. <!--hash:57c67f36-->
- `test_unpriced_refusal.py` — Tests that a workflow with a budget refuses to start while a paid service or model has no price. <!--hash:e0caf745-->
- `test_voice_api.py` — Tests the voice API: paste text into the Operator session with escape and control-character stripping. <!--hash:ef18ed6a-->
- `test_waits_api.py` — Tests the waits route, its owner-only access and the waiting_for_you flag on the workflow list. <!--hash:d690e1cf-->
- `test_webhooks_api.py` — Tests the webhooks API: secret creation and rotation, deletion, and operator read-only access. <!--hash:37ecbd98-->
- `test_workflow_revision.py` — Tests workflow revision numbering, where a stale save gets a conflict and legacy files read as revision zero. <!--hash:ea407bb3-->
- `test_workflows_api.py` — Tests the workflows API: node type listing, port validation, create and delete, and models endpoint. <!--hash:aa50b7e6-->
- `test_write_approvals_api.py` — Tests write approvals: only the owner decides a write, including through the bot approve button. <!--hash:8b2d23c0-->
- `test_ws.py` — Tests the run event WebSocket: event replay, live streaming, unknown-run closure and sequence ordering. <!--hash:c6ee6d11-->
- `test_ws_tv.py` — Tests the TV feed socket: hello and snapshot, filtered workflow changes, following a new run, revoke and bad tokens closing 4401, and delete or rename sending gone. <!--hash:1a3fcd63-->
- `test_ws_workflows.py` — Tests the workflows WebSocket: change notifications, ping replies and closing unauthenticated sockets. <!--hash:3f5ec5d1-->

## backend/tests/cloud_build/

- `test_codespace_route.py` — Tests that a Codespace build started by TeamAI 0.4.0 or older is still followed and its Codespace deleted. <!--hash:66434caf-->
- `test_launch.py` — Tests cloud build launch: the text sent when firing a build routine, using fake GitHub and routine clients. <!--hash:712ccc55-->
- `test_routine.py` — Tests the cloud build routine client's configuration and request handling against a fake transport. <!--hash:5972b255-->

## backend/tests/codespaces/

- `__init__.py` — Empty package marker for the codespaces test suite. <!--hash:e69de29b-->
- `test_api.py` — Tests the codespaces settings API: owner-only storage of GitHub settings, validation and no echo of values. <!--hash:d29e0470-->
- `test_devcontainer.py` — Tests the devcontainer file's shape and that the Vite dev server allows the codespace host. <!--hash:c1308683-->
- `test_old_token.py` — Tests that a Claude token saved by an older version is deleted at start and that its notice shows until closed. <!--hash:efe8f820-->
- `test_preview.py` — Tests codespace preview behaviour using a fake service. <!--hash:ceda626f-->
- `test_service.py` — Tests the codespace service's GitHub and SSH interactions with recording fakes and a controlled clock. <!--hash:400a7589-->
- `test_wiring.py` — Tests how the codespace service is wired to tickets and its reaper that cleans up idle codespaces. <!--hash:1d610291-->

## backend/tests/deployer/

- `__init__.py` — Empty package marker for the deployer test suite. <!--hash:e69de29b-->
- `test_deploy_proposals.py` — Tests that deploy, update and settings pushes wait for owner approval, with keys reaching only the Deployer. <!--hash:df16c1fb-->
- `test_entries.py` — Tests deployer catalog entry rules for services, folders, server views and the owner's local catalog. <!--hash:29d4a988-->
- `test_folders.py` — Tests deployer folder storage: local snapshots of server folders, fetch on change, and removal rules. <!--hash:53a0eb5c-->
- `test_inputs.py` — Tests what a deploy needs: keys to paste, rewritten destinations, ports and approval text, with secrets never shown. <!--hash:937ea8b5-->
- `test_listener.py` — Tests the deployer's optional signed listener on a second port, its two routes and key rotation grace. <!--hash:25314fec-->
- `test_ops.py` — Tests deployer operations against a fake host: verb order, deployment steps, retries and single wake-ups. <!--hash:ead2f56b-->
- `test_package_settings.py` — Tests the settings.json a deploy writes for a package, including services and folders when named. <!--hash:8f86b292-->
- `test_setup.py` — Tests the generated host setup script for correctness and restricted keys, without running it as root. <!--hash:6dcf1346-->
- `test_store.py` — Tests the deployer's stored servers, deployments and settings files, including corrupt-file handling. <!--hash:0c02e29c-->
- `test_teamai_deploy.py` — Tests the host-side deploy command run as a child process, covering verbs, slugs and archive install safety. <!--hash:55c31b1b-->
- `test_transport.py` — Tests the SSH transport helpers using fake binaries: error parsing, key creation and known-hosts handling. <!--hash:1bb59044-->

## backend/tests/engine/

- `test_agent_wait.py` — Tests that a node can wait for an agent's answer separately from a human's input. <!--hash:4687240d-->
- `test_box_agent_field.py` — Tests that an agent is allowed on a box node and rejected on a plain node, and how agents are dumped. <!--hash:d6ad5d3d-->
- `test_box_runs.py` — Tests that box inner nodes run under path ids and keep their gates, mounts and logs when unpacked. <!--hash:cd825f42-->
- `test_boxes_group.py` — Tests grouping nodes into a box, with external sources and sinks wired around the inner chain. <!--hash:89b210bf-->
- `test_boxes_unpack.py` — Tests unpacking a ComfyUI-shaped box graph and wiring its reference chain to the render node. <!--hash:0ccca0ac-->
- `test_codegate.py` — Tests the code gate's code texts and that templates cannot reach Python internals. <!--hash:4a0dd715-->
- `test_codetext.py` — Tests that no two kinds of code give the same approved text, and that old approvals stay valid. <!--hash:22de45b2-->
- `test_gate_binding.py` — Tests that the code gate checks the type and config bound at launch, not a later replaced workflow. <!--hash:71481563-->
- `test_graph.py` — Tests workflow graph validation: valid graphs, unknown types, missing ports and type mismatches. <!--hash:db622f49-->
- `test_node_failed_hook.py` — Tests that the node_failed hook runs after the failed node's step is stored. <!--hash:f4785256-->
- `test_owner_waits.py` — Tests the open owner waits a scheduler and run manager list, in order, with display data. <!--hash:2d785623-->
- `test_paid_nodes.py` — Tests listing of paid nodes, skipping free text nodes and pricing for paid LLM models. <!--hash:f999432d-->
- `test_paid_unpriced.py` — Tests the listing of a workflow's paid services and cloud models that have no price. <!--hash:658bf618-->
- `test_quote_gate.py` — Tests the quote gate for write nodes: quote requirements, bad quotes and tool-based quote reads. <!--hash:9513e8c7-->
- `test_run_cost.py` — Tests a live run's cost, stop reasons, cancelled node usage and cost adjustments on finished runs. <!--hash:2a537d63-->
- `test_run_limits.py` — Tests run limits: the 80 percent heads-up, budget pings and their answers, and the ceiling stop. <!--hash:93910222-->
- `test_scheduler.py` — Tests the scheduler's node ordering, loop retries and execution with fake node types. <!--hash:4c09c772-->
- `test_scheduler_apply.py` — Tests applying a new graph to a live run, rebuilt at the next launch cycle. <!--hash:91d79845-->
- `test_scheduler_control.py` — Tests scheduler control flow using an event-loop yield helper instead of wall-clock sleeps. <!--hash:048f9961-->
- `test_scheduler_operator.py` — Tests the operator node: wake arrivals, runs waiting on open wakes, and emit and done handling. <!--hash:b2bc1921-->
- `test_serving_hold.py` — Tests that a node holding its run keeps it live as serving until the hold is released. <!--hash:43333da2-->
- `test_spend.py` — Tests service spend accounting for unit-priced and free-tier services. <!--hash:10a19683-->
- `test_storage_mounts.py` — Tests that only wired Storage folders are mounted into running code, and that symlinks are not followed. <!--hash:dd9d6acb-->
- `test_tool_edges.py` — Tests that every LLM node uses the run's selected provider and tool edge handling. <!--hash:9cda2f69-->
- `test_usage_cost.py` — Tests that run cost is priced from token usage and the catalog's per-model rates, including cache reads. <!--hash:afe723ad-->
- `test_validate.py` — Tests workflow validation: expression errors, storage port typing and control characters in node ids. <!--hash:37d748ce-->
- `test_wiring.py` — Tests storage wiring and code-gate approval of python code nodes during engine runs. <!--hash:91dc57c1-->
- `test_write_gate.py` — Tests the write gate: unapproved code nodes with write effect are escalated to the owner. <!--hash:52bd0910-->

## backend/tests/github/

- `test_build_workflow.py` — Pins the security properties of the GitHub Actions fallback build workflow file. <!--hash:4b0493e6-->
- `test_service.py` — Tests GitHub remote URL parsing, repository refusal for non-GitHub remotes and GitHub service status. <!--hash:8485878c-->
- `test_watch.py` — Tests polling GitHub to mark sent tickets as merged or closed with their pull request fields. <!--hash:fab67975-->

## backend/tests/installer/

- `__init__.py` — Empty package marker for the installer tests. <!--hash:e69de29b-->
- `conftest.py` — Fixtures that keep the installer's tests off this computer: a made-up system, program folder and local TeamAI. <!--hash:96ef1dca-->
- `fakes.py` — A System for the installer's tests that runs no command and takes its answers from a list, and made-up paths. <!--hash:1f4ad09c-->
- `test_cli.py` — Tests the order of the installer's steps, resuming, the phone question, setup, status, open and the refusals. <!--hash:c0cdddb4-->
- `test_install_sh.py` — Runs the installer's first stage on a made-up computer with stand-in commands and a pseudo-terminal: checks, consent, packages, download, upgrades. <!--hash:1a8e9ab3-->
- `test_install_sh_mac.py` — Runs the installer's first stage on a made-up Mac: refusals, waiting for Apple's git, the own Python, upgrades. <!--hash:46f11ff1-->
- `test_mac.py` — Tests the Mac's part of the installer on any system, with a second copy of it loaded as if on a Mac. <!--hash:8cbe5b20-->
- `test_merge.py` — Tests that an upgrade keeps the person's settings and brings in the shipped ones. <!--hash:60a5bfe5-->
- `test_phone.py` — Tests the terminal password, pairing, the browser's private file, the summary and the single restart. <!--hash:e4818f73-->
- `test_release.py` — Tests the release build script on made-up checkouts, and that the pinned library list is complete. <!--hash:fa2e615b-->
- `test_service.py` — Tests the unit, private files, sandbox permissions, start and stop, health, owner API and the teamai command file. <!--hash:c26d4a13-->
- `test_state.py` — Tests the installer's paths, its record of what it did and .env editing that python-dotenv reads back exactly. <!--hash:6644ba1c-->
- `test_subscription.py` — Tests downloading Codex safely, the Operator setup's flags and settings, signing in, closed sign-in files and resuming. <!--hash:a3d9401f-->
- `test_system.py` — Tests sudo consent, the questions, running commands, the masked log and the one-installer-at-a-time lock. <!--hash:69c43a6a-->
- `test_uninstall.py` — Tests uninstalling and coming back with real folders and made-up system commands, with the power going at every command and rename. <!--hash:a390eef0-->
- `test_uninstall_again.py` — Tests installing or uninstalling again after an uninstall that was cut off at any point: nothing left of the Operator is deleted. <!--hash:9590e1b2-->
- `test_upgrade.py` — Tests upgrades, going back and recovery with real folders, with the power going at every command and rename. <!--hash:20c516f6-->
- `test_vm_test_driver.py` — Tests the virtual machine test: how it answers and stops a program in a terminal, and that its checks fail when what they look at is broken. <!--hash:4611848e-->
- `test_voice.py` — Tests the voice step with a made-up transcribe service: installing, tokens, addresses, time limits, the test recording and failures. <!--hash:8740eb29-->
- `test_vpn.py` — Tests the phone step on a made-up Tailscale: which port, asking first, Funnel, giving up and the address check. <!--hash:8ee7c16a-->

## backend/tests/library/

- `passed_test.py` — Test helper that records a passing test for a library spec so proposals can reference it. <!--hash:0e2cf249-->
- `test_agent_step_tests.py` — Tests that agent steps inside a box test receive their answer directly and never wait for a subagent. <!--hash:8465c9c6-->
- `test_box_agent_proposals.py` — Tests box agent and profile proposals, which the owner approves, and narrowing profile changes applied at once. <!--hash:ade6f9cb-->
- `test_box_tests.py` — Tests running a master node box on its own as a single-node test and checking its outputs. <!--hash:a5cb0cee-->
- `test_envs.py` — Tests library node virtualenv creation, reuse per pinned package set, failed installs and purging. <!--hash:50412ea8-->
- `test_group_proposals.py` — Tests Operator proposals to group workflow nodes into one box, with owner approval and refusal rules. <!--hash:bfe0194f-->
- `test_inside_changes.py` — Tests the line-by-line summary of what a master proposal changes inside the box it replaces. <!--hash:2c10f3db-->
- `test_library_pods.py` — Tests library nodes starting and stopping pods through the pod manager, and stopping them when a node ends. <!--hash:040d0e2b-->
- `test_master_nodes.py` — Tests master nodes, library versions holding a graph of pinned nodes registered as a single box. <!--hash:aeeac137-->
- `test_master_proposals.py` — Tests master proposals that publish a master node and move the proposing workflow's box to it. <!--hash:ee98048a-->
- `test_new_service_tests.py` — Tests that a draft test bringing a new service waits for owner approval, then reaches the listed sites. <!--hash:509fd084-->
- `test_node.py` — Tests library node execution in its own environment with config values and secrets, and missing-secret failures. <!--hash:676c858a-->
- `test_node_tests.py` — Tests evaluation of node test expectations such as equals, contains, matches, present and schema. <!--hash:41b59372-->
- `test_proposal_tests.py` — Tests that node and sites proposals need a passing test on exactly the proposed spec. <!--hash:2835fce6-->
- `test_proposals.py` — Tests proposal models for cases, node and code proposals, and folder lines built from the workflow graph. <!--hash:9996cda5-->
- `test_proposals_limits.py` — Tests Operator-proposed workflow budget and ceiling limits, which take effect only after owner approval. <!--hash:921423e8-->
- `test_proposals_pods.py` — Tests node proposals that declare RunPod services, bring new providers or set a node time limit. <!--hash:0bd7c58a-->
- `test_proposals_registry.py` — Tests that node proposals name a registry family and variant, written to the index on approval. <!--hash:5f543d35-->
- `test_registry_api.py` — Tests the library registry API endpoint and the registry keys on library and node exports. <!--hash:50403abc-->
- `test_registry_index.py` — Tests the registry index file: missing-file defaults, applying entries and reading families and variants back. <!--hash:a79d6f9a-->
- `test_service_stop_proposals.py` — Tests Operator proposals to stop a serving node after a delay, stopped by the service manager on approval. <!--hash:ba7781c8-->
- `test_services.py` — Tests the library service catalog, its unit and hourly pricing and service key handling. <!--hash:ae4e140f-->
- `test_spec.py` — Tests validation of library node specs: pinned packages, allowed names and secret and input rules. <!--hash:9d957332-->
- `test_store.py` — Tests the library store's versioning: adding versions, reading the latest and deleting a single version. <!--hash:22cb86ab-->
- `test_super_tester_unpriced.py` — Tests that a draft test in a budgeted workflow is refused while a service it uses has no price. <!--hash:5b1cb09d-->
- `test_test_storage.py` — Tests test-run storage: a named port reads a real storage folder read-only, other ports get capped scratch space. <!--hash:b6c99a77-->
- `test_tester.py` — Tests the node tester: submitting test requests, running draft and library nodes and sites checks. <!--hash:b8f4f427-->
- `test_versions_carry_no_agents.py` — Tests that library versions carry no box agents, so agents stay tied to one workflow's box. <!--hash:c1fc24ea-->

## backend/tests/macos/

- `test_operator_real.py` — Real-Mac tests of the Operator's session as its own user: start, stop and cleanup through sudo. <!--hash:8f0e1a81-->

## backend/tests/nodes/

- `fake_podman.py` — Fake rootless Podman command used by Docker node tests, driven by files in a state directory. <!--hash:41bb2a16-->
- `test_agent_step.py` — Tests the agent step node's ports derived from its config and its output handling. <!--hash:89dcf807-->
- `test_app_service.py` — Tests the App node, which serves an installed program from the sandbox for the life of its run. <!--hash:b3094f12-->
- `test_basic_nodes.py` — Tests the basic built-in nodes such as condition, display, goal, human input, loop and text. <!--hash:80ba9f78-->
- `test_codespace_node.py` — Tests the codespace node: starting and running jobs in a GitHub codespace and its deadline and error handling. <!--hash:b23480fe-->
- `test_display.py` — Tests the display node's ports and its HTML size cap. <!--hash:84169918-->
- `test_docker_service.py` — Tests the Docker node: containers under rootless Podman, their lifetime, volumes and cleanup. <!--hash:c428d648-->
- `test_effects.py` — Tests that python code nodes default to read effect and can be set to write, and other nodes default to read. <!--hash:3b603002-->
- `test_expressions.py` — Tests the safe expression evaluator used by conditions and guards, and that unsafe expressions are refused. <!--hash:6ebacda1-->
- `test_guard.py` — Tests the guard node's rules, which check values and stop the run with a message when one fails. <!--hash:eec26908-->
- `test_hosts_only.py` — Tests hosts-only runs, which reach the internet only through the host proxy and have no network of their own. <!--hash:00829da2-->
- `test_image_edit.py` — Tests the paid image edit node: its pricing, one submission per approval and mocked provider calls. <!--hash:289add82-->
- `test_llm_call.py` — Tests the LLM call node: prompt building from the goal, provider streaming, usage recording and errors. <!--hash:20f77c0b-->
- `test_llm_tools.py` — Tests tool use in the LLM call node, including tool specs sent to the provider and refused tool calls. <!--hash:3faa48f9-->
- `test_local_runs.py` — Tests python runs that reach local services through relay sockets forwarded on loopback inside the sandbox. <!--hash:11ec0d09-->
- `test_operator_node.py` — Tests the Operator node's ports derived from its config and its defaults. <!--hash:aa52b19d-->
- `test_picker.py` — Tests the picker node, which emits the original value of the choice the owner clicked. <!--hash:d2774093-->
- `test_python_code.py` — Tests python code node execution: inputs, outputs, timeouts, cancellation and log capture. <!--hash:163a685a-->
- `test_registry.py` — Tests the node type registry: registering node types and parsing their configs. <!--hash:0dc7c559-->
- `test_storage_node.py` — Tests the storage node: its code-gate texts for managed and folder storage, and its ports. <!--hash:f9b67857-->
- `test_subprocess_runner.py` — Tests the python subprocess runner, masking secrets in logs and outputs and handling the secrets namespace. <!--hash:a2d920a5-->
- `test_subprocess_spend.py` — Tests that spend reported by python code is recorded as it arrives, even when the code then crashes. <!--hash:924835d5-->
- `test_swapped_folders.py` — Swaps the whole folders of the image and video nodes for links during a quote or run: nothing private may move. <!--hash:1e3d1958-->
- `test_unhost.py` — Tests the unhost node, which removes a hosted clip when the owner's display action matches its keep label. <!--hash:6c3ffd8f-->
- `test_video_render.py` — Tests the paid video render node: pricing, single submission per approval and mocked provider calls. <!--hash:caae5ab9-->
- `test_webhook_input.py` — Tests the webhook input node, which outputs the sample body on a hand run and an empty object by default. <!--hash:9a0c80f6-->
- `test_webhook_post.py` — Tests the webhook post node: signed POST delivery to an endpoint and post id handling. <!--hash:caa0ae83-->

## backend/tests/operator/

- `fake_codex.py` — Fake codex binary for Operator tests, speaking app-server JSON-RPC and the pane form with scriptable behaviours. <!--hash:568b7440-->
- `fake_opencode.py` — Fake opencode server and terminal pane for Operator tests, with scriptable turns, message pages, outages and permission requests. <!--hash:1b80e292-->
- `fake_sudo.py` — Stand-in for sudo in Operator tests that drops to the operator user and optionally mimics real sudo's environment reset. <!--hash:7b89336b-->
- `op_user.py` — Test helper that runs an Operator as the harness-operator user through the fake sudo, with patched user lookups. <!--hash:8d0d4bac-->
- `procs.py` — Test helper that finds processes and their command lines on Linux and macOS. <!--hash:07bf6d00-->
- `test_agent_env.py` — Tests that no Operator agent process inherits the owner's desktop display or clipboard variables. <!--hash:a5395ae5-->
- `test_agents.py` — Tests agent selection and the Claude Code agent launch with its argv and environment in a pty. <!--hash:6e6b3318-->
- `test_box_mcp.py` — Tests the box-level Operator MCP tools: read-only box and run tools and their API calls. <!--hash:af0ff794-->
- `test_codex_client.py` — Tests the Codex app-server client against the fake codex server, including error classification. <!--hash:c52d718a-->
- `test_codex_config.py` — Tests the Codex configuration overrides generated for each Operator mode. <!--hash:03a3bb7c-->
- `test_deploy_tools.py` — Tests the Operator's deployer tools: it lists servers and requests deploys but never reaches a server directly. <!--hash:8b34ab85-->
- `test_escalation.py` — Tests escalation of Operator questions to the owner's Telegram chat, including text and pairing failures. <!--hash:b53bb03d-->
- `test_escalation_budget.py` — Tests budget escalations: their keep-running and stop buttons and hourly reminder text. <!--hash:caea4638-->
- `test_fake_codex.py` — Tests that the fake codex stand-in behaves as its recorded shapes describe, for the Codex client tests. <!--hash:f3475b6b-->
- `test_fake_opencode.py` — Tests that the fake opencode stand-in serves the expected HTTP and pane behaviour for the OpenCode tests. <!--hash:f7a9812e-->
- `test_files.py` — Tests the Operator's system prompt text and the files written for each workflow's Operator. <!--hash:21442424-->
- `test_handed.py` — Tests handed files: storing files given to the Operator per workflow, listing newest first and reading content. <!--hash:6f3c2fa5-->
- `test_launcher.py` — Tests the launcher that starts Operator processes and streams their output and input. <!--hash:c69cf287-->
- `test_macos_attacks.py` — Tests that the Mac attack test counts only a known refusal as refused, and a broken attack as a failure. <!--hash:47ac3f8f-->
- `test_macproc.py` — Tests of the macOS process reader, including answers of a wrong size or for another process. <!--hash:eb1b7cde-->
- `test_mcp_packages.py` — Tests the Operator MCP tools for installing and managing library packages. <!--hash:c219abcc-->
- `test_mcp_server.py` — Tests the Operator MCP server: tool lists, channel URLs, session files and tool dispatch to the API. <!--hash:bed6d899-->
- `test_mcp_shell.py` — Tests the Operator MCP shell tool and its request and response handling. <!--hash:eec0886c-->
- `test_mcp_show_file.py` — Tests the Operator MCP tool that hands a file to the owner, with size limits and encoding. <!--hash:c04ed11e-->
- `test_mcp_tests.py` — Tests the Operator MCP tools that submit and read node and box tests through the API. <!--hash:7235e7fe-->
- `test_mcp_tv.py` — Tests for the Operator MCP TV camera tools, the cast watcher and start_run from a node. <!--hash:8c48e8aa-->
- `test_mcp_webhooks.py` — Tests the Operator MCP tool that lists webhook endpoints and their recent posts. <!--hash:c59eaea4-->
- `test_opencode_client.py` — Tests the OpenCode HTTP client, its authentication, session calls and error handling. <!--hash:9ecd2be8-->
- `test_opencode_config.py` — Tests generation of the OpenCode configuration from the model catalog and provider keys. <!--hash:8b8091d0-->
- `test_proxy_credentials.py` — Tests that the Operator model proxy injects provider credentials server-side and rejects missing keys. <!--hash:ce077f84-->
- `test_proxy_server.py` — Tests the Operator model proxy server: forwarding requests to upstream providers and streaming replies. <!--hash:0e97928e-->
- `test_proxy_usage.py` — Tests token usage and cost parsing from proxied Anthropic and OpenAI replies and streams. <!--hash:5eb21ade-->
- `test_replies.py` — Tests the reply service that sends Operator replies to Telegram and reports send failures. <!--hash:4fb8cddf-->
- `test_reply_hook.py` — Tests the reply hook script that builds the Operator's MCP configuration and forwards replies. <!--hash:686378d5-->
- `test_routing.py` — Tests the Operator's wake routing, escalation and Telegram delivery against fake channels and an in-memory run store. <!--hash:58d34500-->
- `test_setup_script.py` — Tests the operator-user setup script's generated sudoers rules and environment handling, and that root follows no links of the Operator, without changing the system. <!--hash:e5616130-->
- `test_setup_script_macos.py` — Tests of the Mac setup script's options, refusals, sudo rule and write order that run on any system. <!--hash:39cd9e6f-->
- `test_skill_tools.py` — Checks that the Operator skill document names every new Operator tool and its required sections. <!--hash:7609cbad-->
- `test_step_mcp.py` — Tests that the agent-step MCP tools map to the right step API routes and refuse unsafe run ids. <!--hash:8923ac95-->
- `test_step_wakes.py` — Tests that a waiting agent step wakes the Operator until it is answered or its run ends. <!--hash:7a28d684-->
- `test_super_incidents.py` — Tests that failed super-operator runs open incidents and notify the super-operator and the owner once. <!--hash:f4d166b6-->
- `test_super_mcp.py` — Tests the super-operator's MCP tool list and routes, and that Operator messages arrive as channel messages. <!--hash:82f5c69d-->
- `test_super_packet.py` — Tests the review packet: gutters, headings, facts, masked secrets, diffs, cuts and its digest. <!--hash:ba836d55-->
- `test_super_reviewer.py` — Tests the reviewer launch and verdict parsing against a fake claude, including timeouts and malformed answers. <!--hash:1a1c5409-->
- `test_super_reviews.py` — Tests the dogs-out switch: which requests are held, the money rule, verdicts applied, races and recovery. <!--hash:82caebbc-->
- `test_super_scan.py` — Tests the mechanical code scan's rules, evasions and running time on hostile input. <!--hash:45ef6e9d-->
- `test_super_skill.py` — Checks that the super-operator skill document has its required sections and names every super tool. <!--hash:cbcd6054-->
- `test_super_subscription_env.py` — Tests that the super-operator and reviewer are launched without API keys or provider switches in their environment. <!--hash:973098b9-->
- `test_telegram.py` — Tests the Telegram service's pairing, message sending, retry and file permissions against a fake Telegram API. <!--hash:ca47d65a-->
- `test_wake.py` — Tests the wake queue that delivers pending Operator wakes, resends and ordering using a fake clock. <!--hash:7f6daeee-->

## backend/tests/operator/fixtures/

- `opencode_messages.json` — Recorded OpenCode message listing used as a fixture for the OpenCode client tests. <!--hash:ac38a63d-->

## backend/tests/operator/fixtures/proxy/

- `anthropic_messages.json` — Recorded Anthropic messages API reply, a fixture for the Operator model proxy tests. <!--hash:cc5c1d2c-->
- `anthropic_messages.sse` — Recorded Anthropic streaming reply, a fixture for the Operator model proxy streaming tests. <!--hash:3d28833f-->
- `openai_chat.json` — Recorded OpenAI chat completion reply, a fixture for the Operator model proxy tests. <!--hash:326599e1-->
- `openai_chat.sse` — Recorded OpenAI chat completion stream, a fixture for the Operator model proxy streaming tests. <!--hash:c99488f7-->
- `openai_responses.json` — Recorded OpenAI responses API reply, a fixture for the Operator model proxy tests. <!--hash:b27d21b5-->
- `openai_responses.sse` — Recorded OpenAI responses API stream, a fixture for the Operator model proxy streaming tests. <!--hash:7748752d-->

## backend/tests/package/

- `conftest.py` — Shared fixtures for package tests, including a helper that saves, approves and builds a workflow package. <!--hash:9ca5522f-->
- `test_box_agents.py` — Tests box agents in deployed packages: their allowed actions, tools and failure handling during a run. <!--hash:ba8477f3-->
- `test_engine.py` — Tests the deployed package engine: opening it, running workflows, job queueing and crash handling. <!--hash:ccf56f3e-->
- `test_local_services.py` — Tests that a deployed package receives local service addresses and keys from its settings without exposing the key. <!--hash:ff4bdade-->
- `test_outbox.py` — Tests the package outbox that posts run results and health heartbeats to webhooks with signing and backoff. <!--hash:9d7b5fc5-->
- `test_server.py` — Tests the deployed package's HTTP server: webhook intake, signature checks, health and listen address parsing. <!--hash:eebee4c2-->
- `test_server_folders.py` — Tests folder settings for deployed packages, mapping storage nodes to server folders and blocking outside paths. <!--hash:a2162b46-->
- `test_steps.py` — Tests agent steps and the agent tool loop in deployed packages, including URL fetching and file tools with fake providers. <!--hash:5ecd102f-->

## backend/tests/packager/

- `__init__.py` — Empty package marker that makes the packager test folder importable. <!--hash:e69de29b-->
- `test_build.py` — Tests that building a package produces the expected archive and refuses unsafe content such as secrets. <!--hash:9f93c65c-->
- `test_check.py` — Tests the packager's pre-build checks for allowed node types, reserved names and owner-machine references. <!--hash:f5e9dd42-->
- `test_health.py` — Tests that a deployed package's failures and silences open incidents and notify the owner once. <!--hash:85706ce1-->
- `test_trim.py` — Tests removal of display nodes that feed nothing from a workflow before it is packaged. <!--hash:4e2362d7-->

## backend/tests/pods/

- `test_pod_lifecycle.py` — Tests the RunPod pod lifecycle loop: cost estimates, stop retries, billing once per pod and startup cleanup. <!--hash:85d44061-->
- `test_pod_manager.py` — Tests the RunPod pod manager: recording pods before creation, starting them, refusing forbidden specs and stop confirmation. <!--hash:d4f6cc7c-->
- `test_runpod_client.py` — Tests the RunPod HTTP client: request format, authorization and error handling against a mocked transport. <!--hash:f2aa7808-->

## backend/tests/providers/

- `test_anthropic_provider.py` — Tests the Anthropic provider's streaming responses, stop reasons and error mapping using recorded event streams. <!--hash:f1d6396d-->
- `test_catalog.py` — Tests model cost calculation from the model catalog, including unknown models and local-host detection. <!--hash:452cf343-->
- `test_catalog_media.py` — Tests cost calculation for image and video models priced per image, per second or by resolution. <!--hash:bbdd39a2-->
- `test_catalog_store.py` — Tests editing of the shared and local model catalog files, including drift detection and edit errors. <!--hash:55acefc4-->
- `test_keys.py` — Tests provider API key lookup from the key store, environment and env file, and missing-key errors. <!--hash:dbd7c857-->
- `test_openai_compat.py` — Tests the OpenAI-compatible provider's streaming chunks, usage reporting and request construction. <!--hash:135d28d4-->
- `test_provider_registry.py` — Tests the provider registry that builds provider clients from the catalog and keys, including the fake provider. <!--hash:47e1d7ab-->
- `test_tool_calls.py` — Tests tool-call handling across Anthropic and OpenAI-compatible providers, including streamed tool-use blocks. <!--hash:15646f9f-->

## backend/tests/push/

- `test_expo.py` — Tests the Expo sender's request, chunking and error handling. <!--hash:96e51a85-->
- `test_notifier.py` — Tests the phone notifier's switch, message content, token cleanup, non-blocking send and hook composition. <!--hash:5fdc36c4-->

## backend/tests/render/

- `test_hosting.py` — Tests hosting of rendered images: same-content files share one hosted name and reuse the existing copy. <!--hash:45a84119-->
- `test_ledger.py` — Tests the render ledger's run id format, duplicate-number checks and spec file reading and writing. <!--hash:57b271cd-->
- `test_providers.py` — Tests the render providers' request building for image and video models, including validation and rejections. <!--hash:14ade5cf-->

## backend/tests/sandbox/

- `fake_computer.py` — A computer with a home network, Docker, Tailscale and an internet of its own in a throwaway network namespace, for `test_routes.py`. <!--hash:061430ac-->
- `open_operations.c` — Lists the operations that this macOS's sandbox knows, and which of them are open to a process; built and run by test_mac_sandbox.py on a Mac. <!--hash:abf2513c-->
- `test_command.py` — Tests construction of the sandbox launch command: limits, network, mounts and environment settings. <!--hash:31d5b2d1-->
- `test_hand_over.py` — Tests how a run gets the open folders of its mounts, and that what a killed backend left of it is removed. <!--hash:cec8b011-->
- `test_hostproxy.py` — Tests the sandbox host proxy: which destinations it connects to, its socket permissions and reached-site reporting. <!--hash:b68d58e1-->
- `test_limits.py` — Tests parsing and bounds checking of sandbox resource limits such as memory, CPUs, tasks and scratch space. <!--hash:141fcfcc-->
- `test_literal_text.py` — Tests, in the real sandbox, that arguments, environment values and folder names arrive as they are, also with what systemd would expand. <!--hash:2898a64e-->
- `test_localrelay.py` — Tests the local relay that pipes sandboxed runs to their own local service addresses through unix sockets. <!--hash:837c2e65-->
- `test_mac_parts.py` — Tests the Mac sandbox parts that need no Mac: profile text, address rules, proxy, watcher, cleanup and callers. <!--hash:aef6de7b-->
- `test_mac_sandbox.py` — Attacks the real sandbox on a Mac: files, processes, network, limits, leftovers and callers; skipped elsewhere. <!--hash:fad1973b-->
- `test_mount_attacks.py` — Attacks the real sandbox with nested and swapped folders, and compares runs with and without a folder. <!--hash:f4f2c635-->
- `test_mount_links.py` — Attacks the real sandbox with links put in place of mounted folders while runs start, and when an App starts again. <!--hash:913f6397-->
- `test_paths.py` — Tests which folders the sandbox refuses to mount, such as the home directory, the repo and system paths. <!--hash:aa40d3c8-->
- `test_real_sandbox.py` — Runs the real sandbox on this machine to check isolation, limits and cleanup; skipped where the sandbox cannot start. <!--hash:0bcd9c94-->
- `test_routes.py` — Tests what networked code reaches, with real connections, on a fake computer with usual and with odd routes. <!--hash:9260bf7c-->
- `test_security_review_sockets.py` — Tests that /tmp and a folder with a socket are refused, and why, in the real sandbox. <!--hash:19c60ffd-->

## backend/tests/services/

- `__init__.py` — Empty package marker that makes the services test folder importable. <!--hash:e69de29b-->
- `test_catalog.py` — Tests loading the shared and local service catalogs, with local entries overriding shared ones. <!--hash:182336a0-->
- `test_local.py` — Tests parsing and refusal rules for local service addresses and the labels for where a service runs. <!--hash:87f8b589-->
- `test_providers.py` — Tests service provider entries and how services resolve their provider keys and GPU specifications. <!--hash:3dee1e70-->
- `test_server_addresses.py` — Tests the rules for server service addresses: which networks are allowed and which ports are reserved. <!--hash:56148dda-->
- `test_sites.py` — Tests the allowed-site pattern rules, rejecting bad wildcards and matching subdomains but not the apex domain. <!--hash:e8dca35f-->
- `test_store.py` — Tests saving service entries to the shared and local catalog files, including drift checks and edit errors. <!--hash:1b784940-->

## backend/tests/serving/

- `test_manager.py` — Tests the serving manager that runs a workflow's services: their events, crashes and shutdown when the run ends. <!--hash:58a09d9e-->
- `test_podman.py` — Tests the Podman container arguments: loopback-only port binding, no-new-privileges, memory and CPU limits. <!--hash:0748b0eb-->
- `test_podman_volumes.py` — Tests Podman volume creation, existence checks, size and removal through a fake Podman wrapper. <!--hash:63322c34-->
- `test_proxy.py` — Tests the reach proxy that forwards bytes to a served service and counts each connection. <!--hash:5e7ab77e-->
- `test_restart.py` — Tests restarting a served service behind the same proxies while keeping the run's hold in place. <!--hash:ba4e0d87-->

## backend/tests/shell/

- `test_handoffs.py` — Tests shell handoffs: commands the Operator hands the owner to run in a PTY only after a bare Enter. <!--hash:763ec225-->
- `test_lock.py` — Tests the shell lock: password handling, unlocking and the failure limits that lock out repeated attempts. <!--hash:a11cfdfc-->

## backend/tests/store/

- `test_incidents.py` — Tests the incident store: one live incident per workflow, attempt counting and fix-pending state. <!--hash:6abadf2e-->
- `test_node_tests_store.py` — Tests the store for node test records, covering status updates, open counts and reached-host results. <!--hash:fd997db0-->
- `test_operator_settings.py` — Tests per-workflow Operator settings defaults, mode changes and the migration of an older database. <!--hash:3cdc03fe-->
- `test_push_store.py` — Tests the run store's push tokens and notify_phone switch, including rename and the old-database migration. <!--hash:88d2ddad-->
- `test_runs.py` — Tests the run store: creating runs, reading run snapshots and recording run events. <!--hash:d86a5675-->
- `test_runs_operator.py` — Tests the run store's Operator-related records such as sessions and wake-related run data. <!--hash:79f56289-->
- `test_secrets.py` — Tests the secret store: owner-only file permissions, set, get and delete, and rejection of bad names. <!--hash:e359dde0-->
- `test_super_reviews_store.py` — Tests the run store's reviews table, held pages and the queries the dogs-out switch uses. <!--hash:676bc275-->
- `test_ticket_preview.py` — Tests the ticket preview address rules that accept only the exact preview URL pattern for a ticket. <!--hash:2abc84c6-->
- `test_tickets.py` — Tests the ticket store: filing tickets, unique numbering, file layout and revision history. <!--hash:18262354-->
- `test_volumes.py` — Tests the volume record that maps each workflow storage to a unique volume name and survives reloads. <!--hash:18bc0e3c-->
- `test_webhooks_store.py` — Tests webhook signing and the webhook store that saves, lists and retrieves webhook entries. <!--hash:c77b1d2a-->
- `test_workflows.py` — Tests the workflow store: creating workflows with a goal node, saving, loading and listing them. <!--hash:fc031b9d-->

## backend/tests/transcript/

- `test_entries.py` — Tests for transcript entry cleaning, cutting and titles <!--hash:a439ebb1-->
- `test_transcript_claude.py` — Tests for the Claude Code session parser and follower, on made-up session lines <!--hash:73bbb507-->
- `test_transcript_codex.py` — Tests for Codex items as entries and the list kept in step with a thread, on made-up items <!--hash:4eeb91c9-->
- `test_transcript_opencode.py` — Tests for OpenCode messages as entries and the list kept in step with a session, on made-up messages <!--hash:a21290f2-->
- `test_transcript_store.py` — Tests for the transcript store <!--hash:e27bdf71-->

## backend/tests/tv/

- `test_feed.py` — Tests the TV feed's filters: which bus payloads and run events pass, and ports for each node. <!--hash:42549fa7-->
- `test_feed_media.py` — Tests the TV feed's inline previews: which Display refs count, one JPEG per file before the message naming it, handed files, and no media in url mode. <!--hash:4ab8a2e2-->

## backend/tests/voice/

- `fake_worker.py` — Stand-in transcription worker that answers by file name, used to test the voice transcriber without a model. <!--hash:b15fdeb9-->
- `test_service_client.py` — Tests for ServiceTranscriber with a mock transport, and for which transcriber the app picks. <!--hash:f4c7e616-->
- `test_transcriber.py` — Tests the transcriber client: returned text, worker reuse, timeouts and error handling against the fake worker. <!--hash:ed18978d-->

## config/

- `external-resources.yaml` — Shared, committed list of paid services and providers that workflows can use and price, with commented format notes. <!--hash:333b9569-->
- `models.yaml` — Shared, committed list of LLM providers, their key names and addresses, and per-token model prices. <!--hash:60172727-->

## docs/guide/

- `approvals.md` — User guide explaining which Operator-written code and proposals the owner must approve before they run, and where they arrive. <!--hash:53d5351b-->
- `codespaces.md` — User guide for GitHub Codespaces: the Codespace node, Preview, costs, setup, cleanup and the old Claude token. <!--hash:8e7c977e-->
- `deployer.md` — User guide for deploying built packages to a Linux server or this machine, including server setup and the deploy command. <!--hash:9f0b42f5-->
- `example-workflow.md` — Walkthrough of the bundled example-loop workflow, its nodes and the expected run result, using the fake provider. <!--hash:abc9c6e0-->
- `gestures.md` — User guide for starting and stopping desktop hand gestures by phone voice, the camera states and refusal messages. <!--hash:99125159-->
- `install.md` — User guide for the one-command installer: each step, the sudo commands, upgrade, uninstall and the supported systems. <!--hash:d4a0ba77-->
- `limits.md` — User guide for per-workflow spending budgets and ceilings, how runs are stopped and how the owner is alerted. <!--hash:36f69c48-->
- `mobile-app.md` — Guide to the phone app: sign-in, voice and its two transcription modes, answering waiting nodes on a card, per-workflow notifications, shell-password rules, proposals, tickets, files, TV cast and Settings. <!--hash:33d1ed89-->
- `node-library.md` — User guide for the reusable node library: versions, saving, packages, paid services, limits, registry names and special nodes. <!--hash:c9a4fd35-->
- `operator.md` — User guide for the Operator, the per-workflow agent session: its agent choice, OpenCode key proxy, spending cap and OS user. <!--hash:91586d17-->
- `overview.md` — Introductory overview of TeamAI for new readers: who it is for, how it is built and its safety model. <!--hash:a75873b0-->
- `packages.md` — User guide for packages: what a workflow must contain to be packaged for headless server use, and how to build one. <!--hash:860dfb69-->
- `phone-access.md` — User guide for reaching the TeamAI interface from a phone through Tailscale, including device approval and the public address setting. <!--hash:9baa87be-->
- `phone-voice.md` — User guide for talking to an Operator by voice from a phone: recording, menus, replies and transcription. <!--hash:229b15e0-->
- `routine-prompt.md` — Saved prompt text for the scheduled build routine that TeamAI fires, with notes on why it is worded that way. <!--hash:95a600fd-->
- `runpod.md` — User guide for renting RunPod GPU pods from nodes: provider and service setup, price ceilings and the node functions. <!--hash:16e35087-->
- `secrets.md` — User guide for how secrets are stored, shared by name, scoped to nodes and masked in logs and outputs. <!--hash:162265b5-->
- `security.md` — Trust model guide covering the code sandbox, its limits and view, file and network rules, expression safety and authentication. <!--hash:2e99b9e8-->
- `services.md` — User guide for paid services: how they are defined, priced, keyed and shared or kept on this machine. <!--hash:0d19e3ba-->
- `settings.md` — User guide for the Settings window tabs, including the Models tab, provider keys, local providers and the two model files. <!--hash:9fa61387-->
- `setup-and-run.md` — Setup and run guide: prerequisites, sandbox requirements, installation, environment keys and how to start TeamAI. <!--hash:0569788a-->
- `story.md` — Explains why TeamAI was started and records the problems hit during its build and the changes they caused. <!--hash:fe88e567-->
- `telegram.md` — Setup and use guide for the owner's Telegram bot, covering pairing, operator messages and escalation pages. <!--hash:efad83a5-->
- `tickets.md` — Guide to reading Operator tickets and sending them to Claude as GitHub issues, with the required repository setup. <!--hash:d2c882da-->
- `webhooks.md` — Guide to making webhooks that start workflow runs, including the signed POST format and response rules. <!--hash:0ec5466c-->

## docs/superpowers/

- `followups.md` — Backlog of open follow-up items found after stages merged, not yet planned into work. <!--hash:db90551e-->

## docs/superpowers/plans/

- `2026-10-25-harness-canvas-stage1.md` — Implementation plan for the first canvas stage: graph editing, dataflow runs, and live run events. <!--hash:dc6bf103-->
- `2026-10-26-harness-canvas-stage2a-operator-core.md` — Implementation plan for the Operator core: identity tokens, operator modes, wake queue and terminal pane. <!--hash:9f698281-->
- `2026-10-26-harness-canvas-stage2b-away-mode.md` — Implementation plan for away mode: Guard stops, Telegram escalation, remote token and a separate Operator OS user. <!--hash:bf3b4888-->
- `2026-10-27-harness-canvas-node-library.md` — Implementation plan for the owner-approved node library with code and write gates and LLM tool calls. <!--hash:bc9cb192-->
- `2026-10-28-harness-canvas-display-and-tickets.md` — Implementation plan for the Display node and the read-only operator ticket store and window. <!--hash:99151a7b-->
- `2026-10-28-harness-canvas-phone-voice.md` — Implementation plan for speaking to an Operator from the phone, with transcription and reply capture. <!--hash:2d411ada-->
- `2026-10-28-harness-canvas-ticket-review.md` — Implementation plan for editing, returning and sending tickets to Claude through GitHub issues and pull requests. <!--hash:e0d00e73-->
- `2026-10-29-codespace-node.md` — Implementation plan for a node and ticket previews that run commands in GitHub Codespaces with cleanup limits. <!--hash:b616dfbb-->
- `2026-10-29-operator-cloud-build.md` — Implementation plan for plan tickets that the owner approves in stages before a cloud build opens a pull request. <!--hash:63c8d596-->
- `2026-10-30-operator-repos.md` — Implementation plan giving the Operator a shared local folder of git repos that the owner can clone and pull. <!--hash:56c81395-->
- `2026-10-30-workflow-rename.md` — Implementation plan for renaming a workflow and moving its stored rows, tickets and library data to the new name. <!--hash:29d70896-->
- `2026-10-31-code-sandbox.md` — Implementation plan for running workflow code in a bubblewrap sandbox with resource limits and a Storage node. <!--hash:e96628ca-->
- `2026-11-01-paid-video-render-node-seedance-and-wan.md` — Implementation plan for a paid video render node that quotes its price before the owner approves the spend. <!--hash:e037800f-->
- `2026-11-15-operator-channel-startup-grace.md` — Implementation plan holding the Operator's wake feed for a short startup grace so early wakes are not lost. <!--hash:a726f96a-->
- `2026-11-16-codex-operator.md` — Implementation plan for running Codex as a workflow's Operator through a local app server and a terminal pane. <!--hash:20a47611-->
- `2026-11-16-opencode-key-proxy.md` — Implementation plan for a loopback proxy that lets OpenCode Operators call providers without holding the real keys. <!--hash:c793b80d-->
- `2026-11-16-operator-agents.md` — Implementation plan for an agent adapter interface so each workflow's Operator can be Claude Code or OpenCode. <!--hash:1ea93a1d-->
- `2026-11-16-remove-setup-2a.md` — Implementation plan removing the old owner-user Operator mode so the Operator always runs as its own OS user. <!--hash:5e91ce96-->
- `2026-11-17-settings-models.md` — Implementation plan for the Settings window managing model catalogs, provider keys and prices without restarts. <!--hash:86deb8cc-->
- `2026-11-18-paid-services.md` — Implementation plan for pricing paid non-LLM services and reporting their usage into run costs. <!--hash:7b0a99f4-->
- `2026-11-18-run-budget.md` — Implementation plan for per-run budgets and ceilings, RunPod pod lifecycle and billing, and run history. <!--hash:35fcfe86-->
- `2026-11-19-local-services.md` — Implementation plan for listing local network services once in Settings so nodes reach them through a relay. <!--hash:2627c131-->
- `2026-11-19-master-nodes.md` — Implementation plan for grouping canvas nodes into boxes that can be tested and published as master nodes. <!--hash:d35db214-->
- `2026-11-19-node-registry.md` — Implementation plan for the library node registry that files nodes under family and variant names. <!--hash:7a190b53-->
- `2026-11-19-node-tests.md` — Implementation plan for sandboxed single-node tests the Operator runs before a node proposal is approved. <!--hash:dafd05fa-->
- `2026-11-19-test-storage.md` — Implementation plan for letting node tests read owner Storage folders read-only after owner approval. <!--hash:cebde9fa-->
- `2026-11-20-service-nodes.md` — Implementation plan for Docker and App service nodes whose runs stay live while the service runs. <!--hash:17a88522-->
- `2026-11-21-box-agents.md` — Implementation plan for per-box Claude Code subagents under owner-approved permission profiles. <!--hash:9d64041f-->
- `2026-11-22-agent-steps.md` — Implementation plan for agent step nodes that hand inputs to an Operator subagent and return its answer. <!--hash:0ef0b2fb-->
- `2026-11-22-packager.md` — Implementation plan for packaging a saved workflow into a standalone versioned archive that runs headless. <!--hash:74ed15f1-->
- `2026-11-22-webhooks.md` — Implementation plan for signed webhook rows, the public hooks route, and webhook-started runs. <!--hash:aa9a479b-->
- `2026-11-23-deployer.md` — Implementation plan for deploying and managing packages on SSH servers and the local machine through a root-owned command. <!--hash:ee55fefa-->
- `2026-11-24-operator-files-and-shell.md` — Implementation plan for Operator-handed files, owner terminal handoffs, HTML Display output and device approval. <!--hash:f0d0649a-->
- `2026-11-24-voice-activated-webcam-gestures-for-the.md` — Implementation plan for starting desktop webcam hand gestures by voice and applying them to the canvas. <!--hash:a0d0f858-->
- `2026-11-27-docker-volumes.md` — Implementation plan for Docker service nodes mounting Storage as persistent Podman volumes owned by the owner. <!--hash:400ee259-->
- `2026-12-01-server-services-and-folders.md` — Implementation plan for packages using services and read-only folders listed per deploy server. <!--hash:02f9174c-->
- `2026-12-03-super-operator-part-1-eyes-hands-guide.md` — Implementation plan for the super-operator's read access, file and command handoffs, memory folders and guide. <!--hash:3973821f-->
- `2026-12-04-super-operator-part-2-failed-runs.md` — Implementation plan for counting failed-run attempts per workflow and escalating to the owner after three. <!--hash:412cd211-->
- `2026-12-04-super-operator-part-3-dogs-out.md` — Implementation plan for super-operator part 3: the dogs-out switch, the reviewer and the mechanical scan. <!--hash:2784c712-->
- `2026-12-06-mobile-app-backend.md` — Implementation plan, part 1 of the phone app: backend routes for app sign-in, clip-to-text, text-to-session and the super-operator from a paired device. <!--hash:9a96c826-->
- `2026-12-06-mobile-app.md` — Implementation plan, part 2 of the phone app: the Expo app in mobile/, screen by screen. <!--hash:66700433-->
- `2026-12-11-tv-cast.md` — Implementation plan for casting a workflow's live canvas to a TV: TV tokens and feed, the TV page, phone relay and Cast button, and nginx. <!--hash:56e67215-->
- `2026-12-12-tv-camera-tools.md` — Implementation plan for the Operator TV camera tools: camera state and name matching, camera routes and feed message, MCP tools with list_changed, the TV view and last run panel, docs. <!--hash:c252a18a-->
- `2026-12-16-phone-answers.md` — Implementation plan for answering waiting nodes on the phone: backend waits route, push tokens and switch, Expo sender, phone card, Display media, dictation, notifications and owner setup docs. <!--hash:c249f540-->
- `2026-12-19-phone-transcript.md` — Implementation plan for the phone conversation view: entries and store, readers for Claude Code, OpenCode and Codex, the feeds, and the phone panes. <!--hash:0daf0532-->
- `2026-12-22-curl-installer-vm-results.md` — Results of trying the curl installer on clean virtual machines: what was run, found and left open. <!--hash:b1db1593-->
- `2026-12-22-curl-installer.md` — Implementation plan for the one-command installer: first stage, walkthrough, upgrade, uninstall, release files and clean-machine tests. <!--hash:ee052f90-->
- `2026-12-31-remove-codespace-build.md` — Implementation plan for removing the Codespace build route and the saved Claude token, with a one-time notice. <!--hash:80a52e70-->
- `2027-01-01-security-fixes.md` — Plan of the 0.5.1 security fixes, one task per group of findings. <!--hash:db730c38-->

## docs/superpowers/specs/

- `2026-10-25-agentic-harness-canvas-design.md` — Design spec for the agentic workflow canvas: intent, goals and the first-stage graph and run model. <!--hash:1f667690-->
- `2026-10-26-harness-canvas-stage2-operator-design.md` — Design spec for the resident Operator session per workflow, its wakes, modes and away-mode safety. <!--hash:31ce4036-->
- `2026-10-27-harness-canvas-node-library-design.md` — Design spec for the shared node library, operator-built nodes, approval gates and LLM tool calls. <!--hash:3d5f4fe3-->
- `2026-10-28-harness-canvas-display-and-tickets-design.md` — Design spec for the built-in Display node and the operator ticket system for harness changes. <!--hash:87ffa966-->
- `2026-10-28-harness-canvas-phone-voice-design.md` — Design spec for talking to a workflow's Operator from the phone by voice with spoken replies. <!--hash:e16fd89d-->
- `2026-10-28-harness-canvas-ticket-review-design.md` — Design spec for owner review of operator tickets and sending them to Claude sessions through GitHub. <!--hash:1e618074-->
- `2026-10-29-codespace-node-design.md` — Design spec for a node and build route that run work in GitHub Codespaces, including branch previews. <!--hash:eb9aa308-->
- `2026-10-29-operator-cloud-build-design.md` — Design spec for the Operator writing a feature design and plan with the owner, then a cloud session building it. <!--hash:a1b58a1c-->
- `2026-10-30-operator-repos-design.md` — Design spec for a local folder of git repos the Operator creates and the owner clones through a sudo rule. <!--hash:7b115964-->
- `2026-10-30-workflow-rename-design.md` — Design spec for renaming a workflow in place while moving every record keyed on its old slug. <!--hash:10fce2fe-->
- `2026-10-31-code-sandbox-design.md` — Design spec for sandboxing workflow code with resource limits, no owner-file access, and a Storage node. <!--hash:8e201672-->
- `2026-10-31-paid-video-render-node-seedance-and-wan-design.md` — Design spec for a paid video render node with provider pricing, a quote before approval, and run ledgers. <!--hash:8cc10e56-->
- `2026-11-16-codex-operator-design.md` — Design spec for running Codex as an Operator on a ChatGPT subscription, retiring the old 2a mode, and an OpenCode key proxy. <!--hash:ab00d5a4-->
- `2026-11-16-operator-agents-design.md` — Design spec for an agent adapter letting the Operator run as Claude Code or OpenCode on any provider. <!--hash:6b13c372-->
- `2026-11-17-settings-models-design.md` — Design spec for a Settings window where the owner manages providers, keys, models and prices without restarts. <!--hash:aa835a63-->
- `2026-11-18-paid-services-design.md` — Design spec for pricing paid non-LLM services in Settings and counting their use in run costs. <!--hash:d9e3e912-->
- `2026-11-18-run-budget-design.md` — Design spec for per-run budgets and ceilings and for stopping and billing RunPod pods reliably. <!--hash:20fc2356-->
- `2026-11-19-local-services-design.md` — Design spec for listing local network services once so nodes reach them through a relay, not hard-coded addresses. <!--hash:2403d159-->
- `2026-11-19-master-nodes-design.md` — Design spec for grouping canvas nodes into boxes that can be tested and published as reusable master nodes. <!--hash:f0449a98-->
- `2026-11-19-node-registry-design.md` — Design spec for the node registry, node tests and master nodes that let the Operator reuse and verify nodes. <!--hash:4839b85d-->
- `2026-11-20-box-agents-services-skills-design.md` — Design spec for box agents, long-running service nodes and agent steps under owner-approved permission profiles. <!--hash:1b2368af-->
- `2026-11-22-webhooks-packages-deploys-design.md` — Design spec for signed webhooks, packaging workflows as standalone archives, and deploying them to servers. <!--hash:62107ddd-->
- `2026-11-23-deployer-design.md` — Design spec for the Deployed settings tab that installs and manages packages on SSH servers and this machine. <!--hash:c5b822b4-->
- `2026-11-24-operator-files-and-shell-design.md` — Design spec for Operator-handed files and commands, HTML Display output, and device approval for remote sign-in. <!--hash:8b5f51e8-->
- `2026-11-24-voice-activated-webcam-gestures-for-the-design.md` — Design spec for starting desktop webcam hand gestures by phone voice and using them to control the canvas. <!--hash:5bc0dda9-->
- `2026-11-27-docker-volumes-design.md` — Design spec for Docker service nodes mounting Storage as persistent volumes so service data survives restarts. <!--hash:75cbb640-->
- `2026-12-01-server-local-services-design.md` — Design spec for per-server service and folder lists so packages on deploy servers can reach their dependencies. <!--hash:9e62feb5-->
- `2026-12-03-super-operator-supervisor-design.md` — Design spec for the super-operator as supervisor of all workflows, with run visibility and owner-delegated approvals. <!--hash:cea4c17f-->
- `2026-12-06-mobile-app-design.md` — Design for the TeamAI phone app: Operator pane with voice, super-operator pane, proposals, tickets, files and settings. <!--hash:158237ba-->
- `2026-12-11-tv-cast-design.md` — Design for casting the live, view-only canvas from the phone app to a Chromecast or Google TV, by phone relay or direct. <!--hash:1c8ee5a4-->
- `2026-12-12-tv-camera-tools-design.md` — Design spec for the Operator tools that move the cast TV's camera: focus a node with its last run panel, zoom out, open a box, go back, and run from a node again. <!--hash:ed5b95f0-->
- `2026-12-16-phone-answers-design.md` — Design spec for answering waiting Human input, Picker and Display nodes on a full-screen phone card, with a waiting mark in the workflow list and per-workflow Expo push notifications. <!--hash:cf9c8e33-->
- `2026-12-19-phone-transcript-design.md` — Design spec for showing an Operator's or Super's conversation as wrapped text on the phone, with tool calls in a row on one line and the live terminal a tap away. <!--hash:881136cb-->
- `2026-12-22-curl-installer-design.md` — Design spec for a one-command installer that sets up TeamAI, the Operator's subscription, Tailscale, voice, the terminal password and phone pairing. <!--hash:4e1284a6-->
- `2026-12-31-claude-cloud-session-node-design.md` — Draft design, on hold until Anthropic answers, for a project list and a node that starts a claude.ai/code session. <!--hash:56f2a636-->
- `2026-12-31-remove-codespace-build-design.md` — Design spec for removing the Codespace build route and the saved Claude token. <!--hash:84d5bdcc-->
- `2027-01-01-browser-sign-in-design.md` — Design of the browser sign-in that other ports of the computer cannot use. <!--hash:1cdfa908-->

## docs/superpowers/spikes/

- `2026-11-16-codex-2b.md` — Spike record of running the Codex app server as the Operator user, covering setup, login and transport checks. <!--hash:a51be607-->
- `2026-12-19-transcripts.md` — Spike: what Claude Code session files record per case, parentUuid chains, status file, menu screens <!--hash:068dc906-->

## frontend/

- `.gitignore` — Git ignore rules for the frontend folder covering build output, dependencies, logs and editor files. <!--hash:a547bf36-->
- `.oxlintrc.json` — Lint configuration for the frontend, enabling React hook and component export rules. <!--hash:6fa991da-->
- `index.html` — HTML entry page that loads the React app into the root element and sets the page title. <!--hash:3b45f2b4-->
- `package.json` — Frontend package manifest declaring the React app's scripts, runtime dependencies and build steps. <!--hash:450935f4-->
- `tsconfig.app.json` — TypeScript compiler settings for the frontend app and its test sources. <!--hash:9705b950-->
- `tsconfig.json` — Root TypeScript project file that references the app and node tsconfig files, compiling nothing itself. <!--hash:1ffef600-->
- `tsconfig.node.json` — TypeScript settings for the Vite config file, with strict unused-code checks and Node module resolution. <!--hash:d0394fc8-->
- `tv.html` — HTML entry page of the TV build: loads the Cast receiver framework and the TV page into the root element. <!--hash:f68c15a0-->
- `vite.config.ts` — Vite dev and build config: React plugin, MediaPipe gesture WASM serving, dev port and API proxies to the backend. <!--hash:2ca5a2ea-->
- `vite.tv.config.ts` — Vite build config of the TV page: `tv.html` built under the `/tv/` base into `dist-tv`. <!--hash:5f8445fa-->
- `vitest.config.ts` — Vitest config for frontend tests: jsdom environment, global test APIs, and the shared test setup file. <!--hash:73776d3c-->

## frontend/public/assets/gestures/

- `THIRD_PARTY_NOTICES.md` — Third-party license notices for the bundled MediaPipe hand-gesture runtime and model files. <!--hash:343098a1-->

## frontend/scripts/

- `prepare-gesture-model.d.mts` — Type declarations for the script that fetches and verifies the hand-gesture model file. <!--hash:f2c5a1b4-->
- `prepare-gesture-model.mjs` — Build step that downloads and checksum-verifies the MediaPipe hand-gesture model before dev and build. <!--hash:37df7221-->

## frontend/src/

- `App.tsx` — Root React component that wires the canvas, panels, dialogs and phone view together. <!--hash:fa13a01e-->
- `main.tsx` — Frontend entry point that mounts the React application into the page root <!--hash:ea13b2d3-->
- `theme.css` — Global stylesheet defining the color theme variables and base body styles for the frontend. <!--hash:e377951e-->
- `types.ts` — Shared TypeScript types mirroring the backend API shapes for nodes, ports, runs and workflows. <!--hash:ebe9c282-->

## frontend/src/api/

- `client.ts` — Typed HTTP client for every backend API route, with error handling and shared request types. <!--hash:3f66755d-->
- `fileQueue.ts` — Queue that delays file downloads until canvas data loads and limits how many run at once. <!--hash:0db177a3-->
- `mediaResolver.test.ts` — Tests the client's TV hooks: the media resolver, read-only mode refusing every owner-API call unsent, and the TV data override. <!--hash:bedb5759-->
- `signIn.ts` — This browser's page key and media key: signs calls, sockets and file addresses. <!--hash:41fe11dd-->
- `ws.ts` — WebSocket client that streams run and workflow events to the frontend with reconnect handling. <!--hash:1d04e8d9-->

## frontend/src/components/

- `Attribution.tsx` — Footer component showing the required author attribution link under the AGPL additional terms. <!--hash:b37cf75a-->
- `BoxView.tsx` — Read-only view for opening a box node to inspect the nodes inside it; draws them with store/boxFlow. <!--hash:1210cd40-->
- `BudgetPing.tsx` — Run panel bar asking the owner whether to keep a run going after its budget is reached. <!--hash:2e954d57-->
- `Canvas.tsx` — Main React Flow canvas that draws workflow nodes and edges and handles editing interactions. <!--hash:3c6811e0-->
- `CanvasGestures.tsx` — Connects the webcam gesture controller to the active canvas, polling commands and applying gesture actions. <!--hash:90c52cb1-->
- `CanvasMenu.tsx` — Right-click and long-press menu of workflow commands such as rename, export, delete and grouping. <!--hash:42cb0c51-->
- `CodeEditor.tsx` — Monaco-based code editor component used for editing node code with insert and read-only support. <!--hash:e466e847-->
- `CodespacesDialog.tsx` — Settings panel for the optional, write-only GitHub token for Codespaces. <!--hash:33f7cbaa-->
- `DeployApproval.tsx` — Approval view for deploy, update, settings push and remove proposals, with their one-line titles. <!--hash:d776aa2a-->
- `DeviceWaiting.tsx` — Waiting screen shown in place of the app until the owner allows or denies this device. <!--hash:66097bcb-->
- `DisplayWindow.tsx` — Floating windows that render Display node values as markdown, HTML, images or clips. <!--hash:88a0ac07-->
- `DogsBadge.tsx` — Badge shown in the top bar and phone header while the dogs-out switch is on. <!--hash:ab678b91-->
- `FloatingWindow.tsx` — Reusable draggable floating window component layered above the canvas for panels and previews. <!--hash:7df1b59e-->
- `GitHubDialog.tsx` — Settings panel for the write-only GitHub token and default ticket authorization mode. <!--hash:36b0f6c7-->
- `HtmlFrame.tsx` — Sandboxed iframe that shows an HTML page with a content security policy and no network access. <!--hash:d6c59b2c-->
- `HumanInputDialog.tsx` — Dialog and inline form that collects a value the run is waiting for from the owner. <!--hash:b3995e06-->
- `Inspector.tsx` — Side panel for editing a selected node's config, last run, history and notes. <!--hash:276bedeb-->
- `Library.tsx` — Node palette that lists library and built-in nodes grouped by family for dragging onto the canvas. <!--hash:edd70016-->
- `LibraryView.tsx` — Library window listing node versions, showing each version's code or its diff against the version a proposal replaced <!--hash:272dc2d5-->
- `LimitBanner.tsx` — Non-dismissable canvas banner warning that a workflow has paid nodes but no budget or spending ceiling <!--hash:89568456-->
- `LoginNeeded.tsx` — Placeholder page shown when the owner is not signed in, pointing to the login script <!--hash:0f0057bd-->
- `Markdown.tsx` — Component that renders a text string as sanitized markdown HTML <!--hash:7a8a29ca-->
- `ModelDetails.tsx` — Panel under the model field showing a model's prices, provider key state and editable price inputs <!--hash:d33fd59e-->
- `NetworkLines.tsx` — Builds and renders the network-access lines shown in approval surfaces for nodes that ask for the network <!--hash:d8f4a2d2-->
- `OutputView.tsx` — Displays one node output value, loading the full stored value on demand when it is a blob reference <!--hash:dccf2c5e-->
- `Proposals.tsx` — Proposals window where the owner reviews, approves or rejects proposed node code, services and deployments <!--hash:22c8374a-->
- `RoutineDialog.tsx` — Settings panel that configures the scheduled routine which builds approved plans, with a write-only token field <!--hash:884d984e-->
- `RunPanel.tsx` — Bottom run panel with tabs for timeline, log, outputs, cost and history of the current run <!--hash:1717e5f8-->
- `SandboxNotice.tsx` — Top-bar notice that appears when code or network nodes cannot run on this machine <!--hash:d307c3be-->
- `SaveToLibrary.tsx` — Dialog that publishes a Python node's code as a reusable library node and converts the node to it <!--hash:532771fa-->
- `SchemaForm.tsx` — Renders a JSON-schema based settings form, mapping each schema field to its matching input widget <!--hash:1b823237-->
- `SecretFields.tsx` — Write-only fields for saving secret values, which are never shown again once stored <!--hash:69e265cd-->
- `ServiceDetails.tsx` — Node-side card for a service showing its key state and an editable price for that service <!--hash:c3858d51-->
- `StorageSettings.tsx` — Settings form for a Storage node choosing where its files live: managed, a local folder or a server <!--hash:36507117-->
- `SuperOperator.tsx` — Owner's super-operator control panel listing Operators, their states and incident notes; asks another device for the shell password. <!--hash:99b64041-->
- `TelegramDialog.tsx` — Settings panel for connecting the Telegram bot, showing its status and saving its token <!--hash:2cc50d55-->
- `TerminalPane.tsx` — Floating terminal pane that attaches to the Operator's session and shows its scrollback <!--hash:8238f1f2-->
- `TestResults.tsx` — Displays the checks, reached nodes and written values of a node test record with folded long values <!--hash:90225b17-->
- `Tickets.tsx` — Tickets window listing open tickets and plan approvals that wait for the owner, with their revisions <!--hash:e708b01b-->
- `Toasts.tsx` — Stack of transient status messages shown in a corner until dismissed by a click <!--hash:c05060bd-->
- `TokenNotice.tsx` — One-time notice above the canvas that a Claude token saved by an older version was deleted, closed with OK. <!--hash:b97c7971-->
- `TopBar.tsx` — Top bar of the canvas with the workflow picker, run timer, file, ticket, Operator and settings controls <!--hash:acb31bd1-->
- `WorkflowPicker.tsx` — Top-bar menu that lists all workflows with live ones first and opens, renames or deletes them <!--hash:6262dfc8-->
- `WriteApprovalDialog.tsx` — Dialog where the owner approves or denies a node's pending write, showing its config and reason field <!--hash:b38466b5-->
- `XtermView.tsx` — Reusable xterm terminal in a box, exposing write, resize and fit controls to its owner <!--hash:d667e2b6-->
- `copyText.ts` — Copies text to the clipboard, falling back to the older copy command on plain-http addresses <!--hash:eb653d03-->
- `fields.tsx` — Input widgets for schema-driven settings fields such as text, enums, models, prompts and code <!--hash:2f54a5de-->
- `isEditable.ts` — Predicate that tells whether a key event belongs to a text field, editor, terminal or window <!--hash:df98b572-->
- `lineDiff.ts` — Computes a line-by-line diff between two texts for side-by-side code comparison <!--hash:716ba125-->
- `markdown.ts` — Safe markdown renderer for ticket and display text, with raw HTML and images stripped <!--hash:aa4cb73e-->
- `menuHooks.ts` — Hooks that close a floating menu on outside press or Escape and keep it inside its window <!--hash:fea6904c-->
- `monacoSetup.ts` — Configures the Monaco code editor to load from local bundles so it works offline <!--hash:23aff2cc-->
- `workflowActions.ts` — Workflow actions such as open, create, rename, delete, export and open run, with toast feedback <!--hash:f6a75a86-->

## frontend/src/components/edges/

- `HarnessEdge.tsx` — Canvas edge component that draws forward edges as beziers and back-edges as visible loops <!--hash:b580f0f8-->
- `path.ts` — Edge geometry helpers that decide when an edge loops back and compute its rounded loop path <!--hash:b4e2e12a-->

## frontend/src/components/files/

- `FileWindow.tsx` — Floating window that shows one handed file as markdown, text, HTML or image <!--hash:94d94583-->
- `FilesButton.tsx` — Top-bar Files button that lists handed files and opens their windows, hidden on phones <!--hash:5c31fb79-->
- `FilesModal.tsx` — Dropdown list of handed files, newest first, where picking one opens its window <!--hash:4275c6bf-->

## frontend/src/components/nodes/

- `BaseNode.tsx` — Base card component for a canvas node, drawing its ports, body and summary text <!--hash:630b31fe-->
- `BoxPort.tsx` — A box input or output port node, drawn on a box inside view (desktop BoxView and the TV). <!--hash:724353b0-->
- `NodeNotices.tsx` — Shows notices on a canvas node, such as library types pinned inside its graph <!--hash:6c74de15-->
- `OperatorBody.tsx` — Operator-specific controls inside the Operator node card: start, stop, mode, agent and cap <!--hash:968b463b-->
- `RunValue.tsx` — Popover on a node that shows its run value as syntax-coloured JSON <!--hash:4431704c-->

## frontend/src/components/phone/

- `Choices.tsx` — Phone footer that sends one keypress per choice of the operator's on-screen selection menu <!--hash:d32c4402-->
- `DisplayButton.tsx` — Phone button that opens Display node windows, listing them when there are several <!--hash:16bea461-->
- `PhoneView.tsx` — Phone layout showing the Operator's read-only terminal with picker, choices, replies and recorder <!--hash:f5028137-->
- `Recorder.tsx` — Phone voice recorder that captures a clip, previews it and sends it to the Operator <!--hash:29bb7452-->
- `Replies.tsx` — Phone list of Operator replies that reads new ones aloud and remembers which were heard <!--hash:e6dbde13-->
- `StorageButton.tsx` — Phone button that opens Storage node file windows, listing them when there are several <!--hash:30494690-->
- `menu.ts` — Parses Claude Code's numbered selection menu from the bottom of the terminal screen <!--hash:691c676c-->
- `phoneDisplays.ts` — Opens a Display node window on the phone when that node waits for a button press <!--hash:6565f93f-->
- `recorder.ts` — State machine over the browser's MediaRecorder that records one audio clip with a five-minute cap <!--hash:17b4e7cd-->
- `speech.ts` — Turns markdown replies into plain sentences and speaks them through the browser's speech synthesis <!--hash:83d4849a-->
- `usePhone.ts` — Hook reporting whether the screen is phone width so the phone layout is used <!--hash:eb4fdbdc-->

## frontend/src/components/runpanel/

- `CostTab.tsx` — Run panel tab that lists cost, token and service usage per node for the current run <!--hash:5a73336c-->
- `HistoryTab.tsx` — Run panel tab listing past runs with a budget and ceiling editor for the workflow <!--hash:7bc7f2fc-->
- `LogTab.tsx` — Run panel tab that shows the run's log lines with timestamps, node names and levels <!--hash:c4f0ca10-->
- `OutputsTab.tsx` — Run panel tab showing the outputs of the selected node for each of its iterations <!--hash:cf09003f-->
- `TimelineTab.tsx` — Run panel tab with a timeline of node executions, tool calls and their outputs <!--hash:8c7f1781-->
- `format.ts` — Formatting helpers for money, durations, clock times, ids and elapsed time in run views <!--hash:d7e8979d-->

## frontend/src/components/settings/

- `AddServerWizard.tsx` — Step-by-step wizard for adding a deploy server, comparing its host key before trusting it <!--hash:99ec2f14-->
- `AgentsTab.tsx` — Settings tab for editing Operator agent profiles, their allowed actions and tool groups <!--hash:47356559-->
- `ConnectPhone.tsx` — Settings control that makes a one-use pairing link and QR code for connecting a phone <!--hash:a95ee0d9-->
- `DeployDialog.tsx` — Dialog that deploys or updates a package on a server after the owner approves the operation <!--hash:976b9fd0-->
- `DeployKeys.tsx` — Shared key input fields and helpers for deploy dialogs, including problem messages and sizes <!--hash:f2f016f0-->
- `DeployedPackages.tsx` — Rows for deployed packages showing their state, health, running operation and actions <!--hash:2871ae0f-->
- `DeployedTab.tsx` — Settings tab listing deploy servers and their deployed packages, with add and forget actions <!--hash:91800bc5-->
- `DevicesTab.tsx` — Settings tab for approving, naming or denying devices that ask to use TeamAI <!--hash:218adc6b-->
- `LocalServicesSection.tsx` — Settings section for local services, parsing and formatting their name=value settings text <!--hash:0a70a23a-->
- `ModelsTab.tsx` — Settings tab for model providers and models, with their keys, prices and editing controls <!--hash:4af5e824-->
- `PackagesTab.tsx` — Settings tab for package builds and their instances, with build and remove actions <!--hash:b62ce2e9-->
- `PriceInput.tsx` — Dollar price input that commits on Enter or blur and reports invalid values <!--hash:5eaf46f2-->
- `ProviderEditor.tsx` — Form for adding or editing a model provider, including its kind, address and key <!--hash:df3ba813-->
- `ServerEntries.tsx` — Settings list of a deploy server's services and folders that packages there can reach <!--hash:ca69e5fa-->
- `ServicesTab.tsx` — Settings tab for paid services and their prices, with service editing and local services <!--hash:6122ef31-->
- `SettingsWindow.tsx` — Settings window with tabs for models, services, agents, webhooks, packages, devices and more <!--hash:f7e8397a-->
- `WebhooksTab.tsx` — Settings tab for creating, rotating and deleting webhooks, with the signing example and secret display <!--hash:3a2f5b73-->
- `hosts.ts` — Client-side check of whether a URL points at a local or private host, mirroring the server rule <!--hash:59200eed-->
- `prices.ts` — Display helpers that format model media prices and service prices for settings and node views <!--hash:f201606e-->

## frontend/src/components/shell/

- `ShellUnlock.tsx` — Password prompt that unlocks shell handoffs and maps each refusal to a plain message <!--hash:3abe6993-->
- `ShellWindow.tsx` — Floating window that shows and runs commands the Operator hands to the owner's shell <!--hash:a47cd495-->

## frontend/src/components/storage/

- `LeftoverStorage.tsx` — Dialog listing storage folders no workflow node owns anymore, each with a delete action <!--hash:a95694de-->
- `StorageBody.tsx` — Storage node card body showing its newest files, a file count and the server folder line <!--hash:15ccc17f-->
- `StorageView.tsx` — Window that lists, previews, uploads and deletes files in a Storage node's folder <!--hash:322620a7-->
- `VolumeView.tsx` — Panel showing a managed Storage's data size against its cap, with a delete-data action <!--hash:d607cdc7-->

## frontend/src/gestures/

- `canvasActions.ts` — Applies recognized hand gestures to the on-screen canvas as select, open, move and zoom actions <!--hash:19f06533-->
- `recognizer.ts` — Pure state machine that turns per-frame hand positions into tap, drag and zoom gesture actions <!--hash:4dda3cf5-->
- `useCameraGestures.ts` — Hook that opens the webcam and local hand tracker for gestures and reports tracked hand positions <!--hash:ee3b8a0d-->

## frontend/src/store/

- `approvals.ts` — Store of pending proposals, node tests and write approvals waiting for the owner's decision <!--hash:c0ddd23a-->
- `boxFlow.ts` — A box inside as React Flow nodes and edges: inner nodes with path ids, port nodes and wires. <!--hash:70e6c19b-->
- `device.ts` — Store holding whether this device is pending or denied, so the app shows a waiting page <!--hash:1e602c5b-->
- `flow.ts` — Maps workflow nodes and edges to React Flow data and identifies boxes and their inside counts <!--hash:b8b69703-->
- `handed.ts` — Store of files handed to the owner by the Operator, with their open windows and removal <!--hash:709a3e05-->
- `library.ts` — Store holding the library of node versions and their refresh action <!--hash:e3cba6b9-->
- `limits.ts` — Store holding a workflow's budget and spending ceiling, loaded and set per workflow <!--hash:f7f90bbd-->
- `merge.ts` — Structural equality and change detection helpers for workflow nodes and edges during merges <!--hash:09355146-->
- `models.ts` — Store of the settings model catalog and provider data, with loading and write handling <!--hash:a58d3264-->
- `operator.ts` — Store for the Operator's status, mode, agent and cap, with start, stop and polling actions <!--hash:7ecab682-->
- `run.ts` — Store for the live run: node states, events, logs, costs, pending inputs and write approvals <!--hash:f7b23f5f-->
- `runpanel.ts` — Store for the run panel's selected tab and whether it is collapsed <!--hash:c2fb345a-->
- `services.ts` — Zustand store caching the paid services catalog and its load and save state. <!--hash:e17c7b0e-->
- `shell.ts` — Zustand store and types for shell handoffs, their states, open windows and the device unlock token. <!--hash:c0fab3ba-->
- `superStatus.ts` — Shared store that polls the super-operator's status once per page for every component that follows it. <!--hash:59699b60-->
- `tickets.ts` — Zustand store for the support tickets list, with refresh and a GitHub sync that still loads on failure. <!--hash:755c76bf-->
- `toasts.ts` — Zustand store for transient toast messages that dismiss themselves after four seconds. <!--hash:0c18ddf8-->
- `windows.ts` — Zustand store tracking which floating windows are open: Display nodes, tickets and leftover storage. <!--hash:5cd8cfe1-->
- `workflow.ts` — Zustand store holding the open workflow, node type registry and canvas revision merging. <!--hash:a9b70c20-->

## frontend/src/test/

- `AgentStep.test.tsx` — Tests the agent step node's config fields, run rendering and human input dialog. <!--hash:82316110-->
- `AgentsTab.test.tsx` — Tests the agent profiles settings tab: collapsed cards, expansion and permission checkboxes. <!--hash:02e84964-->
- `Attribution.test.tsx` — Tests that the attribution footer link opens the author's site in a new tab. <!--hash:982a0c5c-->
- `BoxAgent.test.tsx` — Tests the inspector for box groups and their agent settings, including library master boxes. <!--hash:adb911be-->
- `BoxNode.test.tsx` — Tests how a box node renders its library version, run status and inner node notices. <!--hash:1107dd3d-->
- `BoxView.test.tsx` — Tests the open box canvas view with its inspector, top bar and workflow saving. <!--hash:d6d3b18f-->
- `BudgetPing.test.tsx` — Tests the budget reached banner and its Keep running and Stop run answers. <!--hash:6b2724c5-->
- `CanvasGestureActions.test.tsx` — Tests that recognized hand gestures become canvas actions such as moves and selections. <!--hash:dc6c9943-->
- `CanvasGestures.test.tsx` — Tests the camera hand-gesture controller: tracker loading, prompts, pinch detection and fake camera streams. <!--hash:6521f71a-->
- `CanvasMenu.test.tsx` — Tests the canvas workflow menu actions: new, open, export, rename, delete, duplicate and group. <!--hash:db9dc7db-->
- `Choices.test.tsx` — Tests the phone menu choices and the voice recording controls with a fake recorder. <!--hash:f43131e4-->
- `CodespacesDialog.test.tsx` — Tests the Codespaces settings panel: token status, password fields and clearing on save. <!--hash:fdb0f834-->
- `CostTab.test.tsx` — Tests the run panel cost tab: per-service spend, step costs and spend warnings. <!--hash:8e75995e-->
- `DeployDialog.test.tsx` — Tests the deploy dialog: package preview, key entry and the deploy request it sends. <!--hash:2968d299-->
- `DeployedTab.test.tsx` — Tests the deployed workflows settings tab and its deployer and deploy API calls, all mocked. <!--hash:a3e45795-->
- `Devices.test.tsx` — Tests the devices settings tab, the device waiting screen and the phone connection panel. <!--hash:eb016676-->
- `DisplayButton.test.tsx` — Tests the phone Display button: hidden without a Display node, direct open or a picker for several. <!--hash:6ccf4e2b-->
- `DisplayWindow.test.tsx` — Tests Display windows that show a Display node's last markdown output and update as runs finish. <!--hash:698715df-->
- `Files.test.tsx` — Tests the handed-files list in the top bar and the files the Operator hands over. <!--hash:bb679354-->
- `FloatingWindow.test.tsx` — Tests the draggable floating window: close button, header dragging and extra class names. <!--hash:4fc901eb-->
- `GitHubDialog.test.tsx` — Tests the GitHub settings panel: repo status, token-set display and configure or forget actions. <!--hash:8881d14f-->
- `HistoryTab.test.tsx` — Tests the run history tab: run rows, cost display, spend limits and attaching a past run. <!--hash:e9673153-->
- `HtmlFrame.test.tsx` — Tests the sandboxed HTML frame: scripts-only sandbox, srcdoc content and the injected content security policy. <!--hash:70482e78-->
- `HumanInputDialog.test.tsx` — Tests the human input dialog, including routing button-based Display prompts to the Display window. <!--hash:5cf534b4-->
- `InspectorBox.test.tsx` — Tests the inspector panel for box nodes and library master boxes. <!--hash:06a48c05-->
- `InspectorSecrets.test.tsx` — Tests the inspector's secrets fields for video render nodes and their library details. <!--hash:ec966f74-->
- `LastRun.test.tsx` — Tests the inspector's last-run section: inputs, outputs, logs and run history for a node. <!--hash:fcc9e03d-->
- `LeftoverStorage.test.tsx` — Tests the leftover storage dialog: listing and deleting storage left by removed nodes. <!--hash:3e3c5dac-->
- `Library.test.tsx` — Tests the node library panel: listing library types, grouping by family and opening the library view. <!--hash:28c04c29-->
- `LibraryView.test.tsx` — Tests the library view: version rows, secrets status, package lists and code display. <!--hash:346f3fba-->
- `LimitBanner.test.tsx` — Tests the banner warning that a paid workflow has no spending limit set. <!--hash:1f398756-->
- `LocalServicesSection.test.tsx` — Tests the local services settings section: adding, editing and deleting local services and keys. <!--hash:fc1a5501-->
- `LoginNeeded.test.tsx` — Tests the sign-in prompt panel shown when the owner is not signed in. <!--hash:852a18f3-->
- `Markdown.test.tsx` — Tests markdown rendering: raw HTML and scripts are dropped and only safe links are kept. <!--hash:a5e8228c-->
- `ModelDetails.test.tsx` — Tests the model details panel: price fields, settings-window link and saving a model. <!--hash:3dfe9919-->
- `ModelsTab.test.tsx` — Tests the models settings tab: providers, models, keys, moves and reload actions. <!--hash:0bacdf0f-->
- `NodeNotices.test.tsx` — Tests node notices: library version mismatches, missing secrets and the retype action. <!--hash:d008e3ab-->
- `OperatorBody.test.tsx` — Tests the Operator node body: its status, notes about keys and OS user, and start controls. <!--hash:3f00e074-->
- `PackagesTab.test.tsx` — Tests the packages settings tab: built package versions, archives and instance add or delete. <!--hash:38d446c3-->
- `PhoneView.test.tsx` — Tests the phone view: footer, Operator status, terminal pane and storage on a phone layout. <!--hash:cc64ed7e-->
- `PickerWindow.test.tsx` — Tests the picker window that asks the owner to choose among options for a waiting node. <!--hash:4de592bb-->
- `Proposals.test.tsx` — Tests the proposals panel: approving or rejecting proposed library changes and waiting tests. <!--hash:b3f831e7-->
- `Recorder.test.tsx` — Tests the phone voice recorder: microphone capture, MIME type choice and error handling. <!--hash:3e8cbca3-->
- `Replies.test.tsx` — Tests the phone replies view: Operator replies over the socket and spoken playback. <!--hash:a9439634-->
- `RoutineDialog.test.tsx` — Tests the routine settings panel: saving the routine id and token and never showing the token again. <!--hash:76933f92-->
- `RunPanel.test.tsx` — Tests the run panel's apply button, enabled only when the canvas graph is newer than the run snapshot. <!--hash:2f5ffbde-->
- `RunValue.test.tsx` — Tests the run value card shown on a node, displaying its latest run outputs or nothing before a run. <!--hash:9363b472-->
- `SaveToLibrary.test.tsx` — Tests the save-to-library dialog: creating a new library version from a node's code and config. <!--hash:6c407f9d-->
- `SchemaForm.test.tsx` — Tests the form generated from a node's config schema, including the code editor and model choices. <!--hash:2ee4faf8-->
- `SecretFields.test.tsx` — Tests the secret fields for library nodes: showing which secrets are set and saving new values. <!--hash:95ad559c-->
- `ServerEntries.test.tsx` — Tests the deploy server entries in settings: services and folders on a server and their edits. <!--hash:83c29ed0-->
- `ServiceDetails.test.tsx` — Tests the service details panel: price, key status and the link to set a service price. <!--hash:9b072e2f-->
- `ServicesTab.test.tsx` — Tests the services settings tab: service entries, providers, keys and move actions. <!--hash:53601b35-->
- `SettingsWindow.test.tsx` — Tests the settings window: its tabs, the default tab and what each tab loads. <!--hash:a9e654b4-->
- `ShellWindow.test.tsx` — Tests the shell window: handoff list, command states and the unlock flow for shell handoffs. <!--hash:1f87a9eb-->
- `StorageSettings.test.tsx` — Tests the storage node settings: storage kind choices, folder paths and server options. <!--hash:4c458def-->
- `StorageView.test.tsx` — Tests the storage view: listing workflow storage files, uploading and deleting them. <!--hash:a7b0c38b-->
- `SuperOperator.test.tsx` — Tests the super-operator panel: starting and stopping operators, incidents and handed files. <!--hash:c5b7b691-->
- `TelegramDialog.test.tsx` — Tests the Telegram settings panel: configuration status, pairing and forgetting the bot. <!--hash:93ef624f-->
- `TerminalPane.test.tsx` — Tests the terminal pane that shows the Operator's terminal, its resizing and the no-user note. <!--hash:67f2817a-->
- `TestResults.test.tsx` — Tests the library test results view: expected versus actual outputs and reached hosts. <!--hash:4efd4271-->
- `Tickets.test.tsx` — Tests the tickets window: ticket rows, status filters, sending and approving tickets. <!--hash:9872aa49-->
- `TokenNotice.test.tsx` — Tests the one-time notice about the deleted Claude token: when it shows, and that OK closes it. <!--hash:d91723bc-->
- `ToolEdges.test.tsx` — Tests the timeline tab and how tool-connection edges are validated on the canvas. <!--hash:448e441d-->
- `TopBar.test.tsx` — Tests the top bar buttons and the windows they open, with settings and related dialogs stubbed. <!--hash:37ddd456-->
- `WebhooksTab.test.tsx` — Tests the webhooks settings tab: webhook entries, rotation, destinations and opening runs. <!--hash:41014808-->
- `WorkflowPicker.test.tsx` — Tests the workflow picker: listing workflows and the new, open, export, rename and delete actions. <!--hash:701c2195-->
- `WriteApprovalDialog.test.tsx` — Tests the write approval dialog: showing pending file writes and sending the owner's decision. <!--hash:fbf85fa1-->
- `client.test.ts` — Tests the frontend API client: error mapping, request shapes and leftover storage and file calls. <!--hash:82897c7f-->
- `edgePath.test.ts` — Tests edge routing geometry: backward detection and the loop path drawn around node cards. <!--hash:f9a2c1c1-->
- `fileQueue.test.tsx` — Tests the queue that gates file and image requests so only visible or allowed ones load. <!--hash:04f3fe4e-->
- `flow.test.ts` — Tests conversion of workflow nodes into canvas flow nodes for the React Flow graph. <!--hash:d15cc105-->
- `gestureRecognizer.test.ts` — Tests the hand gesture recognizer: pinch thresholds, drag smoothing and tracking-loss handling. <!--hash:0238cac2-->
- `libraryRetype.test.ts` — Tests retyping canvas nodes to another library version and the ports and config that follow. <!--hash:873dd43e-->
- `menu.test.ts` — Tests parsing the numbered permission menu shown in the terminal into phone choices. <!--hash:96bf8925-->
- `merge.test.ts` — Tests merging local and server workflow revisions, keeping node and edge changes in sync. <!--hash:a2c2f58b-->
- `modelsStore.test.ts` — Tests the models store: loading the model catalog and recording load errors. <!--hash:91e3861e-->
- `openPrune.test.ts` — Tests pruning open windows and Display entries when their nodes are removed from the workflow. <!--hash:674ab5cd-->
- `operatorStore.test.ts` — Tests the Operator store: status loading, start and stop, mode limits and the OS user note. <!--hash:f8567c17-->
- `phoneDisplays.test.tsx` — Tests which displays the phone view shows, and the phone top panel height. <!--hash:defc11e7-->
- `prepareGestureModel.test.ts` — Tests the script that downloads and verifies the gesture model file, checking size and checksum. <!--hash:039c9489-->
- `runStore.test.ts` — Tests the run store: applying run events, per-node cost totals and run status changes. <!--hash:dae9cb9e-->
- `servicesStore.test.ts` — Tests the services store: loading the services catalog and recording load errors. <!--hash:0fc117b6-->
- `serving.test.tsx` — Tests the app shell render with panels stubbed and the run and handed-file sockets mocked. <!--hash:15417b5f-->
- `setup.ts` — Vitest setup: loads the jest-dom matchers and opens the file request gate for component tests. <!--hash:baf14c01-->
- `signIn.test.ts` — Tests what carries the page key and the media key, and that no other address gets them. <!--hash:1b045b13-->
- `speech.test.ts` — Tests splitting markdown into spoken sentences and pauses for code blocks and tables. <!--hash:174c9a04-->
- `superStatus.test.ts` — Tests the shared super-operator status store: one timer, clean stop and dropped stale answers. <!--hash:b4fd0da3-->
- `superUnlock.test.ts` — Tests which super-operator requests carry the shell unlock and when its terminal address asks to type. <!--hash:0db25605-->
- `viteGestureWasm.test.ts` — Tests the Vite dev middleware that serves the gesture WASM files. <!--hash:ce79819e-->
- `workflowActions.test.ts` — Tests workflow actions: create, import, open, export, rename, delete and opening runs. <!--hash:fb20eaeb-->
- `workflowStore.test.ts` — Tests the workflow store: saving nodes and edges, grouping and ungrouping box nodes. <!--hash:175c98f3-->
- `workflowSync.test.ts` — Tests syncing workflow changes from the server over the socket, including conflict toasts. <!--hash:3263bc18-->
- `ws.test.ts` — Tests the WebSocket client helpers for workflow, run and reply connections. <!--hash:4e563b82-->

## frontend/src/test/fixtures/

- `proxy-reached.json` — Test fixture: sample output of the sandbox host proxy's list of reached hosts. <!--hash:e366f547-->

## frontend/src/tv/

- `TvApp.test.tsx` — Tests the TV page's dimming, too-old and gone frames, Display windows opening and closing with runs, no selection, and no owner-API requests. <!--hash:6a414e7d-->
- `TvApp.tsx` — The TV page's root: the read-only canvas, Display, input and handed-file windows, dimming and status frames, fed by a source. <!--hash:67b97452-->
- `TvCanvas.test.tsx` — Tests the TV canvas: snapshot nodes without minimap or controls, glow, an open box inner nodes, the last run panel only while focused. <!--hash:9d175e0b-->
- `TvCanvas.tsx` — The TV read-only canvas: the workflow or the open box, fitted whole or zoomed to the focused node beside its last run panel. <!--hash:b3b329d5-->
- `TvLastRun.test.tsx` — Tests for the TV last run panel: inputs and outputs without logs, No runs yet. <!--hash:dc6fd088-->
- `TvLastRun.tsx` — The TV last run panel: a focused node status, inputs and outputs, view-only. <!--hash:7d13ea74-->
- `applyFeed.test.ts` — Tests that TV feed messages become workflow, run and camera store state, unknown types are ignored, and inline media resolves. <!--hash:81f62a0f-->
- `applyFeed.ts` — Applies TV feed messages to the workflow, run and camera stores, ignores unknown types, and resolves inline media for the TV page. <!--hash:aa55753e-->
- `camera.ts` — Zustand store of the TV camera from the feed camera message: open box path, focus, boxes, ports. <!--hash:5e3ab640-->
- `chunks.test.ts` — Tests the chunk codec: a 200 KB message in shuffled order, pieces under 64 KB, interleaved ids and pass-through. <!--hash:c27a9c0b-->
- `chunks.ts` — Splits feed messages into Cast-sized pieces and joins them back, for the phone relay. <!--hash:ab1fd8c4-->
- `main.tsx` — Entry of the TV page: picks the direct feed from the URL or the Cast channel, and renders the TV app. <!--hash:eeca7b15-->
- `protocol.ts` — TV feed message types (hello, snapshot, run, workflow change, media, camera, keepalive, gone) and supported versions. <!--hash:ca6fe433-->
- `sources.test.ts` — Tests the direct and Cast message sources: URLs, media resolvers, backoff, the hello wait, the TV renewing its own token, direct_failed and direct_refused on a refused token. <!--hash:64d78f01-->
- `sources.ts` — Message sources of the TV page: the direct `/ws/tv` feed with backoff and its own token renewal, and the Cast channel with relayed chunks and control messages. <!--hash:8a57a98c-->
- `tv.css` — TV page styles: full-screen canvas, no input, the dimmed state, the edit glow and the last run panel. <!--hash:f8b33bfa-->
- `tvData.ts` — What a Display window reads on the TV: the TV routes in direct mode, or last runs built from relayed run events. <!--hash:c0c98e3f-->

## mobile/

- `LICENSE.md` — PolyForm Noncommercial License 1.0.0 for the phone app, with the required copyright notice. <!--hash:945c704b-->
- `README.md` — How to run the phone app's tests, rebuild its terminal page, build and install it (project id from EAS_PROJECT_ID), set up push notifications once, and cast to a TV with your own receiver. <!--hash:d974e02b-->
- `app.config.js` — Expo dynamic config: app.json plus the Cast plugin and receiver id, the notifications plugin, googleServicesFile and the EAS project id (all from the environment). <!--hash:1f41d789-->
- `app.json` — Expo app config: name TeamAI, icon, bundle ids, dark UI, permissions, router without sitemap, secure store kept out of Android backups, camera, audio and speech plugins, local network text for Cast. <!--hash:f594a069-->
- `cast.json` — The Google Cast receiver app id the build casts to; empty means no Cast button. <!--hash:6a5431a1-->
- `eas.json` — EAS config: build numbers kept by EAS, an internal preview profile (Android APK) and a TestFlight profile for iPhone. <!--hash:59a6bbf3-->
- `jest.config.js` — Jest config for the mobile app using jest-expo and the @/ alias. <!--hash:848e5156-->
- `package.json` — Mobile app package manifest pinned to the Expo SDK 57 family. <!--hash:106d5eeb-->
- `tsconfig.json` — TypeScript config for the mobile app with the @/ alias to src/. <!--hash:900feb08-->

## mobile/app/

- `+native-intent.ts` — expo-router's hook for links from outside the app: a launching link opens the home screen, a link while running is dropped. <!--hash:fd76f68d-->
- `_layout.tsx` — Root layout: header-less Stack behind the sign-in gate, the waits poll, and the waiting strip under every app screen but the main one. <!--hash:f972a91b-->
- `files.tsx` — Files screen: what the chosen workflow Operator and the super-operator handed over, files and shell commands newest first, polled while shown. <!--hash:0878adeb-->
- `index.tsx` — Main screen: top bar, the chosen workflow's Operator and Super panes while shown, the waiting card over them, the waiting strip and the message box, kept above the keyboard. <!--hash:ea9b4d36-->
- `proposals.tsx` — Proposals screen: list of what waits for the owner, detail view, confirmed approve and reject. <!--hash:e114653c-->
- `settings.tsx` — Settings screen: server and sign-out, transcription mode and language, the TV address, shell lock, and the About attribution. <!--hash:7a170bc2-->
- `sign-in.tsx` — Sign-in screen: QR scanner and Paste link field for the Connect phone link, asking Connect to <host>? before pairing. <!--hash:d37519ac-->
- `tickets.tsx` — Tickets screen: open Operator tickets with pull to refresh, a markdown detail view, Dismiss and Return with a note. <!--hash:c78bbc35-->
- `waiting.tsx` — Waiting screen for a pending or denied device: looks every 3 s while pending, stays through network failures, Check again, Sign out. <!--hash:20afd55a-->

## mobile/app/file/[slug]/

- `[id].tsx` — One handed file: markdown, monospace text, an image from memory, or HTML with JavaScript off, no navigation, reset if it navigates. <!--hash:cf7b9fa6-->

## mobile/app/shell/

- `[id].tsx` — A handed shell command behind the unlock: command shown above its terminal, runs only from the one-shot Run button. <!--hash:18189611-->

## mobile/scripts/

- `build-terminal-html.mjs` — Bundles the terminal page and xterm with esbuild into one offline HTML string in src/terminalHtml.ts, with a source hash. <!--hash:248dc926-->

## mobile/src/

- `Choices.tsx` — A button per choice of an on-screen menu or of a question asked in a message, with the question above and Esc or Not now last. <!--hash:651f1d7a-->
- `ConversationView.tsx` — The conversation as native text: an upside-down list of messages and step lines that loads older pages, follows the newest entry or keeps its place, and jumps to the latest. <!--hash:e462f3b0-->
- `Markdown.tsx` — Renders markdown blocks as selectable native text for agent-written text on several screens. <!--hash:22878c53-->
- `OperatorPane.tsx` — The main screen's Operator pane: start button, or the running session's conversation and terminal. <!--hash:d6cf4c88-->
- `SessionView.test.tsx` — Tests that a switch remounts nothing, a lapse is told once, old rows don't redraw, following the newest entry, and the fallbacks, state line, menu question and step details. <!--hash:1a3453b0-->
- `SessionView.tsx` — A running agent's session in either pane: the conversation layer over the always-mounted terminal, the switch between them, the agent's state line and the menu buttons. <!--hash:745d4702-->
- `SuperPane.tsx` — The super-operator pane laid over the Operator pane: dogs switch, Start or Stop, unlock button, conversation and terminal. <!--hash:b7222a05-->
- `TerminalView.tsx` — Live terminal component: owns the socket through terminalFeed, batches output into the locked-down xterm web view, reports screen rows and whether the feed is up. <!--hash:cf116ebe-->
- `TopBar.tsx` — The app's top bar: workflow dropdown with a waiting-for-you mark per workflow, the Cast button (when the build has a receiver), Super, Proposals, Tickets, Files and Settings chips with badges, polled while shown, and the unreachable line. <!--hash:5d7b6a3e-->
- `UnlockSheet.tsx` — Modal asking for the shell password for the named server and reason, with Unlock and Cancel; cancelled when the app goes to the background. <!--hash:4c819abc-->
- `WaitCard.tsx` — Full-screen card over the main screen's panes for the oldest waiting node: text, JSON, yes/no, Picker and Display answers, and Aside. <!--hash:18cadb89-->
- `WaitMedia.tsx` — Shows a waiting Display's images, audio, video and sandboxed HTML page on the card, resolving blob references once per wait. <!--hash:bcb6521c-->
- `WaitStrip.tsx` — Amber strip that brings the waiting card back (main screen when aside, every other app screen), or the short Already answered notice. <!--hash:9937fbcc-->
- `api.test.ts` — Tests headers, refusals, the request deadline and its 408, non-JSON answers, reachability changes, socket URLs and raw bodies. <!--hash:363122fe-->
- `api.ts` — HTTP and WebSocket client: bearer token, device cookie, User-Agent, shell unlock, ApiError, per-request deadlines, reachability, size-capped raw bodies. <!--hash:11cb2298-->
- `authSignal.test.ts` — Tests which failures send the app back through the gate. <!--hash:7ccfcb59-->
- `authSignal.ts` — Tells the root layout to re-check the session when a poll fails with 401 or a device pending/denied 403. <!--hash:dab2aadf-->
- `base64.test.ts` — Tests base64 against the standard encoding and round trips arbitrary bytes. <!--hash:11ef848a-->
- `base64.ts` — Pure base64 encode and decode for terminal bytes crossing into the web view. <!--hash:6c90ae43-->
- `connectLink.test.ts` — Tests for link parsing, linkProblem on both platforms, and pair. <!--hash:5dbcea8f-->
- `connectLink.ts` — Parses and checks the Connect phone link (http refused), words the connect question, and redeems its one-use pair code once. <!--hash:278c0a34-->
- `conversation.test.ts` — Tests the conversation state: row reuse and keys, older pages asked once, opened steps and new starts, readiness. <!--hash:e6f8ec77-->
- `conversation.ts` — One pane's conversation state and its socket: rows with stable keys, the older page under way, opened steps and their details, and whether it can be shown. <!--hash:64ca876f-->
- `gate.test.ts` — Tests gateOf, routeFor, gateAfter keeping the gate through network failures, waitingStep and waitingText. <!--hash:e417f659-->
- `gate.ts` — Maps API errors to sign-in, pending or denied, keeps the gate through network failures, picks the screen group and the waiting screen's step. <!--hash:a2bd4e32-->
- `handed.test.ts` — Tests the merged list, safe parameters, byte limits, key bytes, UTF-8, viewer choice, HTML policy head and tag stripping, read order, shell states. <!--hash:b8dfd3a8-->
- `handed.ts` — Pure decisions for handed files and commands: merged list, safe parameters, byte limits, key bytes, viewer kind, HTML policy head, read order, shell states. <!--hash:9a0c5c53-->
- `keyboardBehavior.test.ts` — Tests for the keyboard behaviour choice on each platform. <!--hash:e3eb6b17-->
- `keyboardBehavior.ts` — Picks how the unlock sheet makes room for the keyboard on iPhone and Android. <!--hash:2a7eae0f-->
- `latest.test.ts` — Tests for the latest-call guard. <!--hash:1d429e01-->
- `latest.ts` — Sequence guard so only the newest of overlapping async checks may apply its answer. <!--hash:cfae5f7d-->
- `linkIntent.test.ts` — Tests that an outside link opens only the home screen on launch and is dropped while the app runs. <!--hash:b51c6f63-->
- `linkIntent.ts` — Pure rule for links from outside the app: home screen on a cold start, ignored while running, so no link opens a screen. <!--hash:691fbfc2-->
- `markdown.test.ts` — Tests that markdown blocks keep scripts as text, load no images, make no links tappable and survive huge input. <!--hash:23d57a1f-->
- `markdown.ts` — Turns untrusted markdown into native-friendly blocks; no HTML, no images loaded, links never tappable. <!--hash:2f030efc-->
- `menu.test.ts` — Tests menu parsing (permission prompts, wrapped labels, prose and old menus ignored) and the question above a menu: whole, or null when not understood. <!--hash:5c2740f9-->
- `menu.ts` — Reads a numbered selection menu off the bottom of a terminal screen, and the whole question in its own block above the choices (or null), from the layout only. <!--hash:c4cf672f-->
- `mono.test.ts` — Tests the monospace font choice on iPhone and on Android. <!--hash:291b9efe-->
- `mono.ts` — The monospace font for code and commands: Menlo on iPhone, the system monospace on Android; kept out of the terminal page's theme. <!--hash:2972a167-->
- `operatorPane.test.ts` — Tests the pane state, the answered-menu and unreachable hiding rules, menu comparison, the buttons' key, reconnect detection and where a menu key is posted. <!--hash:2a157837-->
- `operatorPane.ts` — Pure decisions for the Operator and Super screens: pane state, which menu to offer (none while unreachable), menu signatures and the buttons' key, reconnect detection, where a menu key goes. <!--hash:0382a42e-->
- `panes.test.tsx` — Tests both panes with the real terminal view: menu buttons return only from a screen read after a dropped feed, a Stop and Start, or a lapse and unlock. <!--hash:7f510078-->
- `polling.test.ts` — Tests the poller: first call, interval, background pause, resume and stop. <!--hash:3548222f-->
- `polling.ts` — Starts a repeating poll that pauses while the app is in the background and fires once at once on return. <!--hash:987cd82f-->
- `proposals.test.ts` — Tests for proposal rows, held state, kind wording, detail and refusal text. <!--hash:b2f2baf5-->
- `proposals.ts` — Pure decisions of the Proposals screen: rows with held or yours state, wording per kind, detail facts, refusal text. <!--hash:10f740f0-->
- `push.test.ts` — Tests for push.ts. <!--hash:9181aa93-->
- `push.ts` — Pure push-notification rules: project id, availability, tap target, when to hide a notification. <!--hash:abb71b87-->
- `reach.ts` — Store saying whether TeamAI answered the last request, set by the API client, and a count of its 2xx answers, which only TeamAI itself gives. <!--hash:86bee32e-->
- `session.test.ts` — Tests for saving, loading, clearing and caching the session. <!--hash:bce95c9f-->
- `session.ts` — Signed-in session (base, token, device) in secure storage with an in-memory cache and change listeners. <!--hash:ed15a890-->
- `sessionView.test.ts` — Tests the layer choice and fallbacks, following over sequences of list events, the scroll decisions and the stillness start. <!--hash:ac055579-->
- `sessionView.ts` — Pure decisions for a session's view: which layer shows, whether the list follows the newest entry after each scroll or growth, when an older page is near, how small a scrolled area may get, and since when the screen is still. <!--hash:f4050c5a-->
- `settings.test.ts` — Tests for the Settings wording and decisions. <!--hash:7abfec27-->
- `settings.ts` — Pure decisions and wording for the Settings screen: host display, device line, transcription choices and notes, shell line, sign-out order, attribution. <!--hash:e91da5aa-->
- `stateLine.test.ts` — Tests the agent line for each state, a waiting agent, a menu and a still screen. <!--hash:c1ac9d04-->
- `stateLine.ts` — The line a pane shows about its agent: working, waiting for you, or may be waiting after 10 s of a still screen. <!--hash:2f0335ce-->
- `superColor.test.ts` — Tests the Super chip colours for stopped, running and dogs-out states, with the pane open and closed. <!--hash:484e91e3-->
- `superColor.ts` — Chooses the Super chip's background (red, amber, green) and icon colour from the super-operator's state. <!--hash:66e51c99-->
- `superPane.test.ts` — Tests for the super pane decisions. <!--hash:e968a167-->
- `superPane.ts` — Pure decisions of the super pane: which view, dogs label and switch, voice target, error line. <!--hash:4679b85c-->
- `terminalBridge.test.ts` — Tests the terminal outbox order, byte merging, frame scheduling and dispose, and which page messages are accepted. <!--hash:fcad7c0e-->
- `terminalBridge.ts` — Terminal page message types (a screen's rows, and which are wrapped), the per-frame outbox that batches output into one injected script, and the parser for page messages. <!--hash:f3f9e4cb-->
- `terminalFeed.test.ts` — Tests the terminal feed with a fake socket: order of frames, reconnect and reset, up and down, refusal codes, close, input and background. <!--hash:6f334142-->
- `terminalFeed.ts` — The reconnecting WebSocket both feeds share (backoff, final codes to the gate, background pause) and the terminal feed on it: size, output, up and down to handlers. <!--hash:9dd4b206-->
- `terminalHtml.test.ts` — Tests the generated terminal page is current with its sources and loads nothing from the network. <!--hash:ecaa1eab-->
- `terminalHtml.ts` — Generated terminal page HTML and its source hash; rebuild with npm run build:terminal, never edit. <!--hash:9121bd02-->
- `terminalRows.test.ts` — Tests with the real xterm that a resized or replayed permission prompt never gives part of its question, and when a screen is posted around a reset. <!--hash:b5bcbfd9-->
- `terminalRows.ts` — What the terminal page tells the app, apart from the page: the live screen's rows and which are wrapped, when to post it (always once after a reset), and a reset in output order. <!--hash:6d7aaff9-->
- `terminalSize.test.ts` — Tests which terminal sizes are accepted and refused. <!--hash:1b0455ac-->
- `terminalSize.ts` — Checks a terminal size is whole columns and rows from 1 to 1000; shared by the feed and the terminal page. <!--hash:296b92bd-->
- `theme.test.ts` — Checks the three super-operator state colours are distinct. <!--hash:daf16cd7-->
- `theme.ts` — Dark colour palette taken from the web app's CSS variables. <!--hash:511bec18-->
- `tickets.test.ts` — Tests the app ticket decisions: open list order, buttons per state, title, note limits and error text. <!--hash:c0c9ad87-->
- `tickets.ts` — Ticket shapes and pure decisions for the app: open tickets newest first, the buttons, titles, return note check, error text. <!--hash:e9612671-->
- `transcript.test.ts` — Tests applying conversation frames (replace, update, older pages, odd input), the rows of steps and their line. <!--hash:10de0ff0-->
- `transcript.ts` — Pure conversation list for the phone: checks and applies start (joined to what is held), put and older frames, groups steps into rows and words their line. <!--hash:b5b1ae44-->
- `transcriptFeed.test.ts` — Tests the conversation feed with a fake socket: frames, sending, reconnects, final codes, background, close and an older TeamAI. <!--hash:c7ccbedb-->
- `transcriptFeed.ts` — Conversation WebSocket on the terminal feed's reconnecting socket: parsed frames out, JSON requests in, code 0 when TeamAI lacks the path. <!--hash:edf76fde-->
- `unlock.test.ts` — Tests for the shell unlock store: shared prompt, wrong password, cancel, lapse, lock, refusal sentences. <!--hash:1bbd34c7-->
- `unlock.ts` — Holds the shell unlock: ensure with a reason, submit password, cancel, lapsed, lock, refusal sentences, sheet text; zustand store useUnlock. <!--hash:93c4bc2d-->
- `unlockToken.test.ts` — Tests for the in-memory unlock holder. <!--hash:044cbc1f-->
- `unlockToken.ts` — Holds the shell unlock in memory only and notifies listeners when it changes. <!--hash:a01843eb-->
- `usePush.ts` — Registers the Expo push token, sets the handler and Android channel, opens the card on a tap, per-workflow notify switch. <!--hash:c7033a53-->
- `useScreenMenu.test.ts` — Tests the screen menu hook: when the screen counts as changed, the question given with its menu, and nothing offered while the feed is down or not read again. <!--hash:a30994a1-->
- `useScreenMenu.ts` — Hook that reads a numbered menu off a terminal's screen, only since its feed last came up: the choices to offer (an answered one is hidden briefly), what they ask, and when the screen last changed; for both panes. <!--hash:6a874ea5-->
- `waitMedia.test.ts` — Tests the clip-to-URL rules: encoding, order, and each refused path or storage id. <!--hash:7be4ab11-->
- `waitMedia.ts` — Turns a Display's clip into safe media URLs on the phone (same extension table and refusals as the desktop) and spots blob references. <!--hash:df74ab61-->
- `waits.test.ts` — Tests the waits helpers: card kinds, keys across iterations, JSON check, strip text, answer outcomes and choice details. <!--hash:89264f2b-->
- `waits.ts` — Types and pure helpers for nodes waiting for the owner: wait key, card kind, kind label, Picker choices, Display buttons, JSON check, strip text, answer outcome. <!--hash:b9eff8f5-->
- `webNavigation.test.ts` — Tests the web views refuse every URL but their inline page, and which reached URLs force a reset. <!--hash:a3d88384-->
- `webNavigation.ts` — Web view navigation rules: only the inline page may load, and a view that reached any other URL is reset. <!--hash:279b380f-->

## mobile/src/cast/

- `chunks.test.ts` — Tests that the phone's chunk codec round-trips the TV page's literal 200 KB vector and keeps pieces under 64 KB. <!--hash:351e4999-->
- `chunks.ts` — Splits a feed message into Cast-sized pieces and joins them back; the same wire format as the TV page's. <!--hash:b7f984f5-->
- `mode.test.ts` — Tests direct or relay mode choice, direct_failed and direct_refused handling and the direct link's token renewal and switching. <!--hash:8fc8dd3d-->
- `mode.ts` — Chooses direct or relay from the TV address and runs the direct link that hands the TV a token and renews it. <!--hash:084217a1-->
- `relay.test.ts` — Tests the relay's chunked forwarding, switching, revoking, reconnecting and token renewal. <!--hash:7ce0eb81-->
- `relay.ts` — Holds the TeamAI feed socket for a workflow and forwards it to the TV over the Cast channel in chunks; reports a refused token. <!--hash:bb7235ad-->
- `useCast.test.ts` — Tests the Cast session hook with a mocked Cast module: hidden without an app id, relay or direct start, one-at-a-time sends, switching, stop, fallback, refused tokens and the screen kept on while relaying. <!--hash:62f7a232-->
- `useCast.ts` — The Cast session hook: opens the TV channel, sends direct or relay one message at a time, follows the picked workflow, renews a refused token once, falls back to the relay and keeps the screen on while relaying. <!--hash:71cc86b9-->

## mobile/src/stores/

- `counts.test.ts` — Tests pending-only counts, the new-files flag, marking seen, and the badge formatter. <!--hash:e3bd062b-->
- `counts.ts` — Counts pending proposals, open tickets and new files or commands, polled together; badge text formatter. <!--hash:5d2bb6a7-->
- `generation.ts` — Signed-in session counter bumped by the sign-out reset, so store actions drop answers that arrive from the old server. <!--hash:1526f2e6-->
- `operator.test.ts` — Tests Operator status polling, state and waiting, stale answer dropping, start/stop and the menus fallback. <!--hash:ac4911ab-->
- `operator.ts` — Polls and controls the chosen workflow's Operator: state, waiting for the owner, agent, menus, start and stop. <!--hash:3edf7068-->
- `prefs.test.ts` — Tests the phone settings store: defaults, saving and reading back, damaged values, a late load. <!--hash:b57cc3a0-->
- `prefs.ts` — Phone settings kept in secure storage: transcribe on the phone or the machine, the phone's recognition language, and the TV address for casting. <!--hash:1a2253ba-->
- `reset.test.ts` — Tests that the reset stops polling, empties stores and clears secure-store keys, and that late unsubscribes are harmless. <!--hash:f1346e0c-->
- `reset.ts` — Sign-out reset: stops all pollers, empties the stores and forgets the remembered workflow and files-seen keys. <!--hash:8b20373b-->
- `superStatus.test.ts` — Tests state and waiting, one timer for many followers, stale answers dropped, unlock use and error handling. <!--hash:0ee75f63-->
- `superStatus.ts` — Shared super-operator status poll (state, waiting for the owner, dogs); start and dogs-out ask for the shell password first and retry once on a lapse. <!--hash:e8aea0f4-->
- `ui.test.ts` — Tests that each pane's view starts on the conversation, changes alone and is reset by sign-out. <!--hash:d9999de2-->
- `ui.ts` — Small zustand store: whether the super pane is open, and whether each pane shows the conversation or the terminal. <!--hash:308aec39-->
- `waits.test.ts` — Tests the waits store: order and skipped kinds, aside on a new wait, one answer per tap, 409 handling, stale-slug drop and next iterations. <!--hash:38ccc2a3-->
- `waits.ts` — Waits store: polls the picked workflow's waiting nodes every 2 s, answers the oldest once and says how it went, tracks aside and the Already answered notice. <!--hash:33f15f58-->
- `workflows.test.ts` — Tests loading, remembering, falling back and picking workflows. <!--hash:ca3ccbd3-->
- `workflows.ts` — Workflow list (with each one's waiting-for-you flag) and the chosen workflow, remembered across launches in secure storage. <!--hash:abdabeda-->

## mobile/src/voice/

- `Composer.test.tsx` — Tests the message box with the real flow: typing, recording into it, correcting, discarding, answering a waiting node and no target. <!--hash:2021ae3b-->
- `Composer.tsx` — Message box under the panes: type or record a message for the Operator or Super, or a waiting Human input's answer; Discard and Send take the record button's place once it holds text. <!--hash:fe57c6b8-->
- `flow.test.ts` — Tests the message flow with fakes: typing, both voice modes, cancel, captured target, 5:00 stop, a refused send keeping its text, Super unlock retry. <!--hash:4347a7cc-->
- `flow.ts` — Pure message state machine: type, or record and transcribe, into one draft; send it to its captured Operator, Super or card target; limits and error sentences. <!--hash:a0aa60d7-->
- `recordTap.test.ts` — Tests for the record tap, draft target and box hint decisions. <!--hash:66ce84cf-->
- `recordTap.ts` — Record-button tap decision (a tap during recording always stops), the draft's target and the empty message box's hint. <!--hash:524ee099-->
- `recorder.test.ts` — Tests the clip recorder: microphone permission, recording mode, file size from disk, discard deletes the clip. <!--hash:56599da6-->
- `recorder.ts` — Records mono AAC m4a clips with expo-audio for the voice flow; reads clip size and deletes clips. <!--hash:f8d6cb42-->
- `transcribe.test.ts` — Tests the clip upload's multipart field and the phone recogniser: permission, segments, silence, errors, abort. <!--hash:e43f0469-->
- `transcribe.ts` — Turns voice into text: uploads a clip to the machine's transcriber, or runs the phone's own speech recognition live. <!--hash:025c4983-->
- `voice.ts` — The app's single voice flow wired to the recorder, transcribers, API and shell unlock, with its React hook. <!--hash:d99f7d49-->

## mobile/terminal-web/

- `terminal.ts` — The app's terminal page: read-only xterm at the server's size, font scaled to the width, takes base64 output, posts the visible rows and which are wrapped. <!--hash:7095bed5-->

## scripts/

- `build-release.sh` — Makes a release's files from the checked-out commit: the built web pages with the gesture model, and their checksum. Uploads nothing. <!--hash:f163ff1c-->
- `clone-operator-repo.sh` — Clones or pulls one of the Operator's repos into the owner's dev folder through a restricted sudo git upload rule. <!--hash:e2170a9a-->
- `cloud-setup-field.sh` — Paste-in cloud environment setup script that installs the toolchain and hands off to the checkout's cloud setup script. <!--hash:2a01da35-->
- `cloud-setup.sh` — Idempotent dependency installer for cloud sessions, setting up the backend virtualenv and frontend packages in the checkout. <!--hash:3dccb57f-->
- `dev.sh` — Starts the backend with auto-reload and the Vite frontend dev server together, stopping both on exit. <!--hash:9fd256c1-->
- `install.sh` — The one-command installer's first stage, for Linux and Macs: checks the computer, gets packages or Apple's git and a Python with consent, downloads the release into /opt/teamai and hands over to Python. <!--hash:4a6ee10e-->
- `login.sh` — Prints the dev UI sign-in URL by running the backend token helper against the frontend dev port. <!--hash:15dea80f-->
- `setup-operator-user-macos.sh` — Root setup and uninstall script for the Operator on macOS: its hidden user, folders, sudo rule and the launcher of its own session and its profile. <!--hash:4ed69d59-->
- `setup-operator-user.sh` — Root setup script creating the Operator's OS user, its sudo rules, and optional OpenCode, Codex and Podman support. <!--hash:14af3d48-->
- `shell-password.sh` — Owner helper that sets or clears the shell password remote devices use for Operator shell handoffs. <!--hash:ab9ea84b-->
- `spike-codex-history.py` — Owner-run spike: counts item types of a Codex thread history; prints no text <!--hash:3560fa49-->
- `teamai-podman` — Root-installed wrapper running rootless Podman as the containers user with its runtime directory and session bus set. <!--hash:bcf46872-->
- `test-mobile.sh` — Runs the mobile jest suite under a 3 GB memory cap with 4 workers, temporary files kept off /tmp. <!--hash:f8d314c8-->
- `test-web.sh` — Runs frontend vitest tests capped at 4 workers and 3 GB memory, the only sanctioned way to run them. <!--hash:216344b7-->
- `test.sh` — Runs backend pytest in parallel capped at 4 workers and 3 GB memory, the only sanctioned way to run them. <!--hash:9bdefb50-->
- `vm-test.sh` — Makes a throwaway virtual machine from an official cloud image, closed off from this computer, puts three scratch releases in it (old, newer, broken) and runs scenarios there; its power can be cut. <!--hash:9aa6f315-->
- `vm_test_driver.py` — The scenarios of the virtual machine test: installs, stops, upgrades, uninstalls and power cuts through a real terminal, then checks service, data, sandbox, files, users, secrets and what is left. <!--hash:e47372d0-->

## scripts/macos/

- `codex-checked.txt` — Codex versions whose own sandbox was shown on real Macs to keep a program from macOS's alerts, with the run that showed it. <!--hash:4321640f-->
- `measure.swift` — Says in one word whether a program on a Mac reaches the clipboard, screen, windows, keys, microphone, camera or alerts; built and run only in CI. <!--hash:400f3954-->
- `operator-attacks.sh` — What a program of the Operator would try against the person at a Mac: run as them, or reach their clipboard, screen and apps; run by test-operator.sh. <!--hash:ece480c2-->
- `operator-findings.sh` — Prints what the hidden Operator user can do on a real Mac: where sign-ins are kept, the Codex sandbox and the sign-in pages. <!--hash:fa0bbd14-->
- `ordinary-work.sh` — Tries an agent's ordinary work under the Operator's Mac profile: native builds, git over ssh, brew, Chromium, Swift; run by test-operator.sh. <!--hash:2388f7ac-->
- `probe.sh` — Checks on a throwaway CI Mac what TeamAI needs from macOS: sandbox, Operator user and background service. <!--hash:02db6f60-->
- `stand-in-service.py` — Stands in for the services of Claude Code and Codex in the Mac Operator test, so the real programs run one command without an account. <!--hash:e8514fc1-->
- `test-installer.py` — Installs, cuts off, upgrades and uninstalls TeamAI for real on a throwaway CI Mac through a terminal, also where sudo asks for a password, and checks the Mac. <!--hash:ce6d81f1-->
- `test-operator.sh` — Runs the Mac Operator setup for real, attacks it with planted links, tries a session and uninstalls; for throwaway Macs only. <!--hash:fd02c1be-->

## scripts/macos/planted/

- `app.c` — An app with an XPC service of its own that shows an alert: one attack of the Mac Operator test. <!--hash:b4d92ad0-->
- `library.c` — A library loaded into Codex to start a program in its name: one attack of the Mac Operator test. <!--hash:42ebbbfa-->

## workflows/

- `example-loop.json` — Example workflow that drafts a product blurb in a loop, scores it, and asks for human approval before saving. <!--hash:f1a023f8-->

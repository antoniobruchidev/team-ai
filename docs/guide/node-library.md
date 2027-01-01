# Node library and node types

TeamAI is a ComfyUI-style canvas for agentic workflows. A workflow is a graph of nodes. This page covers the reusable node library, two special nodes (Guard and Display), using any node as a tool for an LLM node, and adding a new built-in node type.

## The node library

The library holds code nodes that every workflow can use. Each one has a name, ports, settings, declared secrets, declared packages, an `effect` (`read` or `write`) and a description. The description is also what an LLM reads when the node is wired to it as a tool.

- **Versions.** A version never changes once saved. A new save makes the next version beside the old ones, and both stay placeable. A placed node keeps its type, `lib:<name>@<v>` (e.g. `lib:github-issues@2`), so a new version never alters a workflow that did not choose it. A node on an older version says so on its card, with a `Use vN` button (an ordinary edit; the Operator can do the same through `update_node`).
- **Save to library.** The Python node's sidebar has `Save to library`: it turns the snippet into a library version straight away, since the code is yours. The dialog shows the code it publishes, read-only. While the node's card says `code waits for approval` the button is disabled: that code is the Operator's, and only its proposal approves it (the backend refuses such a save with 409 `code_waits_for_approval`). The Operator cannot save to the library; it proposes.
- **Library view.** From the palette. Nodes are grouped by family, then variant, with `unsorted` last; each family stays folded until you open it, and the search box matches registry names, titles, descriptions and node names (a search opens the families it finds). Each variant shows its newest version on one line (registry name, title, effect, who uses it), with older versions folded under it. Click a line for its secrets (and whether each is set), packages, the workflows that use it, when it last ran, and the proposal it came with. Every version has `Show code` and `Delete`. `✕` or Escape closes the window. `Delete` removes a version. It is refused while any workflow uses it, your own or a shipped example, or a live run's graph does (the 409 names them, a run as `run <id>`). A deleted version's number is never given again, so `lib:<name>@<v>` in old exports and run history always means the same code. Deleting is yours alone; the Operator has no delete.
- **Packages.** Pins must be exact, `name==version`. Each distinct set of pins gets its own virtualenv under `data/library-envs/`, shared by every version with the same pins, so v2 can bump a pin while v1 keeps its own. Each install command (creating the venv, `pip install`) is given 600 s. A failed install shows its output on the proposal or save. Deleting a version removes the environments no remaining version uses. A version with no packages runs on the backend's own Python.
- **A package's install step is code too.** `pip install` can run the package's own build code, and that runs outside the node's subprocess, as you. That is why packages are approved together with the node: read the pins before you approve.
- **Paid services.** A version's spec lists the `services` it calls, and its code calls `spend(service, quantity)` for what it used. When the Operator proposes a node for a service the catalog does not have, the proposal carries the service's definition (`new_services`, with the price from the service's public pricing and the source named in the proposal's why). The proposal card marks each service as existing, new, or conflict (the id exists already: nothing is overwritten and the node uses the existing price). Approving adds the new ones to your local services file. If a service charges in a way neither `hour` nor `unit` fits, the Operator files a ticket instead of proposing.

Library code runs in a killable subprocess like the Python node's, with `inputs`, `goal`, `config` and `secrets` in its namespace. It runs in the same sandbox as the Python node (see Security).

- **Limits and network.** A version's spec can declare `limits` (`memory_mb`, `cpus`, `tasks`, `scratch_mb`), `network` and `lan` (all off or default; versions saved before read as off). They are approved with the version. Limits default to 1024 MB, 1 CPU, 64 processes and 512 MB scratch, and are capped at 8192 MB, 4 CPUs, 256 and 4096 MB. The Python node has the same `limits`, `network` and `lan` settings; `lan` needs `network`.
- **Files.** Code can no longer read or write the disk by itself. Wire a Storage node to an input and that input's value is the path where the folder is mounted, `/storage/<input name>`. Library code that read a `root` config folder needs a new version that reads from a Storage input.
- **Errors.** A run's error names the limit: `out of memory (limit 1 GB)`, `out of memory (all sandboxes together, limit 12 GB)`, `too many processes (limit 64)`, `timed out after 300 s`, `scratch space full (limit 512 MB)`, `storage full (limit 10 GB)`, `sandbox unavailable: <reason>`, `sandbox unavailable: no network helper (install passt)`.

## Registry names

Every library node has a registry name, `family[variant][vN]`, for example `image-render[comfyui][v2]`. The family says what the node does. The variant says which service or flavour it uses. Both are slugs of at most 64 characters: lower-case letters, digits and hyphens. A family has a one-line description. Each family and variant pair belongs to one node.

- **Where it shows.** The canvas node palette (the list on the left) groups library nodes by family and variant and shows each registry name. `GET /api/library/registry` returns the same grouping. The Operator finds nodes with `list_families` and `get_family`.
- **Pinning.** A workflow stays on the version it uses. When a newer version exists the node's card shows a `Use vN` button. Nothing moves by itself. The Operator can move a node with `use_version`, which is an ordinary edit, not a proposal.
- **New nodes.** A proposal for a new node must name a family and variant, and a description when the family is new. The proposal card shows the registry name it would get, and approving it writes the name. A proposal for a new version may leave them out; if it gives them they must match the node's own. A pair that another node holds already is refused.
- **The `unsorted` family.** Nodes saved before the registry have no name yet. They sit in the family `unsorted`, each as its own variant. It is not a real family, so nobody can propose it.
- **Sorting.** A new version of an unsorted node can sort it, by naming a family and variant. The Operator can also sort many nodes at once with a registry proposal. It lists each node's family and variant and why, and the description of each new or changed family. It waits for your approval, and nothing is sorted until you approve. A registry proposal may also move a node that has a name already; the page shows its old name as `(was family[variant])`. A node proposal never moves a node.
- **Deleting.** Deleting the last version of a library node removes its registry name, so its family and variant pair is free again. When that was the family's last variant, the family goes too.

## Guard node

A Guard watches values and stops the run when a rule trips. Its config lists `inputs` (the names of its input ports, wired from the values to watch) and `rules`, each with an `expression` over those names (e.g. `cost > 5`, evaluated like a Condition expression), a `message`, and optionally `window_s` and `count` (both or neither): the rule trips when the expression is true `count` times within `window_s` seconds (by default once). The first trip is the only one per run: it stops the run with the reason `guard:<message>`, wakes the Operator with a `guard` wake, and pages you over Telegram until you acknowledge.

## Display node

A Display node has a `markdown` input and an `html` input. Wire an HTML page into `html` and the window shows it rendered below the markdown, in a frame closed off from TeamAI that loads nothing from the network: inline everything it needs (styles, scripts, images as data). Keep secrets out of it: browsers still let a page tell another computer something, so a hostile page could send out what it shows, even from a node with no network. A page that tries to navigate its frame away (a meta refresh, `location.href = ...`) to a web address is blocked too. A page over 2 MB fails the node. Click its card and a floating window opens with the latest value rendered as markdown and the time it arrived. The window updates when the node gets a new value in a live run, and a run finishing opens nothing. Windows drag by their header, resize, and several can stay open together. The value is rendered safely: raw HTML such as `<script>` or `<img onerror>` does not run and loads nothing. On a phone the window fills the screen below the workflow picker, and `Collapse` shrinks it to its title bar; the `Display` button in the phone's top bar opens it, since there are no cards to click.

Optionally set the node's `buttons` config (e.g. `["previous", "next"]`). The window then shows those buttons, the node waits for a click and emits the clicked label on its `action` output (text). Wiring `action` to an Operator input pages through a document without a Human input step. If the window is closed, the usual input dialog asks instead; on a phone the window opens by itself.

## Webhook input node

`webhook_input` (Webhook input) has one output, `body` (json). In a run started by a signed post to a webhook, `body` is the posted body. In any other run it is the node's `sample` setting, so set `sample` to a realistic body to test the flow. The node must sit at the top level of the workflow, not inside a box or group, and a workflow may have only one. See [Webhooks](webhooks.md).

## Webhook post node

`webhook_post` (Webhook post) has one input, `body` (json), and one output, `reply` (json). Its `destination` setting names a destination: an address and a secret kept in `Settings → Webhooks`, not in the workflow. The node sends the body signed to it and outputs the reply. In a package the same name is looked up in the package's own `destinations.json`, and the post is queued and sent from there, so `reply` is `{"queued": "<post id>"}`. See [Webhooks](webhooks.md) and [Packages](packages.md).

## Codespace node

A built-in node (family `code`) that starts a throwaway GitHub Codespace on a ref, runs its `commands` there in order, optionally starts a `serve` command and returns a `result` (status, per-command exit code and output tail, and the port's URL), then deletes the Codespace. It is a `write` node: it waits for your approval, and changing its commands or serve settings asks again. Settings, billing and setup are on the [Codespaces](codespaces.md) page.

## Storage node

A built-in node that stands for one folder of files, with one output, `files`. Wire `files` into a Python or library node input to give that node the folder.

- **Managed** (default): TeamAI makes `data/storage/<workflow>/<node id>/`, with a size cap (`cap_gb`, 10 GB by default). No path approval is needed.
- **Existing folder:** set `path` to a folder on your disk. The path, and `access`, need your approval. Your own save gives it for a path that you wrote yourself and that goes through no link; a folder that the Operator chose waits for its proposal, also when you change the access (see [Approvals](approvals.md)); `read-write` is approved separately from `read`. Rewiring a code node to another Storage node, or to one whose path or access changed, asks again.
- **Access** is `read` (default) or `read-write`. A read-write node can create, change and delete files in the folder; for a managed node the cap counts all its files, for an existing read-write folder only what the run adds; a run over the cap is stopped with `storage full (limit 10 GB)`. The cap is checked about once a second and at the end, not enforced as a quota. A run is refused when the disk holding a read-write folder has under 2 GB free.
- **On the canvas** the node lists its files (the newest 500), newest first, with sizes and times, and previews for images, audio, video and text. `Upload` adds files to a managed node (up to 2 GB each, within its cap); `Delete` asks first. Only raster images, audio, video and plain text open in the page; everything else, SVG and HTML included, downloads. The phone has a `Files` button and window.
- **Removing keeps the files.** Removing the node or deleting the workflow leaves the folder. `Storage…` in the workflow menus lists the leftovers with their size and deletes them. A new or imported workflow cannot take the name of a deleted one that left files there. Duplicating the node or importing a workflow gives the copy a new, empty folder; export carries no files.
- **The Operator** can add Storage nodes and read a listing of their files (`list_storage`: names and sizes, not contents).

## Service nodes

Two built-in nodes (family `code`) run a program that stays up and answers requests. Each service start waits for your approval, and the approval page lists the image or program, settings and ports.

- **App** (`app_service`): runs an installed program in the same sandbox as code nodes, with no time limit. The app must listen on `0.0.0.0:<port>` inside the sandbox; on a Mac on `127.0.0.1:<port>`, and there `/storage/<name>` works in its arguments and variables only, where it becomes the folder's real path. From the machine you reach it at `http://127.0.0.1:<loopback port>`. With network off it can answer but not dial out. Mounts and the program's folder pass the same path guard Storage uses, so hidden folders under your home (such as `~/.local` or `~/.pyenv`) are refused: install apps somewhere like `/opt/<app>`. On a Mac `/opt`, `/Applications` and `~/Applications` are refused too: use a folder of your own, such as `~/apps/<app>`. A writable Storage keeps its cap while the app serves, and a full one stops it with `storage full`.
- **Docker** (`docker_service`): runs a container under rootless Podman as `harness-operator`, with the image pinned by digest. In Part 1 a container with ports needs network on, and network on includes the home network (its approval page says `network: on. home network: on`). Ports publish on 127.0.0.1 only. There are no Storage mounts yet. Set it up once with `sudo scripts/setup-operator-user.sh --podman`, which gives `harness-operator` a free subuid range, linger, the wrapper and its sudo rule. Until then the node reports it is not set up.
- **Reach.** Each exposed port is `machine` or `home`, served through the harness proxy. The internet is never offered. Ports below 1024 and 7440/7441 are refused. Two nodes cannot share an outside port: the second start fails with "port N is already in use on this machine".
- **`TEAMAI-EVENT` lines.** A service prints `TEAMAI-EVENT <json>` on stdout. Each line becomes one record on the node's `events` output and starts its own round downstream. The next record waits until the downstream nodes took the previous one. A bad line is skipped and logged. A record that is an error (a dict whose `level` is `error`, `critical` or `fatal`) wakes the box's agent if it has one; so does a plain output line matching `ERROR`, `CRITICAL` or `FATAL`, or a Python traceback. See "Box agents". Rounds downstream of a service skip the per-node iteration cap; the spending limit, the ceiling and Stop still apply.
- **Serving runs.** The run shows `serving` and stays live until its last service stops. While a run of the workflow holds a service, starting another run is refused with "a run of this workflow is serving: stop it first". Services stop when the run ends, and the harness removes leftover containers at startup. A service that crashes fails its node and the run, so the run's other services stop too.
- **Stop service.** Each service node shows its address and a `Stop service` button. A node with an exposed port also counts the connections made to that port ("N connections from outside"; a browser may open more than one per page); visits to its own address are not counted. You can stop one service with it; the Operator cannot press it, and instead proposes a timed stop that you approve. `Stop` on the run stops everything.
- **Timed stops.** The Operator can propose a stop in 1 to 10080 minutes with a reason (`propose_service_stop`). You approve it. A pending one closes if the service stops first.

## Box agents

A group or master node (a box) can have an agent: a Claude Code subagent that looks after it while its workflow runs. It needs the Claude Code Operator and exists only while that Operator runs.

- **Profiles.** Settings → Agents lists the permission profiles. Every profile can read its box's runs, logs, inside and service logs. A profile adds actions from four: re-run a step, run the box's tests, restart its service, stop its service. An agent that runs its box's tests reads how they went in short form: counts, then which ones failed, then one failure's checks, cut short. A new profile starts read only.
- **A box's Agent section** has a Profile and Instructions (what to watch for, up to 4000 characters). The agent can do only what its profile allows, checked on every call; everything else it reports to the Operator, who proposes it to you.
- **What wakes it.** A node failing in the box, its service logging an error, or a connection from outside reaching its service. A service signals an error with a `TEAMAI-EVENT` record whose `level` is `error`, `critical` or `fatal`, or a plain line with `ERROR`, `CRITICAL` or `FATAL`, or a Python traceback. Failures wake at once. Errors wake at once the first time, then at most once a minute with a summary; connections at most every five minutes, with up to 5 sample addresses.
- **Proposals.** The Operator can propose an agent for a box (give, change, remove) and new profiles. A profile change that only takes actions away applies at once. A new profile, a wider one, or any agent change comes to you as a proposal. If the box or profile changed since, the proposal is rejected when you approve it.
- **A box inside an open group** shows its agent read-only in the inspector, with `Remove agent`, or `No agent`. To give it one, the Operator proposes it.
- **A copied box has no agent.** Duplicate a box and choose its agent again.
- **Turning a box into a master node** keeps the box's own agent. Agents of boxes inside it are not kept in the version, so a workflow that uses the master node, or ungroups it, gets none of them.
- **Monitor mode.** While the Operator is in monitor mode, box agents only read: each of the four actions is refused with `monitor_mode`.

## Agent steps

An agent step is a node for judgment work: judging research, rewriting a translation so it reads naturally. It hands its instructions and its wired inputs to a Claude Code subagent of the Operator and outputs the subagent's answer. Unlike the LLM call node, which makes one model call billed per token, an agent step takes many turns and bills to your Claude subscription. It needs the Claude Code Operator: while that is not running, the step waits.

- **Settings.** Instructions, the input names (up to eight), the output and a Profile. The output is text, or JSON with an optional JSON Schema. An answer that does not fit is refused back to the agent, which tries again.
- **Profile.** Only you set a step's profile. It lists the tools the agent may use: `web` (WebSearch, WebFetch) and `files` (Read, Write, Edit, Glob, Grep). With neither, the agent only thinks over its inputs. A step with no profile does not run. The Operator adds a step with an empty profile and asks you to set it. A box agent's profile never applies to a step.
- **Files.** A step with `files` gets a scratch folder, `steps/<run id>/<step path>/` in the Operator's work folder. It is removed when the run ends.
- **A limit.** Claude Code's permission rules apply to the whole Operator session, not to each subagent. A `files` step can read what the Operator can read, and writes without a prompt only under `steps/`, so a files step can read and write other steps' scratch folders. A workflow whose steps have `web` gives its Operator web search and fetch too, without asking, in monitor mode too. The rules are written when the Operator starts, so a profile widened while it runs takes effect at the next Start.
- **Several at once.** Steps in the same run, or in several runs, wait together and the Operator runs their agents in parallel.
- **In a test.** An agent step gives back the answer the test supplies, so a test never wakes the Operator or bills the subscription. A box test is given an answer for each step by its path inside the box.
- **Boxes.** A step can sit inside a group or a master node. A master node keeps each inner step's settings, profile included, because you approve it when you publish. The proposal page lists each inner agent step with its profile.

## Tools for LLM nodes

Any node can be a tool. Wire its `as tool` handle to an LLM node's `tools` handle.

- The LLM is offered only the nodes wired to it, named after the node's title, described by the node's description.
- Inputs you wired on the tool node are fixed; its free inputs become the tool's parameters (library nodes describe each one).
- The LLM node loops: call, run the tool, feed the result back, up to `max_tool_rounds` (default 8), then it fails.
- A tool edge that forms a cycle (a node its own tool, two LLM nodes each other's) is refused, and so is a tool edge into a node that takes no tools.
- Tool calls show in the run's timeline under the LLM's step, with arguments and results, live. The node sidebar's `Last run` tab shows a node's last run: start and end, inputs, outputs, timestamped log lines and tool calls. During a run it shows the previous finished run until the node finishes in this one.
- Wiring a tool is an ordinary edit. A tool is gated like a step: unapproved code is refused, and a `write` tool waits for you.

## Tests

A node proposal from the Operator carries a test: the Operator runs the draft on its own with fixed inputs and expected outputs, and the proposal shows the result. Approving a node proposal needs a passing test of exactly the proposed code and settings; any change means a new test. Older node proposals without a test stay approvable.

- A draft reaches only the sites of the services it declares (see [Paid services](services.md)), over HTTPS, through a proxy. Reaching any other site fails the test.
- A draft that asks for the home network (`lan`) or ports of this machine (`host_ports`) waits for you, and the approval names exactly what it asks for. Approve that test to grant them for its one run: it then reaches the internet as an approved node does, its sites are not recorded ("not recorded: home network or this machine's ports granted") and it gets no site check. Rejected, it never runs. A node proposal of that spec asks you again: the proposal's approval is what grants them to the node.
- A test that needs a key, calls a paid service, or is a draft asking for the home network or this machine's ports waits for you. Its approval shows the draft's code, and says that its outputs and log go back to the Operator. Waiting tests show in the Proposals panel and its badge, and on the phone page. Approve one to run it, or reject it. Free tests start at once.
- A test of a node with Storage ports gets a folder for each. A port the Operator names reads that Storage node of the workflow, read-only, and the test waits for you: the card says `Reads your files: <port> ← <Storage> (managed folder | a folder you chose), read-only`. Every other Storage port gets an empty scratch folder. What the node writes goes to scratch and is deleted when the test ends; the results list those files per port, with names and sizes, and nothing is saved.
- At most 3 tests of a workflow are running or waiting at once. A test left running by a restart ends as an error, "TeamAI restarted before the test ended".
- A test shows each output's rule and match, the sites the draft reached (connections and bytes), the node's log tail and its cost.
- A test of an approved library version shows `reached` as "not recorded: approved network" and gets no site check.

## Master nodes

A master node is a box of approved nodes and their wires, used as one node. Group nodes on the canvas into a box, test it, and publish it to the library.

- Group refuses a selection that a tool wire crosses, and keeps the Operator, the goal, loops and Storage outside. A back wire from a node inside to the Operator, such as a review Display's answer, crosses: it leaves the box on an output and still wakes the Operator.
- The Operator never groups nodes on the canvas itself. It asks with `propose_group` for a plain box (nothing tested or published; Approve groups the nodes as they are then), or reads a box with `get_box`, tests it whole with `run_test` and proposes it with `propose_master_node`. A master proposal names either a box already in the workflow or the nodes to group.
- A proposal needs a passing test of exactly its spec. Any change means a new test.
- Approving publishes the master node, and also each changed inner node as its own next version and each nested group as a master node of its own. The page lists every version number it will publish.
- Keep boxes small. A big box is hard to read and to check, so refuse it and ask the Operator to split it.

## Adding a node type

Create one file under `backend/app/nodes/builtin/`, subclass `NodeType` (set `family`, `name`, `title`, `inputs`/`outputs` as `Port`s, a pydantic `Config`, and `async run(self, ctx, inputs, config)`), then append the class to `BUILTIN_NODES` in `backend/app/nodes/builtin/__init__.py`. The inspector renders the form from the `Config` JSON schema; use `ui = {"widgets": {"field": "code:python"}}` and similar `ui.widgets` hints to pick editors. Override `ports(config)` for config-dependent ports.

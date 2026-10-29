# Node library and node types

TeamAI is a ComfyUI-style canvas for agentic workflows. A workflow is a graph of nodes. This page covers the reusable node library, two special nodes (Guard and Display), using any node as a tool for an LLM node, and adding a new built-in node type.

## The node library

The library holds code nodes that every workflow can use. Each one has a name, ports, settings, declared secrets, declared packages, an `effect` (`read` or `write`) and a description. The description is also what an LLM reads when the node is wired to it as a tool.

- **Versions.** A version never changes once saved. A new save makes the next version beside the old ones, and both stay placeable. A placed node keeps its type, `lib:<name>@<v>` (e.g. `lib:github-issues@2`), so a new version never alters a workflow that did not choose it. A node on an older version says so on its card, with a `Use vN` button (an ordinary edit; the Operator can do the same through `update_node`).
- **Save to library.** The Python node's sidebar has `Save to library`: it turns the snippet into a library version straight away, since the code is yours. The dialog shows the code it publishes, read-only. While the node's card says `code waits for approval` the button is disabled: that code is the Operator's, and only its proposal approves it (the backend refuses such a save with 409 `code_waits_for_approval`). The Operator cannot save to the library; it proposes.
- **Library view.** From the palette: every node and version with its effect, secrets (and whether each is set), packages, the workflows that use it, when it last ran, and the proposal it came with. `Delete` removes a version. It is refused while any workflow uses it, your own or a shipped example, or a live run's graph does (the 409 names them, a run as `run <id>`). A deleted version's number is never given again, so `lib:<name>@<v>` in old exports and run history always means the same code. Deleting is yours alone; the Operator has no delete.
- **Packages.** Pins must be exact, `name==version`. Each distinct set of pins gets its own virtualenv under `data/library-envs/`, shared by every version with the same pins, so v2 can bump a pin while v1 keeps its own. Each install command (creating the venv, `pip install`) is given 600 s. A failed install shows its output on the proposal or save. Deleting a version removes the environments no remaining version uses. A version with no packages runs on the backend's own Python.
- **A package's install step is code too.** `pip install` can run the package's own build code, and that runs outside the node's subprocess, as you. That is why packages are approved together with the node: read the pins before you approve.

Library code runs in a killable subprocess like the Python node's, with `inputs`, `goal`, `config` and `secrets` in its namespace. It is not sandboxed.

## Guard node

A Guard watches values and stops the run when a rule trips. Its config lists `inputs` (the names of its input ports, wired from the values to watch) and `rules`, each with an `expression` over those names (e.g. `cost > 5`, evaluated like a Condition expression), a `message`, and optionally `window_s` and `count` (both or neither): the rule trips when the expression is true `count` times within `window_s` seconds (by default once). The first trip is the only one per run: it stops the run with the reason `guard:<message>`, wakes the Operator with a `guard` wake, and pages you over Telegram until you acknowledge.

## Display node

A Display node has one `markdown` input. Click its card and a floating window opens with the latest value rendered as markdown and the time it arrived. The window updates when the node gets a new value in a live run, and a run finishing opens nothing. Windows drag by their header, resize, and several can stay open together. The value is rendered safely: raw HTML such as `<script>` or `<img onerror>` does not run and loads nothing. On a phone the window fills the screen below the workflow picker, and `Collapse` shrinks it to its title bar; the `Display` button in the phone's top bar opens it, since there are no cards to click.

Optionally set the node's `buttons` config (e.g. `["previous", "next"]`). The window then shows those buttons, the node waits for a click and emits the clicked label on its `action` output (text). Wiring `action` to an Operator input pages through a document without a Human input step. If the window is closed, the usual input dialog asks instead; on a phone the window opens by itself.

## Codespace node

A built-in node (family `code`) that starts a throwaway GitHub Codespace on a ref, runs its `commands` there in order, optionally starts a `serve` command and returns a `result` (status, per-command exit code and output tail, and the port's URL), then deletes the Codespace. It is a `write` node: it waits for your approval, and changing its commands or serve settings asks again. Settings, billing and setup are on the [Codespaces](codespaces.md) page.

## Tools for LLM nodes

Any node can be a tool. Wire its `as tool` handle to an LLM node's `tools` handle.

- The LLM is offered only the nodes wired to it, named after the node's title, described by the node's description.
- Inputs you wired on the tool node are fixed; its free inputs become the tool's parameters (library nodes describe each one).
- The LLM node loops: call, run the tool, feed the result back, up to `max_tool_rounds` (default 8), then it fails.
- A tool edge that forms a cycle (a node its own tool, two LLM nodes each other's) is refused, and so is a tool edge into a node that takes no tools.
- Tool calls show in the run's timeline under the LLM's step, with arguments and results, live. The node sidebar's `Last run` tab shows a node's last run: start and end, inputs, outputs, timestamped log lines and tool calls. During a run it shows the previous finished run until the node finishes in this one.
- Wiring a tool is an ordinary edit. A tool is gated like a step: unapproved code is refused, and a `write` tool waits for you.

## Adding a node type

Create one file under `backend/app/nodes/builtin/`, subclass `NodeType` (set `family`, `name`, `title`, `inputs`/`outputs` as `Port`s, a pydantic `Config`, and `async run(self, ctx, inputs, config)`), then append the class to `BUILTIN_NODES` in `backend/app/nodes/builtin/__init__.py`. The inspector renders the form from the `Config` JSON schema; use `ui = {"widgets": {"field": "code:python"}}` and similar `ui.widgets` hints to pick editors. Override `ports(config)` for config-dependent ports.

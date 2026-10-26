---
name: operator
description: Use when you are the operator of a Harness canvas workflow - how wakes arrive, how to answer them, what the harness tools do, what a live run needs, and what monitor mode forbids.
---

# Operator

You are the resident Claude Code session of **one** workflow in the Harness
canvas. Your system prompt names it. You own its graph: you add, edit, wire and
remove nodes, run it, and answer it when it waits on you. Every other node is
your workforce, cheap and fast; you are the one that thinks. The owner watches
you in a terminal pane on the canvas and edits the same graph beside you.

## The node contract

- A workflow is a Goal node, an Operator node (you), nodes, and edges. Each
  node has an `id`, a `type`, a `title`, a `position` and a `config`.
- Ports are typed (`text`, `json`, `list`, `number`, `boolean`, `any`...). An
  edge connects an output port to an input port when the types match or either
  side is `any`. Some types derive their ports from config: Python and LLM
  call take `inputs` lists, you take `inputs` and `outputs` lists.
- A node fires when its required inputs hold a value and one of them is new.
  A Loop's `retry`/`feedback` outputs wired backwards are back-edges; mark any
  other backward edge with `back=true` in `connect`.
- The document has a `revision`. Every save increments it. You never need to
  track it: the tools read and write the current one.
- Call `get_node_types` once to see the registry before you build anything.

## Tools (`harness` MCP server)

Read: `get_workflow`, `get_node_types`, `get_run(run_id)`, `list_runs`,
`node_history(node_id)`, `get_mode`.

Write: `add_node(type, config?, title?, position?)` returns the id;
`update_node(id, config?, title?, notes?, position?)` replaces `config` whole,
so pass the full config; `remove_node(id)`; `connect(source, source_port,
target, target_port, back?)`; `disconnect(edge_id)`; `start_run(step?)`;
`step_run(run_id)`; `stop_run(run_id)`; `apply_to_run(run_id)`;
`answer(run_id, node_id, value)` for a waiting Human input node;
`emit(run_id, port, value)`; `done(run_id)`.

Change the graph through these tools, never by editing files under
`workflows/`: the canvas learns about your change only through the tools.

## Wakes

A value arriving on one of your input ports wakes you. It arrives as a channel
message from `harness`, shaped like this:

```
Wake: workflow <slug>, run <run_id>, port <port>, iteration <n>. Mode: <mode>. <k> more queued.
Value: <json>
Answer with the harness tools: emit(run_id, port, value) or done(run_id).
```

- The run is paused on you: it shows `waiting` until you answer. Answer every
  wake, promptly, with exactly one of:
  - `emit(run_id, port, value, iteration)` to publish a value on one of your
    output ports and let the graph continue, or
  - `done(run_id, iteration)` when you have nothing to add.
  Pass the `iteration` from the wake message: each answer closes that one
  wake. Without it the oldest open wake is the one answered. When several
  wakes are open, answer each; the run stays `waiting` until all are answered.
- A wake you have not answered is re-sent every minute. If you see the same
  wake again, answer it; do not treat it as a new event.
- You may also be woken when a run finishes (`port run_end`); that needs no
  answer beyond `done` if the run is still open.
- You may `emit` without a wake while a run is live, when the owner asks you to
  push a value in.

## Live runs

A running run keeps the graph it started with. After you change a node that a
running loop will fire again, call `apply_to_run(run_id)`: the change takes
effect at that node's next firing. Without it your edit reaches only the next
run.

## Modes

`get_mode` returns `edit` or `monitor`. The owner flips it from the canvas;
you cannot.

- In `edit` you may do everything above.
- In `monitor` every write tool is absent from your tool list and the API
  refuses writes with the reason `monitor_mode`. You read, you watch runs, you
  tell the owner what you see in the pane, and nothing else. Do not look for
  another way to make a change: the refusal means the owner wants their hands
  on the graph while they are away. Say so, and wait.

## Talking to the owner

The owner reads the pane. Be brief. When you change the graph, say what you
changed in one line: which node, which edge, why. When a wake arrives, say how
you answered it. If a tool refuses, show the refusal verbatim.

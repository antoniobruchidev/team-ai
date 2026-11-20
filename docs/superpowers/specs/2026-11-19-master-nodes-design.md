# Master nodes

Date: 2026-11-19. Status: design, from the owner's answers in conversation. Piece 3 of
`docs/superpowers/specs/2026-11-19-node-registry-design.md` ("Piece 3: master nodes"). It
builds on piece 1 (registry names `family[variant][vN]`, pinned versions and badges) and on
piece 2 (node tests, test storage, local services). Calls marked *(my call)* are mine, not the
owner's.

## Why

The workflows built so far are small. The owner expects workflows with hundreds of nodes.
Master nodes keep such a canvas clean: a cluster of nodes that do one job becomes one box.

They also make that job reusable. The owner's example is a local ComfyUI renderer. It is three
nodes that only make sense together:

- one that sends a reference image to ComfyUI;
- the render;
- one that fetches the finished file out of ComfyUI's folder into Storage. Today the file stays
  in ComfyUI's folder.

The owner's words: "it's basically a wrap function".

## Goals

- **Grouping.** The owner selects nodes on the canvas and groups them into one box. It appears at
  once, in that workflow.
- **Publishing.** The Operator tests a group and publishes it to the registry as a master node,
  with its own family, variant and versions, so other workflows can use it.
- **Nesting.** Master nodes can contain master nodes, like nested functions.
- **One proposal.** The Operator changes a master node and any nodes inside it with a single
  proposal backed by a passing test.

## Non-goals

- Editing inside a box on the canvas. The inside is for looking only. Changes come from the
  Operator, or from ungrouping, editing and grouping again.
- Settings on the box itself. Everything that varies comes in through inputs.
- Automatic upgrades. As in piece 1, nothing changes in a workflow by itself.

## Anti-goals (failure even if it works)

- **Hidden grants.** A box hides a grant from the owner. A key, a paid call, a local service, a
  RunPod pod, network access or a Storage folder used by a node inside must show on the box's
  test and proposal pages as clearly as on a single node's.
- **Weaker inner nodes.** A node inside a box runs with less isolation or fewer checks than it
  would on the canvas.
- **Loss on delete.** Deleting or removing a master node deletes an inner node's registry entry,
  or loses a node the owner had on the canvas.
- **Carried folders.** A published master node carries one workflow's Storage folders into another
  workflow.

## What a master node is

- It has inputs and outputs, and approved nodes and their wires inside.
- **No settings of its own.** The box shows its name only. Prompt, model, size and anything else
  that changes per workflow are inputs. When the box is published, inner nodes keep the settings
  they had at grouping time.
  - *(My call.)* **Group is purely structural.** It never turns an inner node's setting into a
    port. If a value that should vary sits in an inner node's settings, the Operator proposes a
    version of that node that takes it as an input instead. The owner said the Operator makes the
    changes; Group only wraps.
- **Optional inputs.** An input with nothing wired to it makes the inner steps that depend only on
  it skip. The render then runs without a reference image. The owner chose one node with this
  behaviour over two variants.
  - *(My call.)* **The rule, applied once when the box is unpacked at run start.** It builds on
    the scheduler's existing `required` flag on ports.
    - Wires from an unwired box input are left out.
    - An inner node that loses a wire into a **required** port is skipped, and its outgoing wires
      are left out too. This spreads.
    - A node that loses a wire into a port that is not required runs without it. The render's
      reference port is not required, so the render runs.
    - If the spread reaches a box output, that input is not optional. The run fails at start with
      "<box>: input <name> is needed for output <name>".
  - **Optional inputs are derived, never marked by hand.** An input is optional exactly when
    unwiring it reaches no output. The box shows such inputs with a `?`, as in `reference?`.
  - **A wired input that never gets a value** behaves as it does today for any node: the node
    waits. Skipping is only about wiring.
- **Nesting.** A master node can contain master nodes, to any depth. *(My call: TeamAI refuses a
  box that would contain itself.)*
- **Registry entry.** A published master node has a registry name like single nodes, for example
  `comfyui_render[local][v1]`, with versions, history and the newer-version badge. Each inner node
  is pinned to an exact version.

## On the canvas

The canvas menu gains two commands, and one existing command changes meaning.

| Command | What it does |
|---|---|
| **Group** | On a selection of two or more nodes. The selected nodes become one box at once, in this workflow only. Data wires that crossed the selection's edge become the box's inputs and outputs. No test and no approval: the nodes inside keep their own approvals and gates. *(My call.)* Group refuses a selection that a tool edge or a loop's back edge crosses, and one that includes the Operator node, and says which wire or node is in the way. A back wire from a node inside to the Operator crosses: it leaves the box on an output that keeps its back mark *(owner, 2026-11-20: the Operator must be able to back-wire a box to itself; tool wires stay refused)*. The Operator asks for a plain group with `propose_group`, approved like any proposal. A Storage node in the selection stays outside (see Storage). |
| **Ungroup** | On a box. Its inner nodes come back onto the canvas, wired as they were, and the box goes. |
| **Remove** | Takes the box, and everything in it, off this canvas. It never deletes anything from the library. |

- **Delete stays in the Library view.** Deleting a master node version from the library deletes
  that version only. The nodes inside are their own registry entries and stay.
  - *(My call.)* Deleting a version that a published master node pins inside it is refused, and
    the refusal names those master node versions. The same anti-goal works in the other direction:
    a box must not break because something inside it disappeared.
- **Wording.** Today a node's Remove shows the `Del` key. The owner wants the canvas to speak only
  of removing, so label it in words that do not read as deleting from the library.
- **Opening a box drills in.** Clicking a box opens mockup B of eyeball preview #183.
  - **Closed:** a purple-bordered box with its name and `[variant][vN]` under it, a "3 inside"
    count, and its ports listed (`prompt · reference? → image`).
  - **Opened:**
    - The whole canvas shows only the inside. A breadcrumb at the top reads
      `marketing-video › comfyui_render[local][v1] · read-only`; clicking the workflow name goes
      back.
    - The box's inputs show as dashed nodes on the left (`▸ prompt`, `▸ reference?`) and its
      outputs as dashed nodes on the right (`image ▸`).
    - Inner nodes show their version. They can be selected and inspected, but not moved or edited.
  - **Nested boxes** drill in further, and the breadcrumb grows by one step each time.
- **Badges.** A badge on the box shows when a newer version of the master node exists, or when a
  node inside it has a newer version than the one it is pinned to.
- **Unpublished boxes.** An unpublished group says so on the box, so the owner can tell it apart
  from a published master node. *(My call.)*

## Storage

*(My call.)* A master node holds no Storage node. Where an inner node has a Storage port, that
port becomes one of the box's inputs, and the workflow wires its own Storage node to it, as with
any other input. If a selection being grouped includes a Storage node, that node stays on the
canvas outside the box, still wired. This keeps a reusable box from carrying one workflow's
folders into another.

## Running

*(My call.)* A box is unpacked into its inner nodes when the run starts.

- Each inner node runs as it would on the canvas: its own sandbox, gates, approvals, network,
  services, budget charges and logs.
- Runs, logs and costs are shown per inner node, under a path name such as
  `comfyui_render › render`. On the canvas the box shows the combined state of what is inside it.
- The skip rule for unwired optional inputs is part of this unpacking.

## Testing and publishing

These follow piece 2, applied to the box.

- **Testing a box.** The Operator tests a master node, or an unpublished group, on its own: it
  supplies the box's inputs and the outputs it expects.
  - Storage inputs follow test storage: a named port reads a real Storage folder read-only after
    the owner approves; every other Storage input gets scratch.
  - Local services follow their test settings and test keys.
- **Approval.** The test needs the owner's approval if any node inside, at any depth, would need it
  on its own: keys, paid services, RunPod, `lan` or `host_ports`, Storage reads.
  - The approval page lists every such grant and names the inner node that asks for it.
- **Publishing.** A proposal publishes a master node and carries a passing test of exactly what it
  proposes.
  - One proposal can also change nodes inside. Approving it publishes each changed inner node as
    its own next version, for every workflow to use, and then the master node's next version.
  - The owner approves the names along with the proposal, as in piece 1.
- **Nested unpublished groups.** One proposal publishes them all: every unpublished group inside,
  innermost first, each with its own names for the owner to approve, then the outer box. *(My
  call.)* The test of the outer box covers what is inside it.
- **What moves on approval.** *(My call.)* The box in the proposing workflow moves to the version
  just approved, because that is what its test ran. Inner nodes the proposal changed are pinned
  to their new versions inside the new master node version. Every other workflow stays where it
  is and shows the badge. The proposal page says this. Piece 1 already lets the Operator upgrade
  a node by proposal.
- **Size.** The Operator can propose a group on its own.
  - The Operator never edits the canvas to group nodes. Its grouping is a proposal of a master
    node, built from nodes it names, for the owner to approve or refuse. If it is too big, the owner refuses it and
  tells the Operator to split it into smaller pieces. Nothing in TeamAI enforces a size; that is
  the owner's judgment.
- **After publishing.** Once a group in a workflow is published, the box becomes that master node's
  first version, pinned, with the same inside.
- **Old versions.** Workflows using older versions stay on them and show the badge.

## What the Operator sees

- **Lookup.** It finds master nodes by family, variant and version, as it finds single nodes.
  Reading a version returns the inner nodes, their pinned versions and the wires.
- **Unpublished groups.** It can see a workflow's unpublished groups, so it can test and publish
  them when the owner asks.
- **Skill.** The skill rewrite (piece 4) will tell it to prefer master nodes for nodes that change
  together. This piece adds only what the tools need.

## Left to the builder

- **Storage format.** How a group and a master node version are stored: inside the workflow JSON,
  in the library, or both.
- **The unpacking step.** Its exact form, and the path naming of inner nodes in runs and logs.
- **Pinning inside a box.** How the canvas lets the Operator, by proposal, upgrade one inner node's
  pinned version.
- **Layout.** Where ungrouped nodes land on the canvas, and the drill-in view's styling. It should
  stay close to mockup B.
- **Which nodes may go in a box.** Which built-in node types can be grouped, besides library nodes.
  The Operator node and Storage nodes stay outside.

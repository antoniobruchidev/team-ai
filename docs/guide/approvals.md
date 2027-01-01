# Approvals

TeamAI is a ComfyUI-style canvas for agentic workflows. Each workflow has an Operator, a resident Claude Code session that can edit the graph and write code. This page explains what you must approve before that code runs.

Code the Operator wrote runs only once you approve it. Code you write yourself does not wait.

## Code proposals

A code proposal (`propose_code`, for the code of a Python node the Operator saved in the graph) approves exactly the submitted code. Edit it afterwards and it waits again; the same text copied elsewhere needs nothing new, unless it would run there as something else or with other folders. The proposal's `effect` must equal the node's saved `effect`.

Network, Storage and limits are approved the same way, as part of the code: a node's `network` and `lan` settings, its limits, and for each wired Storage node its kind, path and access. Changing any of them, or rewiring the node to a different Storage node, asks again. The card, the Telegram page and the phone page show `network: on`, and `home network: on` when `lan` is on. A Python node with none of these set keeps its existing approval.

## Node proposals

A node proposal (`propose_node`) adds a library node or a new version. Approving installs its packages first; if the install fails the proposal shows the error and stays open, and `Approve` again retries it. A node approval waits while another library save or install is in progress.

## What counts as approved

- Your own saves approve only the code they introduce (not the rest of the workflow).
- Your save approves a folder of a Storage node or an App when you wrote its path, and another access or size for a folder that was approved there. A path that the Operator wrote keeps waiting when you change the access or the size: only its proposal approves it, or you write another path. An import with another size counts as written by you.
- No save approves a path that goes through a link, because a run may have put the link there. The node waits and its warning says where the link leads. If you mean that folder, write it as the path. If you wrote the path yourself and the link is gone, your next save approves it. If the link was there already before the update to 0.3.3 and you later put a real folder in its place, the node keeps waiting: let the Operator propose it. A proposal approves the link together with the folder it leads to; if the link later leads elsewhere, the node waits again. This also holds for an import, a new workflow, the shipped examples and the first start. Links of the system that only root can change, such as `/home` to `/var/home` on some systems, do not count.
- On a Mac a folder can be named in several ways: `~/documents` is `~/Documents`. Only the spelling on the disk is approved. A path in another one waits, and its warning has the spelling to write.
- A Storage node that the Operator wired to a code node keeps waiting there when you change the code or the access. If you write a new path in that Storage node, your save approves the folder and that wire too.
- The approval of a folder holds in all your workflows. The Operator of another workflow can use that folder there with the same access and size without asking you again. With read-write it can also change and delete files in it.
- Importing or creating a workflow approves the whole file, except such linked folders.
- Builtin defaults and the shipped examples in `workflows/` (as a `git pull` left them) are approved at every start.
- One exception covers all of these: code a saved workflow ever held while it was not approved (the Operator's code, seen by the backend) is never approved by your save, an import, a new workflow or `Save to library`, even when your canvas carries it back after a merge or you re-import an export holding it. Only its proposal approves it; text you type yourself is new and approves as usual.
- A node whose code is not approved refuses to run (its card says `code waits for approval`) but can still be placed and wired.
- Deleting `data/runs.sqlite` (a database reset) forgets all approvals; at the next start every workflow on disk is approved again, except linked folders, because it is your machine and your files, so reset only when you trust what is in `data/workflows/`.

## Where proposals arrive

- **Telegram:** a page with `Approve` / `Reject` under it, re-sent until you answer. It reads `wants to <what>. Effect: <read|write>. Reach: … Secrets: … Packages: … Why: …`, each field cut so the facts before the why always reach the phone: the title at 80 characters, the reach at 300 (a longer reach is refused when proposed), the why at 300, and the whole message below Telegram's 4096 limit. A text reply to a decision page, or a message sent while only decision pages are open, gets "Approve or reject with the buttons; text does not decide." A proposal that gives the workflow access to a new folder of the computer is not approved there: see [Security](security.md).
- **Canvas:** the `Proposals` badge in the top bar opens the full case with the code (a diff for a new version) and `Approve` / `Reject` with an optional reason. A rejection's reason goes to the Operator.

Only these buttons decide: the Operator's `answer` and a relayed message never approve anything. In `monitor` mode the proposal tools do not exist.

## Writes ask every time

Every run of a node whose `effect` is `write` waits for you, with the exact inputs and the node's saved config next to them (where it writes to: a recipient, a repo; cut at 600 characters like the inputs), on the canvas and on Telegram, however the node is reached: as a step or as an LLM's tool call.

- `Approve` runs it.
- `Reject` on a step stops the run with the reason (`write rejected: ...`), and the node is recorded `failed` with that reason (its card and `Last run`).
- `Reject` on a tool call returns "refused" with your reason to the LLM and the run continues.

The Python node has an `effect` setting, `read` by default.

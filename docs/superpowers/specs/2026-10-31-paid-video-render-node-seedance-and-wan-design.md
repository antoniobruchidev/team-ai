# Paid video render node — design

Date: 2026-10-31. Brainstormed between the owner and the example-loop Operator.

## Intent

TeamAI is to become the place where the owner builds workflows that produce work for other
projects, starting with it2v (`/media/dev/it2v`), where the owner and Claude made the
"Time SXave" short and its motion mark. That work ran as terminal conversations and scripts,
so the owner never saw the pipeline: which step was running, what it cost, or where a take
was waiting for their judgment. The goal is to rebuild that pipeline as visible TeamAI nodes.
This document covers the first one, the paid video render node, because it is the costliest
step and sets the pattern every later paid-service node (image generation, GPU pods) will
reuse.

The node is a standalone TeamAI node. It does not call it2v's scripts; it writes its outputs
into the it2v repo in it2v's existing layout. The behaviour it ports is it2v's
`scripts/dispatch.py`, `scripts/dispatch_together.py`, `scripts/deepinfra_wan.py` and
`scripts/runspec.py`, which the owner used throughout and had no complaints about. Read those
files: they hold the validation rules, prices, polling and ledger logic to port.

## Goals

- Render one video clip from a spec through a paid provider, with the owner's explicit yes
  for every request that can cost money.
- Show the owner, before they decide, the full request and its estimated price.
- Keep it2v's run ledger layout exactly, so it2v's history and scripts stay valid.
- Fit the review loop: the Operator drafts the spec, the owner reviews and approves or
  rejects with a note, the Operator revises.

## Anti-goal (the owner's words: "spending money without my explicit approval")

Any path by which money is spent without the owner's explicit yes for that specific request
is a failure, however well the rest works. Concretely:

- One approval buys at most one provider submission. No batch mode.
- No automatic retry of a submission. A provider failure after acceptance is recorded and the
  node stops; a retry is a new approval.
- An ambiguous submit (timeout, 5xx, connection lost after sending) is recorded as possibly
  billed (`billed: "unknown"`) and never resubmitted by the node. Status polls and the clip
  download do not cost money and may retry.
- Nothing bypasses the approval: not the planned per-workflow/per-node trust switch
  (`docs/superpowers/followups.md`, "A trust switch"), which must never apply to this node;
  not an LLM node calling it as a tool; not the Operator, whose output port only supplies the
  spec.
- Prices are a table in the node's code. A price change is a new node version the owner
  approves. If the provider reports a cost, the ledger records both the estimate and the
  reported cost.

## Non-goals

- A budget cap (daily, per-workflow). Every charge already needs a yes; the owner can ask for
  a cap later.
- Image generation, Blender, post-processing, or the takes/choice window beyond what this
  node needs. Those are later projects (order agreed: render → image generation → headless
  Blender → deterministic post → a choice/takes checkpoint).
- Touching it2v's `shots.json`.
- Multi-repo cloud sessions. That question started this brainstorm but turned out not to be
  needed for this node.

## Providers and models (v1)

The two the owner used:

- **Seedance 2.5 on Together** (`ByteDance/Seedance-2.5`). The payload is the Together request
  body as-is: `model`, `prompt`, `resolution` (`480p`/`720p`), `seconds` (integer string, 4–30),
  `media.frame_images` (first and optional last frame as URLs). Price per second: 480p $0.115,
  720p $0.249. Asynchronous job, polled. See `dispatch_together.py`.
- **Wan 2.7 on DeepInfra**: `resolution` `720P`/`1080P`, price per second $0.10/$0.15,
  `duration`, `seed`, `first_frame`, and `first_clip` for chaining (accepts 2–10 s clips;
  the requested duration is the total length and must exceed the predecessor's). It returns
  a signed URL that expires in about 24 h. Inline images are capped at 61,440 characters
  upstream. See `deepinfra_wan.py` and `runspec.py`.

API keys are TeamAI secrets declared by name (for example `TOGETHER_API_KEY`,
`DEEPINFRA_TOKEN`), set by the owner on the canvas. The Operator never sees a value.
The node needs `network: true`, `lan: false`.

Provider facts were taken from it2v's code (written September–October 2026). The builder
rechecks them against the providers' current docs, since prices and limits change.

## The spec

The same shape as an it2v run spec, `runs/NNN-name.json`:
`id`, `brief` (one line the owner reads), `chain_from` (an earlier run id or null),
`payload` (the provider request) and `notes` (why this take, what changed). Frames in the
payload are referenced as files in a Storage folder, not URLs; the node hosts them (below).
If the spec has no seed (Wan), the node draws one and writes it into the spec file, so the
spec can be rerun exactly as written.

**Run ids and takes** (as in it2v, where a retry re-fires the same `runs/NNN-name.json`):
the Operator sends the full `id`. A new shot gets the next free `NNN` (the node refuses an
`id` whose number is taken by a different name). Another take of the same shot, with the
spec unchanged or revised, reuses that shot's `id`: the approved spec overwrites
`runs/NNN-name.json`, and the previous result is archived to `.attempts.jsonl` before the
new one is written. When a successful result already exists for that `id`, the card says so
plainly ("this re-spends on a run that already succeeded"), as `dispatch.py` warns today.

## The flow of one render

1. **The Operator drafts** the spec and emits it on an Operator output port wired to the
   render node. TeamAI's run record already keeps a copy of what the Operator emits.
2. **Free checks, before the card.** The node validates the spec locally (resolution,
   duration range, image size limits, frame files exist, provider and model known),
   resolves `chain_from` against the ledger (predecessor exists, succeeded, 2–10 s, the new
   duration is longer, its clip is in `assets/clips/`) and computes the price estimate. Any
   failure fails the node with a plain message, spends nothing and publishes nothing.
3. **The approval card.** The run stops at a card on the canvas and on Telegram showing the
   full spec, the frames, the provider and model, and the estimated price in dollars.
4. **Reject with a note**: the node fails with `write rejected: <note>` and the run stops, as
   the engine already does for a rejected write (`backend/app/engine/runner.py`, `_gate`).
   Nothing is written to it2v. The Operator reads the note, revises the spec and starts a new
   run, which brings a new card.
5. **Approve**: the node writes the spec into it2v's `runs/` under its id, hosts the
   frames (and, for a chain, the predecessor's clip), checks each hosted URL actually serves
   the file (it2v's `check_hosted`), submits once, polls, downloads the clip, and writes the
   result.
   - **Right after the provider accepts the job**, before polling, the node writes a
     provisional ledger entry (`ok: false`, the job or request id, `billed: "unknown"`,
     `status: "submitted"`). A run that dies mid-render (Stop, a backend restart, a crash)
     therefore never leaves a paid job without a ledger entry.
   - **Resuming a known job**: a later run may pick up a provisional entry's job id, poll and
     download it without resubmitting. Polling and downloading cost nothing, so this needs no
     new card; a new submission always does.
6. **The verdict.** A Display node with buttons shows the result to the owner. The Operator
   proposed buttons such as "keep", "another take", "revise"; the click comes back to the
   Operator, and "another take" means a new spec and a new card.

## Hosting frames and clips

Providers fetch first/last frames, and for a Wan chain the predecessor clip, from a public
HTTPS URL. TeamAI hosts them at `https://antoniobruchidev.mooo.info/f/<name>`, served from
`/srv/www/teamai-frames`, a folder that is public but not listed (no autoindex, outside the
browsable docroot, `X-Robots-Tag: noindex`). That nginx change was made in the owner's
`/media/dev/nginx_docker` repo; the owner reports it live, with mp4 support (2026-10-31).

- The node reaches the folder through a read-write Storage node of `kind: "folder"`,
  approved by the owner once.
- File name: the SHA-256 of the file's bytes plus its extension. The same frame reuses the
  same URL with no new upload, and the name cannot be guessed without the file.
- Frames are kept for a day (the owner's choice), then deleted. Each render run first
  deletes hosted files older than 24 hours. If no renders run, old files stay until the
  next one; deleting exactly on time would need a scheduled job in the harness, which is out
  of scope unless the builder finds it cheap.
- A frame already deleted is uploaded again when a spec needs it.
- **Clips are hosted only when a chain needs them** (the owner's choice). A spec with
  `chain_from` gets the predecessor's clip uploaded from `assets/clips/` to the same folder,
  named the same way (SHA-256 of the bytes, `.mp4`), and that URL goes to the provider as
  `first_clip`. The provider's own signed URL is never used for chaining, so its 24-hour
  expiry no longer matters and it2v's expiry check goes away.
- **Unhosting a clip:** when the owner keeps the chained result (the "keep" verdict), the
  hosted predecessor clip is deleted. If they ask for another take it stays hosted for the
  retry. Either way the 24-hour sweep removes anything left. The builder decides how the
  "keep" click reaches the node that deletes it.
- **Risk for the builder to verify first:** the hosted host is this machine. The sandbox
  runs with `lan: false`, and `followups.md` lists the hairpin path to the router's public IP
  as a gap to close. If the sandbox cannot fetch `antoniobruchidev.mooo.info`, the
  hosted-URL check (and anything else that needs the frames host) runs in the backend,
  outside the sandbox, rather than by widening `lan`.

## Outputs into it2v (the owner's choice: the same layout as it2v)

Written through Storage nodes of `kind: "folder"`, each approved by the owner once. Not one
mount of the whole repo: it2v's `.env` holds the provider keys, and a network-on node must
not be able to read it. So:

- `/media/dev/it2v/runs`, read-write (specs and the ledger);
- `/media/dev/it2v/assets/clips`, read-write (clips);
- the folder the frames come from (for example `/media/dev/it2v/assets/stills`), read-only.

The files:

- `runs/NNN-name.json`: the approved spec, with any drawn seed written back.
- `runs/NNN-name.result.json`: the ledger entry, written for success and failure alike:
  `ok`, job or request id, `video_url`, `local_path`, cost estimate, the provider's reported
  cost when there is one, `billed` (`true`, `false` or `"unknown"`), duration or seconds,
  resolution, and `hosted_url` when this run hosted a predecessor clip for its chain (a
  record of what was sent, not a durable link: chains always re-host from the local clip).
- `runs/NNN-name.attempts.jsonl`: when a take is redone, the previous result is appended here
  before the new result is written (it2v's `write_result`).
- `assets/clips/NNN-name.mp4`: the clip.

The node also outputs the clip path, the cost and the result, so a Display node can show the
take.

## What has to change in the harness (why this is a plan, not a library node)

The engine today asks the write approval before a node's code runs, and the card shows the
node's inputs, config and network setting (`runner.py`, `_write_decision` / `write_gate`).
So a library node alone cannot run the free checks first or put a computed price on the
card. This build needs:

1. **A quote step before the approval.** A write node can run a free, sandboxed preparation
   step whose output (the price, the validated request, any problem) appears on the card.
   The Operator's call is to make this generic, so the later paid nodes (image generation,
   GPU pods) reuse it; the builder decides the mechanism. The preparation step must not be
   able to spend money or publish: no network in that step is the obvious way to guarantee it.
2. **The price on the card**, on the canvas and in the Telegram message, prominent, in
   dollars.
3. **The render node itself**, built-in or library; the builder decides. If library, its
   versions still follow the proposal flow, so a price change is a new approved version.
4. **The guarantees in the anti-goal**, enforced by the engine where it can (no retry of a
   submission, the trust switch never skipping a node that spends money, the tool path
   asking the same card).
5. **The verdict window playing the clip.** If the Display node cannot show a video from a
   Storage folder, that is part of this build.

## Testing

Through `scripts/test.sh` and `scripts/test-web.sh` only. The providers are stubbed in tests,
as it2v stubs its sessions; no test spends money. Tests must cover, at least: a rejected card
sends nothing; an ambiguous submit is recorded as `billed: "unknown"` and not resubmitted;
a poll failure retries the poll, never the submit; a run stopped mid-render leaves a
provisional entry, and resuming it polls without resubmitting; the price on the card matches
the table; the ledger files match it2v's layout, including the archive to `.attempts.jsonl`.
UI claims (the card, the verdict window) are checked by the owner through eyeball tasks.

## Decided by the owner

- Standalone TeamAI nodes, outputs written into the it2v repo.
- Start with the paid video render node.
- Keep it2v's gate as it is: price, show, confirm, fire one.
- Host frames on antoniobruchidev.mooo.info, in a folder that is not listed.
- Keep hosted frames for a day, then delete them.
- The same ledger layout as it2v.
- The Operator writes the spec; the owner reviews and approves.
- The anti-goal above.
- No budget cap.
- Clips are hosted only when a chain needs them, and unhosted once the owner keeps the
  chained result.
- The design as a whole (approved 2026-10-31).

## The Operator's calls (the owner may override)

- Run ids: the Operator sends the full id; a take of the same shot reuses it, a new shot gets
  the next free number.
- A provisional ledger entry right after the provider accepts a job; a later run may resume
  polling it without a new card.
- Three narrow Storage mounts into it2v instead of the whole repo.
- File names from the SHA-256 of the bytes; deletion swept at the start of each render.
- Frames are hosted only after approval, so nothing is published for a spec the owner
  rejected.
- A rejected draft is not written to it2v's `runs/`; only approved specs become ledger
  entries.
- The quote step is generic, for later paid nodes.
- Render workflows are their own workflows, not example-loop.
- Verdict buttons "keep", "another take", "revise".

## Left to the builder

- The quote step's mechanism, and whether the render node is built-in or library.
- How the card lays out the spec and price on the canvas and in Telegram.
- Provider client details, polling intervals and timeouts (it2v's are a starting point).
- How the node finds the next free `NNN`.

# Run budget, ceiling and RunPod pods: design

Piece 3 of 3. Piece 1 put model prices in Settings → Models. Piece 2 priced paid services and made every
node's spending reach the run's cost. This piece puts limits on that spending, run by run. It also
closes ticket #27: a pod a node used is stopped and counted even when the node, or TeamAI itself,
dies.

## Why

- A run can spend money with nobody watching: tokens, paid services, images, video and, from now on,
  GPU pods billed by the hour.
- Stopping a long job when it reaches a number throws away paid work. In the owner's words, closing a
  pod after 3 hours when the task has 10 minutes left is a waste, and nobody can make that call except
  the owner. So the first limit asks, and only a second, higher limit stops on its own.
- Ticket #27 (filed by the Operator): a RunPod node can't be built safely today. If TeamAI kills the
  node, its cleanup never runs, and the pod keeps billing. Something outside the node must stop the
  pod and record what it really cost, exactly once, even after a crash.

## Goals

1. Each workflow can have a **budget** and a **ceiling**, both counted **per run**: every run starts
   at $0.
2. At the budget, TeamAI **asks the owner** on Telegram and keeps the run going. It asks again every
   hour until the owner answers.
3. At the ceiling, TeamAI **stops the run itself**, pods included, and tells the owner.
4. A RunPod pod used by a node is **started by TeamAI** on the node's behalf, **always stopped** by
   TeamAI, and **charged from RunPod's own billing record**, once.
5. A browsable **run history** per workflow: each run's cost, duration and result.
6. The Operator can **propose** a new budget and ceiling. Only the owner can set them.
7. A **banner** warns when a workflow has paid nodes and no limit.

## Non-goals

- **The Operator's own spending is not part of this.** The OpenCode per-Start cap stays exactly as
  it is: per Operator Start, counting only the Operator's own model calls, refusing further calls once
  reached, with no ping. (Earlier notes said piece 3 would replace it; the owner decided to keep it.)
- No limits across runs (per day, per month, per workflow lifetime).
- No GPU host other than RunPod. Another host is a TeamAI change, filed as a ticket, the same way a
  new charge type is.
- No RunPod serverless endpoints, clusters or network volumes. Pods only.

## Anti-goals (failure even if it "works")

- A pod that keeps billing after its run is over, failed, was killed, or TeamAI restarted.
- A pod's time counted twice, or not at all.
- A long job stopped at the budget without the owner being asked.
- A run that stops for a reason the owner can't see afterwards.
- The Operator raising its own limits, or answering a budget ping.

## The limits

- **Where they live:** two per-workflow settings, `budget_usd` and `ceiling_usd`, both optional,
  stored next to the existing workflow settings (`workflow_settings`). Either may be set alone. When
  both are set, the ceiling must be higher than the budget; a save that breaks this is refused with
  "the ceiling must be higher than the budget".
- **Who sets them:** the owner, in the dashboard. The Operator can read them (so it can plan) but has
  no tool that changes them.
- **Neither set:** no limits, as today.
- **What counts:** the run's cost, exactly the total piece 2 already keeps (`runs.cost`): model
  tokens, media, paid services, plus pod time (below). A running pod counts continuously by its
  estimate, so a run can reach a limit while nothing else is happening.
- **A limit changed mid-run** applies to the running run from that moment. My calls:
  - Any change to the budget clears an earlier Keep running and re-arms the 80% heads-up, both
    measured against the new budget. A budget now below the spend pings at once.
  - A budget raised above the current spend withdraws an unanswered ping: its hourly repeat stops, and
    its buttons (Telegram and dashboard) answer "this ping is no longer open".
  - A ceiling lowered below the current spend stops the run at once.

### Reaching the budget

- The owner gets a Telegram message from the harness bot, for example:

  > test-workflow run #a1b2 reached its budget of $20.00 (spent $20.14). Running: RunPod pod
  > runpod-gpu, 3h 02m, $0.69/h. Ceiling: $40.00.

  with two buttons, **Keep running** and **Stop run**.
- The same message and buttons appear in the dashboard, on the run, so the owner can answer there too.
  If Telegram isn't paired, the dashboard is the only place.
- **No answer:** the run keeps going, and the message is sent again every hour, with fresh numbers,
  until the owner answers or the run ends.
- **Keep running:** the run carries on to the ceiling. No more budget pings for this run.
- **Stop run:** the run is stopped now, the same way as at the ceiling, but with "stopped by you"
  shown as the reason.
- A run that has no pod gets the same ping; the message just has no "Running:" pod line.
- My call: once, at 80% of the budget, a heads-up message with no buttons ("test-workflow run #a1b2
  has spent $16.10 of its $20.00 budget"). It's sent only when the budget is set.

### Reaching the ceiling

- TeamAI stops the run: running nodes are cancelled, every pod the run started is stopped (below), and
  the run ends as `stopped` with the reason "ceiling of $40.00 reached".
- The owner is told on Telegram, with what was stopped and the final cost.
- This happens with no answer needed, and whatever the answer to the budget ping was.

### Other stops, and the open ping

- Runs can already be stopped by the Operator's `stop_run` tool, by a node calling `stop_run`, and by
  a rejected write, each with its own reason. My call: every stop stores its reason, and run history
  shows it as text ("stopped by you", "ceiling of $40.00 reached", "stopped by the Operator: <its
  reason>", and so on). No reason is folded into another.
- My call: the Operator may still stop a run while a budget ping is open. Stopping only spends less,
  so it isn't answering the ping on the owner's behalf. The ping is closed, and the reason is the
  Operator's. The Operator still can't press Keep running.

## RunPod pods (ticket #27)

### Service providers, and what a node may start

- **A GPU configuration is a service.** "1× RTX 4090" is one service and "8× H100" is another. Each
  has its own entry with its GPU type, GPU count and hourly price, e.g. `runpod-4090` and
  `runpod-8xh100`.
- **Services are grouped under a service provider**, which holds the one key. The services file gains
  a `providers` section (e.g. `runpod`, kind `runpod`, key `RUNPOD_API_KEY`), and each RunPod service
  names its provider. The owner pastes the key once, on the provider. The Services tab groups
  services by provider, as the Models tab does. A service with no provider keeps its own `key`, as in
  piece 2.
  - My call: a provider of kind `runpod` is the only kind that does anything beyond holding a key.
    Other providers just share their key among their services.
- **A node may start only the configurations it declared.** `start_pod` takes a service, and TeamAI
  creates exactly that service's GPU type and count. The node chooses the image or template, ports,
  disk and env, nothing about the GPU.
- My call: **the service's price is the most a pod may cost.** If RunPod's hourly rate for the pod is
  higher than the service's price, TeamAI refuses to start it ("runpod-4090: RunPod charges $0.79/h,
  above the $0.69/h set in Settings → Services"). A RunPod service with no price can't start pods.
- **One pod per service provider per run, at a time.** A service is one pod's configuration. While a
  run has a RunPod pod up, any further `start_pod` in that run, from the same node or another, is
  refused ("this run already has a RunPod pod running: <service>, started by <node>"). Once that pod
  is stopped, a new one may start.
- The approval pages show each RunPod service the node declares with its GPU and price, e.g. "RunPod
  1× RTX 4090, $0.69/h, started and stopped by TeamAI", and a new provider the proposal brings, as
  piece 2 shows new services.

### How a node gets a pod

- My call: **TeamAI holds the RunPod key, and the node never receives it.** That's the exception to
  piece 2's rule that a declaring node gets the service's key. Giving the node the key would let it
  start pods TeamAI doesn't know about, which breaks the whole guarantee.
- The node's code calls a function, e.g. `start_pod(service, spec)`, where `spec` covers the image or
  template, ports, disk and env. It **blocks until the pod is RUNNING** and returns its
  id and its addresses (ports, proxy URL). A second call, e.g. `stop_pod(pod_id)`, lets the node end
  it early.
  - Today the child gets its whole input on stdin at start and only writes lines back (`LOG`,
    `SPEND`). A call that waits for an answer needs a reply channel. Its shape is the builder's choice.
- Before asking RunPod to create the pod, TeamAI **records** that this run and node are starting a pod
  on that service. It also **tags** the pod with the run id and with this TeamAI install's own id (RunPod
  pods carry tags, and `GET /pods` filters on them). That way the pod can be found and tied to its run
  even if the record of its id was never written.
- My call: the install id is a random id TeamAI creates once and keeps in its data directory. One
  RunPod key may be shared by several TeamAI checkouts, cloud sessions, and the owner's own pods, so
  TeamAI only ever touches pods carrying **its own** install id.
- My call: **a node's time limit.** A library node runs for at most 5 minutes today, too short for a
  GPU job. A node gains `timeout_minutes` (default 5, at most 1440), shown on the approval pages as
  "Time limit: <n> min" when it isn't the default. The ceiling still bounds what that time can cost.
- A pod that fails to start (no stock, error) is stopped or terminated if RunPod created anything, and
  `start_pod` raises an error the node can handle.

### When TeamAI stops a pod

In every one of these cases:
- the node finishes, fails, or is cancelled or killed (a pod belongs to the node that started it);
- the run ends for any reason, including the ceiling and "Stop run";
- after a TeamAI restart: TeamAI lists the pods carrying its install id and stops every one whose run
  isn't live, including a pod whose run id this database doesn't know (its record was never
  written). Pods without its install id are never touched. It also finishes any stop that was in
  flight when it went down.

How the stop works:
- My call: "stop" means **terminate** the pod. A pod that is only stopped still bills for its disk,
  and a run's pod isn't reused. A node must copy what it needs off the pod before it finishes.
- A stop **counts only once RunPod confirms it** (the pod is gone, or its status says so). Until then,
  TeamAI keeps retrying. If it still can't confirm after a few minutes (no key, RunPod down, the key
  revoked), it pings the owner: "TeamAI could not stop RunPod pod <id> for test-workflow run #a1b2:
  stop it in the RunPod console." It keeps retrying while the pod exists.

### What a pod costs

- **While it runs:** an estimate. The pod's hourly rate (RunPod returns it with the pod) times the time
  since it started. This is what counts toward the budget and ceiling in real time, and it shows in
  the cost tab.
- **After it's stopped:** the real figure, from RunPod's billing record for that pod
  (`GET /v2/billing/pods?podId=…`, hourly buckets). That figure **replaces** the estimate in the run's
  cost and the node's usage, once. It is never added on top.
- RunPod's billing can lag. Until the real figure arrives, the pod shows as "estimate". TeamAI keeps
  checking for a while (my call: up to 24 hours). If no record ever arrives, the estimate stands, with
  a warning on the run.
- So a finished run's cost can still change slightly after it ends, from an estimate to the billed
  figure. Run history shows which runs are still on an estimate.
- Because each pod has one record, with a settled-or-not state and one amount, nothing (a crash, a
  restart, a retried stop) can count it twice. A tagged pod found after a restart with no record gets
  a record then.
- The node doesn't call `spend()` for pod time. If it does, the report is refused with a warning like
  any undeclared spend: "runpod-gpu: pod time is counted by TeamAI".

## Run history

- A new place in the run panel, next to the cost tab, listing the workflow's runs, newest first.
- Each row shows: when it started, its cost (marked "estimate" while a pod's bill is pending), how
  long it took, and its result: completed, failed, stopped by you, stopped at ceiling, interrupted, or
  still running.
- Clicking a row opens that run, as the top bar's runs list does today.
- It's built on what's already stored (`runs`), plus the stop reason and the pod records this piece
  adds. My call: the list pages through older runs rather than loading them all.

## The Operator's proposals

- A new Operator tool proposes new limits, e.g. `propose_limits(budget_usd, ceiling_usd, reason)`.
  It goes through the same approval path as node proposals: a card in the dashboard and a Telegram
  message with Approve and Reject, for example:

  > test-workflow: budget $100.00 → $2.00, ceiling $150.00 → $5.00. Reason: the last 5 runs cost
  > $0.30–$0.80.

- Nothing changes until the owner approves. The Operator can propose clearing a limit, too.
- The Operator can read the run history, so its reasons can cite real numbers.
- The Operator skill says when to propose: limits far above or far below what the runs actually cost,
  a workflow with paid nodes and no limits, and a ceiling hit by runs that were otherwise going fine.

## The banner

- When a workflow has no budget and no ceiling, and it contains a node that spends money (a priced
  model, a paid service, or a RunPod service), a banner at the top of the canvas says: "This workflow
  has paid nodes and no spending limit." It has a link to where the limits are set.
- It can't be dismissed. Setting either limit removes it.

## Fixing piece 2's gap

A node cancelled mid-run has its spending in `runs.cost`, but its per-node usage isn't saved
(`record_node_io` runs only on finish and failure). The ceiling and "Stop run" cancel nodes, so this
piece must save a cancelled node's usage too, so that node history and the run total agree.

## Constraints

- Tests: only through `scripts/test.sh` and `scripts/test-web.sh`. No real RunPod calls and no real
  Telegram calls in tests: RunPod is faked at the HTTP transport, as the other providers are.
- The RunPod key never appears in argv, logs, the repo, or anything a node can read.
- The repo is public: no hosts, IPs, pod ids or account details in commits.
- RunPod API: REST v2 at `https://api.runpod.io/v2` (create `POST /pods`, read `GET /pods/{id}`,
  terminate `DELETE /pods/{id}` or `POST /pods/{id}/action` with `terminate`, list `GET /pods`, billing
  `GET /billing/pods`). Rate limits come back in `RateLimit` headers and a 429 status.
- Telegram buttons go through the existing harness bot (`TelegramService.send(buttons=…)` and its
  callback handler).

## Left to the builder

- The reply channel between a library node and TeamAI for `start_pod`, and the exact `spec` fields
  (a small set that maps onto RunPod's create request).
- How often the running-pod estimate is refreshed for limit checks (my call: about once a minute).
- How the stop retries back off, and how long before the "could not stop" ping (a few minutes).
- Where in the dashboard the limits are edited (my call: the workflow's run panel, next to the run
  history).
- The table shapes for pod records and the run's stop reason.

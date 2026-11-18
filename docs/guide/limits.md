# Run limits

A workflow that calls paid nodes can be given two limits, a **budget** and a **ceiling**, in dollars. They are per workflow and apply to every run of it. Both are optional, and an empty field means no limit.

- **The budget** is where TeamAI asks you. The run is not stopped; you decide.
- **The ceiling** is where TeamAI stops the run, whatever you answer.

The ceiling must be higher than the budget. A pair where it is not is refused with "the ceiling must be higher than the budget".

## Setting them

Open the run panel's `History` tab. At the top are the `Budget $` and `Ceiling $` fields and a `Save` button. The Operator cannot set limits itself: it can propose them (with the run history as its reason), and nothing changes until you approve on the phone.

A workflow that has paid nodes and no limit at all shows a banner: "This workflow has paid nodes and no spending limit." with a `Set a limit` button that opens the `History` tab. The banner cannot be dismissed; it goes away when either limit is set. What counts as a paid node is explained on the [Paid services](services.md) page.

## What happens as a run spends

The run's cost is the one shown on the cost tab, including pod time (see [RunPod pods](runpod.md)).

1. **At 80% of the budget** you get one bot message: `run #<short id> has spent $X of its $Y budget`. It is a heads-up only, sent once.
2. **At the budget** you get a ping on the phone and on the run panel: "run #<short id> reached its budget of $X (spent $Y)." It carries two buttons, `Keep running` and `Stop run`. If a RunPod pod is running for the run, the ping also says so with its service, how long it has run and its rate, and it mentions the ceiling if there is one.
   - `Keep running` lets the run go on. The ping does not come back for this budget.
   - `Stop run` stops the run, with the reason "stopped by you". The bot answers the taps with "Keeping it running" and "Stopping the run".
   - A tap after the ping was already answered, on the phone or on the run panel, is told "Already decided".
   - **Unanswered, the ping repeats every hour**, at the same pace each time, with the numbers refreshed. It stays open until you answer, the run ends, or the limits change.
3. **At the ceiling** the run is stopped with the reason "ceiling of $X reached" (two decimals), and the bot tells you: `run #<short id> stopped: ceiling of $X reached. Final cost: $Z.` The ceiling does not wait for an answer to the budget ping. Pods the run started are terminated as it ends.

A run's cost is checked whenever it grows, so a limit is crossed by at most what one step costs. A node that was already working when the ceiling hit may add its cost on the way out, so the final cost can be above the ceiling.

## Changing limits during a run

A change applies at once to the runs that are live, not at their next start.

- **Raising the budget above what the run spent** withdraws an unanswered ping (it is closed with "limits changed"). Changing the budget in any way also re-arms the heads-up and forgets an earlier `Keep running`, so you are asked again at the new figure.
- **Removing the budget** withdraws the ping.
- **Lowering the ceiling to what the run has already spent** stops it on the spot.

## Why a run stopped

The `Result` column of the `History` tab shows the stop reason: "stopped by you" for `Stop run`, "ceiling of $X reached" for the ceiling, or whatever reason a person or the Operator gave when stopping it.

## The Operator's own cap is separate

The Operator node has its own **Cap per Start ($)**, which limits what the Operator's own model calls cost between Start and Stop (see [The Operator](operator.md)). It does not count toward a workflow's budget or ceiling, and they do not count toward it. Set both if you want both.

## Limits of the limits

- A budget or ceiling can only count what TeamAI knows about. A paid service with no price counts as $0 (see [Paid services](services.md)).
- Pod time is an estimate while the pod runs; RunPod's bill replaces it later. See [RunPod pods](runpod.md).
- Keep a spending limit at the provider too.

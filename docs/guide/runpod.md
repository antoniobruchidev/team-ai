# RunPod pods

A node can rent a GPU pod from RunPod, use it and give it back. TeamAI does the renting: the node asks, TeamAI creates the pod, watches its price, counts its cost toward the run and terminates it. The RunPod key stays in TeamAI. A node never receives it.

## Setting it up

Both steps are in `Settings → Services` (see [Paid services](services.md) for the rest of that tab).

1. **Add a provider.** Press `+ Provider`. Give it an id (for example `runpod`), choose the kind `RunPod`, and a key name (for example `RUNPOD_API_KEY`). Then paste your RunPod API key under `Key value` and press `Save key`. Like every key in TeamAI it is write-only.
   Create the key in RunPod as **Restricted** with: pods read/write, billing read-only, templates read-only and catalog read-only. Catalog is where RunPod's own templates live, ComfyUI among them. Billing is how TeamAI replaces a pod's estimate with RunPod's charge; without it runs stay an estimate. TeamAI uses nothing else, so volumes, secrets and the rest can stay at None.
2. **Add a GPU service.** Press `+ Service here` on the provider (or `+ Service`, then pick the provider). Give it the RunPod `GPU type` (for example `NVIDIA GeForce RTX 4090`), a GPU count, and a `Price`. A RunPod service is charged per hour and has no key of its own: it uses the provider's.

**The price is a ceiling on the rate.** It is the most per hour a pod of this service may cost. When RunPod creates the pod, TeamAI reads its real rate, and if that is above the price the pod is terminated and the node fails with `<service>: RunPod charges $X/h, above the $Y/h set in Settings → Services`. A service with no price cannot start pods.

## Using it in a node

A library node lists the RunPod services it may use in its spec `services`. Its code then has two functions:

- `start_pod(service, spec)` creates the pod, waits until it runs (up to 15 minutes) and returns `pod_id`, `ports` and `proxy_url`. `spec` can hold `image` (required), `ports` (a list such as `["8888/http"]`), `disk_gb` (1 to 2000) and `env` (names to strings). Anything about the GPU comes from the service, not from the node. `proxy_url` is RunPod's address for the first HTTP port. The proxy sits behind Cloudflare, which answers 403 to Python's default `urllib` user agent: send your own `User-Agent` header, and treat a 403 as an error, not as "still starting". Only 502, 503 and 504 mean the service is not up yet.
- `list_pod_templates(service)` returns the key's own RunPod templates plus RunPod's official catalog, which has ComfyUI (it needs the templates read-only and catalog read-only scopes; without them the call fails and says which). Each entry has `id`, `name`, `image`, `ports`, `disk_gb`, `category`, `serverless` and `env_names`. Env values and readmes are never passed on. Listing creates nothing and costs nothing.
- `start_pod(service, {"template_id": id})` launches a template instead of an image (give one or the other, not both). `ports`, `disk_gb` and `env` may still be given. TeamAI checks first that the template is visible to the key, is not a serverless template and names an image; a refused template makes no pod and no record. The GPU, the price ceiling, the one-pod-per-run rule, cleanup and billing are the same as for an image launch.
- `stop_pod(pod_id)` terminates a pod this node started and returns `True` once RunPod confirms it is gone.

```python
pod = start_pod("runpod-4090", {"image": "myorg/transcribe:1", "ports": ["8000/http"]})
try:
    # call pod["proxy_url"] with the node's own HTTP code, then copy the results off
    ...
finally:
    stop_pod(pod["pod_id"])
```

Calling `start_pod` for a service that is not a RunPod service the node declares is refused. A run can have **one** pod at a time per provider: a second `start_pod` fails with `this run already has a RunPod pod running: <service>, started by <node>`.

A node that calls `spend` for a RunPod service is not double counted: the log says `<service>: pod time is counted by TeamAI` and nothing is added.

### Pods are terminated, not stopped

`stop_pod` and every other stop **terminate** the pod: the disk goes with it. Copy anything you need off the pod, into the node's output or a Storage folder, before it ends. However a node ends (it finishes, fails, is stopped or times out), its pods are terminated, and so are the pods of a run that ends.

### How long a node may run

A pod lives at most as long as the node that started it. A node's `timeout_minutes` (default 5, at most 1440) is how long one run of the node may take, and a node that rents a pod for long work needs a bigger one. When it passes, the node fails with `timed out after <n> s` and its pods are terminated.

## What it costs

While a pod runs, TeamAI counts an **estimate**: the rate times the time, refreshed every minute, so the run's cost, the budget and the ceiling (see [Run limits](limits.md)) see pod time as it passes. The estimate is not the bill. RunPod writes a pod's bill over a while, so TeamAI first asks for it an hour after the pod is gone, then once an hour, and the bill replaces the estimate in the run's cost, once, only when two reads an hour apart give the same amount to the cent. Until then the run's cost shows as an estimate. TeamAI waits up to 24 hours after the stop: then the last bill it read stands, or, if it never read one (RunPod sent none, or the bill could not be fetched), the estimate stands and the node's log says `RunPod sent no bill for pod <id>; the estimate stands`.

## When TeamAI restarts

Each TeamAI install has its own id, and names its pods `teamai-<install id>-<run id>`. The name is written down before RunPod is asked to create the pod, so a pod whose id was never recorded can still be found. At startup TeamAI finishes any stop that was in flight and terminates every pod named for this install whose run is no longer live, giving a record to a pod that had none so it is billed too. Pods that are not named for this install are never touched. Don't copy the data folder between checkouts: it holds the install id, and two checkouts sharing it would stop each other's pods.

If a create fails in a way that does not say whether the pod exists (a timeout, say), the pod is treated as possibly alive. TeamAI looks again, and counts it as never made only after RunPod's list has lacked it twice, the second time at least three minutes after the failure.

## When a pod cannot be stopped

TeamAI retries a failed stop every minute. If it still fails after five minutes you get a page on the bot:

`TeamAI could not stop RunPod pod <id> for <workflow> run #<short id>: stop it in the RunPod console.`

Open the RunPod console and terminate the pod yourself. Until then the pod is still billing and still counts toward the run. Acknowledge the page when it is done.

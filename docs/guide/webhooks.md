# Webhooks

A webhook lets another program start a run of a workflow by sending a signed HTTP post. The post's JSON body becomes the workflow's input.

## Make one

1. Give the workflow a **Webhook input** node (see the [node library](node-library.md)). It must sit at the top level of the workflow, not inside a box or group, and a workflow may have only one.
2. Open `Settings → Webhooks`, type a name and pick the workflow. A name is a lowercase letter followed by up to 23 lowercase letters, digits or dashes. A workflow may have several webhooks, each with its own secret.
3. The secret is shown once, when the webhook is made. Copy it then; it cannot be shown again. If it is lost, rotate it.

Only you make, rotate or delete webhooks. The Operator can read its own workflow's webhooks with `list_webhooks` (name, on/off, recent posts), never a secret. Each webhook has an on/off switch; a post to a webhook that is off is refused. Switching a webhook off always works, even after its workflow lost its Webhook input.

## Sign and send a post

`POST /hooks/<name>` takes a JSON body of at most 256 KB, with two headers:

- `X-TeamAI-Timestamp`: the time as unix seconds.
- `X-TeamAI-Signature`: `sha256=<hex>`, where the hex is HMAC-SHA256 with the webhook's secret over the text `"<timestamp>."` followed by the raw body bytes. Upper- or lower-case hex is accepted.

The timestamp must be within 5 minutes of the server's clock, and each signed post is accepted once, also after a restart, so a captured request cannot be replayed. Sign the exact bytes you send:

```sh
SECRET='<the secret shown when the webhook was made>'
printf '%s' '{"hello": "world"}' > body.json
TS=$(date +%s)
SIG=$( { printf '%s.' "$TS"; cat body.json; } | openssl dgst -sha256 -hmac "$SECRET" -hex | sed 's/^.* //')
curl -X POST "https://<machine>.<tailnet>.ts.net/hooks/<name>" \
  -H "Content-Type: application/json" \
  -H "X-TeamAI-Timestamp: $TS" \
  -H "X-TeamAI-Signature: sha256=$SIG" \
  --data-binary @body.json
```

Use your own address and name for the placeholders, and keep the secret out of shell history and version control.

The signature covers only the timestamp and the body, not the address or port, so post to whatever address reaches TeamAI. TeamAI listens on port 7440 on `127.0.0.1` only, so another machine reaches it the way your phone does: through `tailscale serve` (see [Phone access](phone-access.md)). That gives `https://<machine>.<tailnet>.ts.net`, or `:7443` on the end if you serve it on another port. On the same machine, `http://127.0.0.1:7440/hooks/<name>` works too.

`/hooks/` is served on the same listener as the rest of TeamAI. Keep it on your tailnet, and never expose it with Tailscale Funnel or a public proxy.

## Responses

| Status | Meaning |
|---|---|
| 202 `{"run_id": ...}` | The run started. |
| 400 | The body is not JSON. |
| 401 | The signature or timestamp is missing or wrong, or the timestamp is more than 5 minutes off. |
| 403 | The webhook is off. |
| 404 | No webhook has that name (or its workflow is gone). |
| 409 | The workflow has no Webhook input, or has several; or this post was already taken; or a run is serving; or the workflow does not validate. |
| 413 | The body is over 256 KB. |

A run refused for being busy or invalid does not use up the post: the sender may retry it.

## The log

`Settings → Webhooks` shows each webhook's recent posts with time, status and outcome. Refused posts with the same status and outcome merge into one row with a count. The log keeps 20 rows per webhook. A good post shows its run's id: click it to open that run on the canvas.

## In the workflow

In a run started by a webhook, the Webhook input's `body` output is the posted body. In any other run (by hand, or a test) it outputs its `sample` setting, so put a realistic body there to test the flow.

## Rotate and delete

`Rotate secret` makes a new secret and shows it once; senders using the old secret stop working at once. `Delete webhook` removes the webhook and its secret.

# Phone access

TeamAI is a single-owner canvas for agentic workflows that runs on your own machine. This page explains how to reach its UI from a phone through Tailscale.

## How sign-in works on a phone

The phone signs in with a separate remote token (`~/.config/harness/remote_token`). It is the owner, but Operator tokens never work from it. (On the machine itself, the owner token at `~/.config/harness/owner_token` is used instead.)

## Serve the built UI through Tailscale

```bash
(cd frontend && npm run build)
tailscale serve --bg 7440
scripts/login.sh --remote --base https://<machine>.<tailnet>.ts.net
```

Open the printed URL on the phone.

## If port 443 is taken

If another server already holds port 443 on the machine, serve on a free port instead:

```bash
tailscale serve --bg --https=7443 7440
scripts/login.sh --remote --base https://<machine>.<tailnet>.ts.net:7443
```

Allow that port to the machine in the tailnet's access controls. A connection the policy does not allow shows only as "This site can't be reached", and as `Drop: ... no rules matched` in `journalctl -u tailscaled`.

## Lost phone

Run `python -m app.tokens rotate-remote` (from `backend/`, with the venv active) and sign in again.

## Phone-friendly features

- The Operator's terminal pane can be popped out to fill the phone screen.
- Display node windows fill the screen on a phone.
- A long-press on the canvas opens the menu that a right-click opens on a computer.
- Telegram pages for approvals and escalations reach the phone too.

# Phone access

TeamAI is a single-owner canvas for agentic workflows that runs on your own machine. This page explains how to reach its UI from a phone through Tailscale.

## How sign-in works on a phone

The phone signs in with a separate remote token (`~/.config/harness/remote_token`). It is the owner, but Operator tokens never work from it. (On the machine itself, the owner token at `~/.config/harness/owner_token` is used instead.)

Open the link in the browser you want to use: the sign-in stays in that browser, for that address. Clearing the site's data signs it out, and Safari may do the same after about a week without a visit. Then open a new link.

## The first sign-in waits for Allow

A good token is not enough from a new device. The first time the phone opens the link it shows "Waiting for the owner", and Settings → Devices on this machine or another allowed device lists it as pending. Name it and press `Allow`. The phone's page reloads by itself within a few seconds. `Deny` keeps it out.

The quickest way in is `Connect phone` in Settings → Devices: it shows a QR code and a link that pair the phone at once, with no Allow step. The code in it works once and expires after 10 minutes. `scripts/login.sh --remote` now prints a link like that too, and it pairs at once while the backend is running.

The link has to use the address the phone reaches TeamAI at. Behind `tailscale serve` the backend knows it from the proxy. On this machine's own browser (`localhost`) it does not, so set it once in `.env`:

```bash
HARNESS_PUBLIC_URL=https://<machine>.<tailnet>.ts.net:7443
```

Give the whole address, with `https://` and the port `tailscale serve` uses (an `https` address without a port means 443). Without it, `Connect phone` opened at `localhost` draws no QR code and asks for the address instead. `scripts/login.sh --remote` uses `HARNESS_PUBLIC_URL` too when you give no `--base`.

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

Press `Rotate phone token` in Settings → Devices (it asks first). The new token is shown once, and every remote device except the one you pressed it on is forgotten. The browsers of those devices are signed out at once. Or run `python -m app.tokens rotate-remote` (from `backend/`, with the venv active). Then sign in again. `Forget` on a single device cuts just that one off.

## The phone app

TeamAI also has a phone app for Android and iPhone, in `mobile/`. It signs in with the same `Connect phone` link and does more than the phone web page: see [The phone app](mobile-app.md). It has been used on one iPhone and one Android phone so far.

## Phone-friendly features

- The phone gets its own layout: the workflow picker, the Operator's terminal full screen, and a record button to talk to the Operator by voice. See the phone voice page.
- Display node windows open from the `Display` button in the top bar and fill the screen below the picker.
- Telegram pages for approvals and escalations reach the phone too.

## The super-operator from an allowed device

The super-operator runs as you, so starting it and typing to it used to be possible only from this machine. TeamAI now accepts these from an allowed device that has unlocked the shell with the shell password, whether it uses the phone app or a browser. In a browser, the Super window asks for the password when you press `Start`, let the dogs out or open a running super-operator's terminal, and asks again after the unlock ends (10 idle minutes, or 30 seconds with the page hidden). Such a device may:

- start the super-operator and let the dogs out;
- watch its terminal and, in a browser, type in it. The phone app only reads it: what the app sends to it is dropped;
- send it a line of text, which goes in as if you had typed it and pressed Enter.

Seeing whether it is running, stopping it, bringing the dogs in, and listing or reading the files it hands you need no unlock, as before. A command it hands you is listed, but its text stays hidden until the unlock, and attaching to its terminal needs the unlock too.

This works only when shell handoffs are on (`HARNESS_SHELL_HANDOFF=1`), a shell password is set and device approval is on. Otherwise starting it, the dogs and typing to it stay on this machine. See Security.

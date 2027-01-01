# Browser sign-in that other ports cannot use (design)

Built in 0.5.1. One thing was added while building: a browser has one cookie for all ports, so a second sign-in on
another port adds a page key to the same session instead of ending the first.

## Why

The `harness_owner` cookie is the owner token. A browser sends a cookie to every port of the same host, so any program
that the owner's browser visits at `127.0.0.1:<port>` receives a full, long-lived owner token. Reproduced in Chrome 159.

**Goal:** what another port can receive is not enough to act as the owner.
**Not goals:** changing the phone app, the command line, the Operator's or the TV's tokens.
**Failure even if it works:** signing in gets harder, or pictures and videos stop loading.

## How signing in works

A browser session has two random halves, and TeamAI needs both:

| Half | Kept in | Another port gets it? | A script in TeamAI's page gets it? |
|---|---|---|---|
| Session cookie `teamai_session` | HttpOnly cookie, `SameSite=Lax`, `Secure` over https | yes | no |
| Page key | `localStorage`, which belongs to one host **and port** | no | yes |

1. The owner opens the same `/login?token=…` link as today (`teamai open`, `scripts/login.sh`, Connect phone).
2. TeamAI makes a session and answers with a small page that stores the key and then opens the canvas with
   `location.replace`. That answer has `Cache-Control: no-store`, `Referrer-Policy: no-referrer` and a CSP with a nonce.
   The key is never in a URL.
3. Every request sends the key as the header `X-TeamAI-Key`. A WebSocket sends it as a subprotocol; the server answers
   with the plain subprotocol `teamai`, never with the key.
4. Neither half is accepted as Bearer or `?token=`. Real tokens still are: the phone app and the command line need them.

**Pictures, videos and downloads** cannot send a header. Each session has a third value, the media key, added to those
URLs as `media=`. It works only together with the cookie, only for GET, and only on a fixed list of file routes: storage
files and thumbnails, handed files and package downloads. It is hidden in the log like tokens.

**`sendBeacon`** cannot send a header either. Its two uses become `fetch` with `keepalive`.

## Sessions on the server

- `<tokens_dir>/browser-sign-ins.json`, 0600, written atomically: SHA-256 of each half, local or remote, the device, when it was made.
- A session lasts 30 days, as the cookie does now. At most 50 local and 50 remote ones are kept; the oldest goes first, and the phone token alone never signs out the computer.
- Forget or Deny of a device ends its sessions. `Rotate phone token` ends the remote ones except the caller's.
- A session made with the phone token stays "remote". Device approval, the shell lock and the Origin check stay as they are.

## Replacing the owner token

- New: `Sign out all browsers` in Settings → Devices, and `python -m app.tokens rotate-owner`. Both make a new owner
  token and end every browser session. From another device it needs the shell unlock, as Rotate does.
- **Once, at the first start of 0.5.1, TeamAI replaces the owner token by itself**, because old cookies may have given it away.
  The start does it, never a command or an import: 0.5.0 may still be running. That the file of sessions exists says it was done.
- The old `harness_owner` cookie is ignored, and TeamAI deletes it from every browser that still sends it.
- The phone token is not replaced by itself: that would sign out the phone app. The changelog tells anyone who used
  TeamAI in a phone's *browser* to press `Rotate phone token`.

## What the owner notices

- Every browser signs in again once after the update. The phone app does not.
- The dev page (7441) and the built page (7440) each need their own sign-in, and so do `localhost` and `127.0.0.1`.
- Clearing site data signs the browser out. Safari may also do so after about a week without a visit.

## What it does not stop

- A program that takes port 7440 itself while TeamAI is stopped is, to the browser, TeamAI, and gets both halves.
- A malicious browser extension, or a program already running as the owner's user.

## Tests

- The cookie alone, the key alone, and halves of two sessions: 401 on HTTP, 4401 on every WebSocket.
- Either half as Bearer or `?token=`: refused. The media key on any route outside the list, or without the cookie: refused.
- A route added later that serves the browser without the key fails a test that walks all routes.
- Real Chrome: sign in, visit another port, replay all it received: refused. Canvas, sockets, picture, video with seeking and download work.
- The first start replaces the owner token once, not again at the second. The phone app's requests work unchanged.
- The `test_h1_*` tests of the review pass.

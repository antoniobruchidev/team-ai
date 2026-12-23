# Talking to the Operator from the phone

TeamAI lets you talk to a workflow's Operator by voice from a phone. You record a message, it is transcribed on your own machine and typed into the Operator's session, and the reply comes back on screen and, on request, read aloud. This page covers the phone layout, recording, menus, replies and the transcription settings. To reach the UI from a phone first, see the phone access page. To control the desktop canvas with your hands, started and stopped by voice, see [Hand gestures on the canvas](gestures.md). The phone app, which can also transcribe on the phone itself, is described in [The phone app](mobile-app.md).

## The phone layout

At phone width (640px and below) TeamAI shows the phone view instead of the canvas. The phone always gets this layout; the canvas is for the desktop.

- The workflow picker is at the top.
- The Operator's terminal fills the screen. It is read-only and the keyboard stays off.
- A red record button sits in the footer.

If the Operator is stopped, a `Start operator` button takes the terminal's place.

## Recording and sending

Tap the button to record and tap again to stop. Recording stops by itself at 5:00. Then pick `Discard`, `Play` or `Send`. Nothing leaves the phone before `Send`.

The clip is transcribed on your own computer (the one that runs TeamAI, or the one that runs your transcribe service), never by a third-party service (this page is about the web page; the phone app can instead use the phone's own speech service, see [The phone app](mobile-app.md)), and typed into the Operator's session as one paste followed by Enter. The footer shows what was heard.

Speak Italian, English or a mix of the two. The Operator always answers in English: the rule is in its system prompt as well as in its skill.

## Menus

When the session shows a numbered menu, such as a permission prompt, the footer shows one button per choice, plus `Esc` and `Say it`. `Say it` records a spoken answer instead, and closes the menu with Esc before sending it.

## Replies

When a turn answered you, or when a wake needs you (a `guard`, a `waiting_input`, a ticket gone live), the page shows `New reply · ▶ Listen`. Listen reads the reply aloud with the phone's own English voice. It pauses at each code block or table until you tap `Continue`.

If Telegram is paired, the bot also sends the fixed line `Reply from <workflow>`, never the reply text, so the phone buzzes even when the page is closed.

Replies are kept in memory only, the last 20 per workflow, and are lost when the backend restarts.

## Display windows on the phone

The phone has no cards to click, so Display windows open in two other ways:

- The `Display` button next to the picker opens a Display node's window, or a list to pick from when the workflow has several. The button appears only when the workflow has a Display node.
- A Display node with `buttons` set opens its own window when a run reaches it and waits for a click.

The window opens over the Operator's terminal, below the picker. `Collapse` shrinks it to its title bar so the terminal and the record button are usable again, and a dot on the title marks a value that arrived while it was collapsed. The window shows the node's latest run value, so run the workflow first.

## Setup

- The microphone needs https, so reach TeamAI through the Tailscale address (see the phone access page).
- Rebuild the frontend after pulling: `cd frontend && npm run build`.
- Restart a running Operator once, so it picks up the Stop hook that reports its replies and the current system prompt.

## The transcribe service

The easiest way to set up voice is [transcribe](https://github.com/antoniobruchidev/transcribe), a small service that turns recordings into text, on this computer or another one of yours. It works without a graphics card, more slowly and with more mistakes.

[The one-command installer](install.md) finds it, or installs it, tests it and writes the settings for you. In a TeamAI installed that way, run `teamai setup` and choose: Voice commands.

To set it up by hand, follow its README (`transcribe setup`, then `transcribe token add teamai`) and set these in `.env`, then restart TeamAI:

| Setting | Meaning |
|---|---|
| `HARNESS_VOICE_SERVICE_URL` | The address of the service, for example `http://127.0.0.1:7390`. When it is set, clips are sent there, and TeamAI no longer loads its own copy of the model. |
| `HARNESS_VOICE_SERVICE_TOKEN` | The token the service asks for. |
| `HARNESS_VOICE_TIMEOUT_S` | How long TeamAI waits for the text, 60 seconds by default. Raise it for a service without a graphics card; the installer sets 250. |

The phone page itself is unchanged: it records and sends in the same way, whichever transcriber answers.

## Transcription without the service

Without `HARNESS_VOICE_SERVICE_URL`, transcription runs faster-whisper in a separate Python environment with a GPU. The defaults reuse an existing environment and a model already in the Hugging Face cache, which loads offline. Override any of these in `.env`:

| Setting | Default |
|---|---|
| `HARNESS_VOICE_PYTHON` | `~/.local/share/eyeball-voice/bin/python` |
| `HARNESS_VOICE_MODEL` | `Systran/faster-whisper-large-v3` |
| `HARNESS_VOICE_DEVICE` / `HARNESS_VOICE_COMPUTE_TYPE` | `cuda` / `float16` |
| `HARNESS_VOICE_EXPECT_LANGUAGE` / `HARNESS_VOICE_FALLBACK_LANGUAGE` | `it` / `en` |
| `HARNESS_VOICE_TIMEOUT_S` / `HARNESS_VOICE_LOAD_TIMEOUT_S` | `60` / `180` (extra time for the first clip, while the model loads) |

A clip that is detected as neither the expected nor the fallback language is transcribed again as the fallback language.

## Limits and privacy

- A clip may be at most 10 MB, and each workflow transcribes one clip at a time.
- The audio is written to a private temporary file for the length of the request only, then deleted.
- The voice routes accept only the owner (the phone's remote token counts as the owner). Operator tokens are refused.

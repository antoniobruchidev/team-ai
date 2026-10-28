# Harness canvas: talking to the operator from the phone

Status: design, 2026-10-28. Approved mockup: eyeball preview #76 (feature `phone-voice`).

## 1. Intent

The owner is away for a week and wants to reach a workflow's operator from the phone, by
voice, over Tailscale. Typing into a terminal on a phone is slow and error-prone.

The model is Eyeball's voice input and spoken replies:
- record a clip;
- review it;
- send it;
- the clip is transcribed on the owner's machine and typed into the session;
- the session's reply can be read on screen or heard.

The harness gets its own version of this, built into its web page. There is no mobile app.

The owner wants the work benchmarked: from 2026-10-28T15:44:42Z (the start of this design) to
the first spoken message that gets the operator's full reply on the phone.

## 2. Goals

1. **A phone layout** at phone width:
   - the workflow picker at the top;
   - the operator pane full screen, showing the live terminal;
   - typing switched off;
   - one red round record button centred in the footer.

   The desktop layout does not change.
2. **Recording.**
   - Tap to record. The button shows that it is recording, with a running timer.
   - Tap again to stop. The clip then waits for **Discard**, **Play** or **Send**.
   - Nothing is uploaded before Send.
   - A recording stops by itself at 5 minutes and waits for review.
   - If sending fails, the clip is kept so it can be sent again.
3. **Sending.**
   - The backend transcribes the clip on this machine.
   - It types the text into the selected workflow's operator session as a bracketed paste
     followed by Enter, so newlines in the text never act as keystrokes.
   - The footer shows what was heard (`sent: "…"`). An empty transcript sends nothing and
     says "nothing heard".
4. **Choices.**
   - When the session is showing a numbered menu (a permission prompt, a choice list), the
     footer shows one button per choice. The buttons are labelled from the menu on screen,
     and tapping one presses that choice's key.
   - The footer also shows **Esc** and **Say it**. Say it records an answer, for choices such
     as "No, and tell Claude what to do differently".
5. **Replies.**
   - When the operator finishes a turn, its final reply text is captured.
   - The page shows a "New reply · ▶ Listen" banner.
   - The harness's Telegram bot sends one line, `Reply from <workflow>`. It never sends the
     reply text.
6. **Listening.**
   - Tapping Listen reads the reply aloud with an English voice. The voice is the phone
     browser's own speech synthesis, so nothing is installed.
   - Code blocks and tables are not read out. The voice says "see code block N" (or "see
     table N") and pauses.
   - **Continue**, **Skip**, **Replay** and **Close** control playback.
   - Nothing plays until the owner taps.
7. **Languages.** The owner speaks Italian, English or a mix of the two. Replies always come
   back in English, both written and spoken.

## 3. Non-goals

- A mobile app, and native push notifications. The buzz goes through Telegram.
- Voice on the desktop layout. (My call: it can come later; this work is the phone.)
- Talking to anything except a workflow's operator: no runs, no nodes, and no other Claude
  sessions.
- Spoken replies through a server-side text-to-speech engine. The phone's voice is enough.
- Typing on the phone. The keyboard is off by design.
- Keeping audio or transcripts. Nothing is stored beyond the request; see §6.

## 4. Anti-goals (failures even if it works)

- **Anyone but the owner reaching the microphone route or typing into a session.** Voice
  uses the same owner check as the terminal pane's keyboard today. The operator token and
  any run or node never reach it.
- **Reply text leaving the machine.** The Telegram buzz is a fixed line, and the speech
  runs on the phone.
- **A clip uploaded or a key pressed without the owner's tap.** That includes playing
  speech by itself and pressing a choice automatically.
- **A transcript typed into the wrong workflow's session.** The send names the workflow
  shown in the picker, and the backend checks that a session is live for it.
- **Transcript text acting as keystrokes.** A transcript that contains newlines or escape
  sequences is a paste, never control input.

## 5. How it fits the harness

- **The phone layout** applies at the width the harness already treats as a phone (640px and
  below, as the floating windows do).
  - The top bar keeps the workflow picker.
  - The operator pane (`TerminalPane`) fills the rest of the screen, read-only: no
    keystrokes are sent from it.
  - The canvas is not shown.
  - (My call: a small control in the header switches back to the canvas view for this
    session, so the phone is never stuck.)
- **Sending text into the session.** This uses the same PTY the terminal websocket writes to
  (`/ws/operator/{slug}/terminal`, owner only), through a new owner-only HTTP route. The route
  takes the audio, transcribes it, and writes the paste to the PTY.
  - A choice tap is a separate owner-only route that sends one key: a digit or Esc. Neither
    route accepts arbitrary keystrokes.
- **The transcriber.**
  - A small worker that runs faster-whisper, in a Python named in the backend's settings.
  - Default: Eyeball's existing GPU environment, `~/.local/share/eyeball-voice/bin/python`,
    with model `Systran/faster-whisper-large-v3`, device `cuda`, compute `float16`,
    `expect_language` `it` and `fallback_language` `en`. This is already installed and cached
    on this machine and uses the RX 7800 XT through ROCm.
  - It loads the model from the local Hugging Face cache only.
  - It starts on the first clip and stays loaded.
  - All of this is overridable in `.env`. (My call: reuse it, so nothing new is installed;
    Eyeball's repo is read-only, so the harness has its own worker code.)
- **Language handling.** A clip detected as anything but Italian is transcribed again as
  English (Eyeball's expect/fallback rule). The operator's `SKILL.md` tells it that owner
  messages may be in Italian or English and that it always answers in English.
- **Capturing the reply.**
  - When the operator finishes a turn, the backend learns the final assistant message of
    that turn. Suggested route: a Stop hook in the operator's generated settings posts it
    to a new route.
  - The backend keeps the last 20 replies per workflow in memory.
  - It pushes a `reply` event to the phone page, and sends the Telegram line through the
    existing `TelegramService.send`.
  - Replies are lost on a backend restart. (My call, like Eyeball.)
- **Detecting a menu.** The page decides when the session shows a numbered choice menu and
  what the choices say, from the terminal's rendered screen. It needs no new backend data.
  - If no menu can be read, the footer shows the record button only.
  - (My call: also offer Esc whenever the session looks like it is waiting on a prompt.)
- **HTTPS.** Browsers only allow the microphone on https or localhost.
  - The phone already reaches the harness through `tailscale serve --https=7443`.
  - Over plain http the record button is disabled and says HTTPS is needed.

### 5.1 Decisions from the builder check (my calls)

- **Sending while a menu is on screen.** The record button is replaced by the choice buttons
  while a menu shows, so a plain paste and Enter can never confirm a highlighted choice.
  **Say it** first sends Esc, which declines the prompt and returns Claude Code to its input,
  then sends the paste. While the operator is mid-turn, a send is allowed: Claude Code queues
  typed input.
- **Which replies buzz (owner, 2026-10-28: option 3).** A reply gets the banner and the
  Telegram line when the turn answered either the owner or a wake that needs the owner.
  - **The owner:** a voice message, a choice tap, or a Telegram message relayed to the
    operator.
  - **Wakes that need the owner:** `guard`, `waiting_input` (a run waits on a human), and a
    `ticket` wake with event `live`.
  - **Silent:** `run_end`, `proposal`, and a ticket `returned` wake. These still show in the
    pane and in the reply list, but give no banner and no buzz.
  - (My call on which wake kinds count.) The backend knows what started each turn, so the
    reply-capture step tags each reply with its cause.
- **Replies after the page was closed.** A `GET` returns the workflow's kept replies, so the
  page shows the banner for replies that came in while it was closed. "Heard" is remembered
  per phone in browser storage.
- **Who may call what.** Voice, choice and the reply list are owner routes, the same check as
  the terminal pane: the owner cookie and the phone's remote sign-in. The operator token is
  refused. The reply-capture route takes the operator token of that workflow only, the same
  as `/notify`, and its text is kept only as a reply for the owner to read. The buzz line is
  fixed, so nothing the operator writes reaches Telegram.
- **"Live".** The record button is enabled when the operator status says the session is
  running, in either mode: monitor mode forbids graph changes, not conversation. When it is
  not running, the phone shows the pane's existing Start control.
- **The phone path.** `tailscale serve --https=7443 7440` already serves the backend, and the
  backend serves the built frontend, over https (README "phone" section). A frontend change
  reaches the phone after a build. The plan ends with a live check on the real phone.
- **The benchmark.** The finish line is the owner confirming, on the real phone, a spoken
  message answered in full by the operator. The elapsed time from 15:44:42Z is reported then.
  It is not a code feature.

## 6. Limits

- A clip is capped at 10 MB and 5 minutes. A transcription gets 60 seconds.
- Audio is written to a private temporary file (mode 0600) only for the length of the
  request, and deleted afterwards, success or failure. Transcripts are not stored; they go
  into the session's terminal, which already keeps its own scrollback.
- One clip at a time per workflow. A second send while one is transcribing is refused with a
  clear message.
- When no operator session is running for the selected workflow, the record button is
  disabled and says so.

## 7. Phones

Both an iPhone with Safari and Android with Chrome are supported:
- **Microphone:** `MediaRecorder` records whatever format each browser supports (mp4 or
  webm). The worker accepts both.
- **Speech:** `speechSynthesis` works on both, but only after a user tap. Listen is that
  tap.
- **Microphone permission:** browsers may ask again after a reload. That is expected.

## 8. Left to the builder

- How the Stop hook (or another mechanism) gets the final reply text to the backend, given
  that the operator may run as its own OS user.
- The worker's process model (subprocess with a JSON line protocol, as Eyeball does, or
  another shape) and its start, stop and restart.
- How the page reads the menu from the xterm buffer, and which phrasings it recognises.
- The exact phone breakpoint behaviour and how the canvas or phone switch is remembered.
- How replies reach the page (the workflow websocket or the channel), and how code blocks
  and tables are split out for speech.

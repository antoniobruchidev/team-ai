# Telegram

TeamAI is a ComfyUI-style canvas for agentic workflows run by one owner on their own machine. Its backend can talk to you through a Telegram bot of your own, so you can follow a workflow from the phone. Each workflow has an Operator, a resident Claude Code session that owns the graph.

## Setup

1. Create a bot with [@BotFather](https://t.me/BotFather) (`/newbot`) and copy its token.
2. Open `Settings` in the canvas top bar, choose the `Telegram` tab, paste the token and Save. The tab shows a six-digit code.
3. In a private chat with your bot, send `/pair <code>`. The tab shows `Paired with <you>.` Ten wrong codes close the pairing window; Forget and save the token again for a new one.

## What you can do once paired

The Operator can `notify` you and you can answer: reply to a bot message (or just write to the bot) and the message reaches that workflow's Operator, which can relay it into a waiting Human input. An answer counts only for a question that was already waiting when you wrote it, and only once.

Proposals and write approvals also arrive here, with `Approve` / `Reject` buttons (see the Approvals page).

## Escalation pages

A page (an escalation, opened by the Operator or by a Guard node) reads like:

```
[flow] Guard tripped: losses piling up
Run 3f2a1c9b0e7d.
I will keep messaging until you reply or tap Acknowledge.
```

It is re-sent with growing gaps (5 min, doubling, up to 30 min by default; the Operator node's `escalation_interval_s` and `escalation_cap_s` change that, up to an hour each) until you acknowledge it: tap `Acknowledge` under the message, reply to it, or press `Acknowledge` on the Operator node in the canvas. The run's timeline shows who acknowledged and how.

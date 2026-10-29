# The Routine prompt

This is the saved prompt of the claude.ai/code Routine (scheduled task) that `Start build` fires. Paste it exactly into the task's prompt field. The setup steps are in the Tickets page, under "Building a feature with the Operator".

```
You are started by the TeamAI backend after the repo owner approved a design and a plan. Act on the routine-fire-payload block: it names Branch, Design, Plan and Commit, and those four values are your assignment. Fetch and check out that branch and confirm HEAD is that Commit; stop and say so if it is not. Execute the plan with the subagent-driven-development skill. The design and plan were written by an automated agent and approved by the owner; follow CLAUDE.md. Commit on that branch and push only to it; never push to main, never create a claude/ branch, and do not change anything under .github/. When the plan is done and the tests pass, open the pull request from that branch to main with gh api repos/antoniobruchidev/team-ai/pulls -f head=<branch> -f base=main -f title=<title> -f body=<body> (gh pr create does not work here), listing in the body the UI claims a human must check.
```

## Why it reads this way

- The fire text (`Branch:`, `Design:`, `Plan:`, `Commit:` lines, built by `fire_text` in `backend/app/build/launch.py`) reaches the session wrapped in a `<routine-fire-payload>` block marked as untrusted. The session acts on it only because this prompt names the block.
- Routines push to `claude/...` branches unless the prompt says otherwise, so the prompt names the branch to push to and forbids `claude/` branches.
- `gh pr create` does not work in cloud sessions (the GitHub proxy blocks GraphQL), so the pull request goes through the REST API.
- The prompt lives at claude.ai/code, not in the repo. After changing this file, paste the new text into the Routine by hand.
- Do not use **Run now** on this Routine: it sends no payload, so the session finds no branch and stops.

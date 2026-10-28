# Example workflow: example-loop

TeamAI is a ComfyUI-style canvas for agentic workflows. It ships example workflows in `workflows/`. This page walks through `example-loop`, "Example: draft until approved" (`workflows/example-loop.json`). It uses the `fake` provider, which echoes the last user message, so it runs with no API keys. Open it with `http://localhost:7441/?workflow=example-loop` in development (see the setup page).

## Nodes

- **goal**: objective "Write a two-sentence product blurb", criteria "mentions the price" and "under 60 words". Receives the final result.
- **Brief** (text): a product description that does not mention a price.
- **Draft** (llm_call): prompt is the brief plus, when present, `Feedback: ...`. Echoes it back.
- **Score** (python_code): score 9 if the draft contains "price", else 6 with critique "mention the price"; also passes the draft through as `value`.
- **Until score >= 8** (loop, max 3): done when score >= 8, else retries by sending its critique back to Draft's `feedback` (a back-edge).
- **Approve?** (human_input): pauses the run; type any text (e.g. `ok`) in the run panel.
- **Save** (python_code): writes the draft to `$HARNESS_DATA_DIR/out/blurb.md` (fallback `data/out/blurb.md`).

## Expected run

Iteration 1 echoes the brief (no "price") and scores 6, so the loop retries with feedback. Iteration 2 echoes the feedback (contains "price"), scores 9, and the loop finishes. The run then waits for approval, saves the file and sets the goal result.

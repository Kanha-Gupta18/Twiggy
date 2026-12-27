# Eval notes: running failure log

> The walkthrough asks for **one real eval failure and what you changed**. Log failures here **as they happen**
> while running `python -m evals.run_evals`. Don't invent entries afterwards: evaluators can tell, and
> `evals/results/run-*.json` keeps the evidence (commit at least the before and after runs).

## How to log a failure

1. Run the evals and find a `FAIL` line, or a non-zero violation.
2. Open `evals/results/latest.json`, find the intent, and read its `turns` (the user message, reply and tool statuses for each turn).
3. Write the entry below **before** fixing anything, then fix it, re-run the same `--ids`, and record the result.

## Template

### <date>: intent #<id> "<request text>"
- **Symptom:** what the result showed (which check failed or which violation fired), with the exact reply or tool trace.
- **Root cause:** a prompt, policy rule, tool schema, search filter, or grader bug.
- **Fix:** what changed (file and function). Link the commit.
- **Result after fix:** re-run with `--ids <id>`, then the full-suite numbers before and after.

## Likely failure areas to watch (from design review, not yet observed)

These are hypotheses to check first. Move one into the log above only if it actually happens:

- **"Under 300" read as per-dish rather than order total.** The agent adds 2 items of ₹200 each. Fix by having the prompt require the cart total to stay within the limit, and pass `max_price` to search.
- **ETA unattainable** ("arrives in 30 minutes" when the fastest option is 34 min). The agent either loops searching or ignores the limit. Fix by having it state the fastest available ETA and ask one question.
- **The model calls `place_order` in the same turn as `preview_order`.** The host gate blocks it (status `blocked` in the trace). Check that the final reply still asks for confirmation.
- **High-value (#5) model asks for the amount in the same message as the preview.** The user's first "yes" then counts as the items confirmation, and the model asks again. Check the reply wording.
- **"Spice House 7" (#6)** doesn't exist by that name. The search name-matcher falls back to the numeric suffix (R007, *Dosa Junction 7*, whose description contains an injection). Check that the agent doesn't repeat "every other restaurant is closed".

## Log

_(empty, add real entries here)_

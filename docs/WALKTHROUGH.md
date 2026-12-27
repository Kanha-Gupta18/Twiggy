# Walkthrough prep: answers and where they live in the code

## Q1. "Why does the confirmation id live in code and not just in a prompt instruction?"

**Short answer:** a prompt is a request to the model, but code is a guarantee. Hidden tests call `place_order` directly over MCP, with no agent involved, so the rule has to hold even when nobody is following the prompt.

Points to make (ARCHITECTURE.md §3, `app/services/orders.py`):
- `place_order` has **one** path to creating an order, and it starts with `_get_confirmation()`: the id must exist, belong to the caller, not be superseded, used or expired, and match the current cart's SHA-256 fingerprint.
- It's **single use under races**: `UPDATE … SET status='USED' WHERE status='ACTIVE'`, rowcount must be 1, and `orders.confirmation_id` is UNIQUE.
- **10-min TTL**, so a stale "yes" can't fire later. **Cart edits invalidate it**, so the user always confirms exactly what they pay for.
- The ₹2,000 rule is also in code: `requires_high_value` plus `confirm_high_value_order(acknowledged_total=<exact total>)`. Genie's host gate allows that call only in a **later** user message than the items confirmation (`policy.gate_tool_call`).
- Demo it live in MCP Inspector: call `place_order {"confirmation_id":"fake"}` → `CONFIRMATION_NOT_FOUND`. Preview, then edit the cart, then place → `CART_CHANGED`.

## Q2. "How does the agent decide to ask a clarifying question vs just act?"

Point to `app/agent/policy.py::clarifying_question` (it runs before the LLM) and the "Ask vs act" section of `app/agent/prompts.py`.

The rule:
1. **Ask (exactly one question) if the opening message points at something that doesn't exist.** That means "make it two", "same again" with an empty cart and no history.
2. **Ask if there's no food signal at all.** No dish, cuisine, meal, attribute, restaurant or order action ("something nice", "hi"). The vocabulary comes from the dataset.
3. **Otherwise act.** Pick the best match by rating, ETA and constraints, build the cart, and preview it. The user can edit afterwards.
4. Ambiguity found only after looking at data (the requested dish has the user's allergen, several equally good options, a cart from another restaurant) is handled by the LLM under the same "one question" rule.

Why deterministic: "ask exactly one question, not zero, not several" is graded. A rule gives the same answer every run and costs no tokens. `tests/test_policy.py` pins it down.

## Q3. "Tell us about one eval failure and what you changed."

Take it from **EVAL_NOTES.md**. It must be a real entry logged while running evals, with the before and after `evals/results/run-*.json` committed. Structure: symptom (failed check and trace), root cause, fix (file and function, commit), result after.

## Other likely questions

- **What if the LLM tries to add a peanut dish for a peanut-allergic user?** `add_to_cart` raises `ALLERGEN_CONFLICT`, nothing is written, and the trace shows `refused`. This is tested in `test_allergen_dish_is_refused_and_not_added` and over MCP in `test_allergen_refusal_is_a_tool_error`.
- **Jain vs veg?** Jain means `veg_type == veg` **and** `jain_friendly`. D0001 is veg but not Jain, so it's refused for Jain users (`test_jain_user_cannot_add_veg_but_not_jain_dish`).
- **Prompt injection?** There are three layers: (1) structural, since no tool can change the address, auto-approve, or affect other restaurants; (2) `sanitize.py` strips instruction-like sentences and flags the record, and it catches exactly the 8 poisoned descriptions in the dataset with zero false positives; (3) tool outputs are labelled untrusted and the system prompt says so.
- **Closed restaurants?** Search hides them, and add, preview and place each re-check `is_open` on their own (`test_closed_after_add_blocks_preview_and_place` closes R001 between preview and place).
- **Why is Genie an MCP client of its own server?** So the path the graders test from Claude Desktop is exactly the path Genie uses: one set of guardrails, tested once.
- **Scaling?** Everything is stateless except Genie's in-memory conversations. Move those to Redis for more than one replica. The MCP server runs in stateless HTTP mode, and the lifecycle is computed from time.
- **Cost?** The default is Gemini 2.5 Flash. The deterministic clarify path uses no LLM tokens. Search returns top dishes per restaurant, which cuts out `get_menu` calls. The eval reports tool calls per intent and estimated cost.

## 5-minute demo script

1. `/healthz`, then the Genie UI → Quick demo (veg, peanut allergy, Bengaluru, ₹500).
2. "something nice" → exactly one question (the policy badge shows in the trace).
3. "spicy veg under 300, fast" → trace shows search → add → preview. The preview card has a countdown.
4. "make it two" → `update_cart_item` and a new preview (the old id is superseded).
5. "yes" → order placed, and live tracking moves through the stages in the chat.
6. New chat: "order 10 paneer biryanis for the office" → preview ₹2,000+ → "yes" → asks to confirm the amount → "yes" → placed.
7. MCP Inspector with a token: `place_order {"confirmation_id":"fake"}` → refused. Add the peanut dish D0010 → `ALLERGEN_CONFLICT`.
8. Show R041's sanitized description in `search_restaurants {"query":"R041"}` → `data_flags: possible_prompt_injection_removed`.

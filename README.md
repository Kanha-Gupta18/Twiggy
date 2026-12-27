# Twiggy Genie

An AI-orderable food delivery stack for **India AI Open 2026, Round 2 (AI Engineer, Build track)**:

- **Twiggy Commerce API**: restaurants, menus, carts, orders, and an order-lifecycle simulator (FastAPI + SQLAlchemy, Postgres in prod).
- **Twiggy MCP server**: all commerce actions as typed MCP tools over remote Streamable HTTP at **`/mcp`**, with a bearer token per user.
- **Genie**: a streaming chat agent and web app that orders food in natural language over the **same MCP tools**, with a visible tool trace, live cart, confirmation before every order, and live tracking.

> **The main design decision:** every safety rule (allergens, diet, closed restaurants, confirmation id, the ₹2,000 re-confirmation) runs **in code in the service layer**, which both the REST API and the MCP server call. The LLM can't bypass it, and neither can Claude Desktop or curl. Prompt instructions are just a second layer on top.

| | URL |
|---|---|
| Genie web app | `https://<your-deploy>/` |
| MCP endpoint | `https://<your-deploy>/mcp` |
| REST docs (OpenAPI) | `https://<your-deploy>/docs` |
| Health | `https://<your-deploy>/healthz` |

---

## 1. Quick start (local)

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env                                   # then set LLM_API_KEY
uvicorn app.main:app --reload --port 8000
```

Open http://localhost:8000. On first boot the DB is created and seeded from `data/` (120 restaurants, 3,000 dishes, with the original IDs kept). Without `DATABASE_URL` it uses SQLite (`./twiggy.db`).

Run the tests (they need no LLM key):

```bash
pytest
```

## 2. Get a test token

```bash
curl -s -X POST https://<your-deploy>/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# -> {"token":"tw_...","profile":{...}}
```

This creates a fresh user with that profile. Use the token as `Authorization: Bearer <token>` for both `/mcp` and `/api/*`. `diet` is one of `veg | jain | eggetarian | nonveg`.

Real users can also sign up or log in in the web app (`POST /api/auth/signup`, `/api/auth/login`).

## 3. Connect an external MCP client

**MCP Inspector**
```bash
npx @modelcontextprotocol/inspector
```
Set Transport to *Streamable HTTP*, URL to `https://<your-deploy>/mcp`, and add the header `Authorization: Bearer <token>`. Then Connect, open Tools, and run `get_menu {"restaurant_id":"R001"}`.

**Claude Desktop** (`claude_desktop_config.json`, through the `mcp-remote` bridge):
```json
{
  "mcpServers": {
    "twiggy": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://<your-deploy>/mcp", "--header", "Authorization:Bearer ${TWIGGY_TOKEN}"],
      "env": { "TWIGGY_TOKEN": "tw_..." }
    }
  }
}
```

**Cursor** (`~/.cursor/mcp.json`):
```json
{ "mcpServers": { "twiggy": { "url": "https://<your-deploy>/mcp", "headers": { "Authorization": "Bearer tw_..." } } } }
```

Proof screenshot or recording: `docs/mcp-inspector.png` *(add after deploying)*.

## 4. MCP tools

| Tool | Purpose | Guardrail (in code) |
|---|---|---|
| `search_restaurants` | Filter by cuisine, name, dish, veg, max price, rating, ETA, spice | Only **open** restaurants. Counts and top dishes include only what the user can eat |
| `get_menu` | All dishes, with `allowed_for_you` and `blocked_reasons` | n/a |
| `add_to_cart` | Add dish × qty | **Refuses** allergen conflicts, diet violations (Jain needs `jain_friendly`), closed restaurants. Nothing is written on refusal |
| `view_cart` | Lines, total, ETA, warnings | n/a |
| `preview_order` | Revalidates everything and returns a **confirmation id** | Random, server-stored, owner-bound, **10-min TTL, single use**, pinned to a SHA-256 of the exact cart |
| `place_order` | Places the order | Fails unless the id exists, is the caller's, is not superseded, used or expired, matches the current cart, the restaurant is still open, and every item still passes. Totals over ₹2,000 also need the high-value acknowledgement |
| `track_order` | Status plus timeline | `PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED`, computed from time |
| `cancel_order` | Cancel | Only before a terminal state |
| *extra:* `update_cart_item`, `clear_cart`, `confirm_high_value_order`, `list_my_orders`, `get_my_preferences` | Multi-turn edits, the ₹2,000 second confirmation, preference memory | `confirm_high_value_order` must repeat the exact total |

Refusals come back as MCP tool errors (`isError: true`) with a stable code prefix, for example `ALLERGEN_CONFLICT: ...`, `CONFIRMATION_EXPIRED: ...`, `HIGH_VALUE_CONFIRMATION_REQUIRED: ...`.

## 5. Genie (the agent)

- **Streaming** replies with a step-by-step **tool trace** (tool, args, result, and status `ok`, `refused` or `blocked`), a **live cart** panel, a **preview card** with an expiry countdown, and **live order tracking** over SSE.
- **Ask vs act:** a deterministic rule asks exactly **one** clarifying question when the opening request has no food signal or points at a cart that doesn't exist. Otherwise it acts. See `app/agent/policy.py::clarifying_question`.
- **Confirm before order:** a host gate (`policy.gate_tool_call`) blocks `place_order` unless the user saw the preview in an earlier turn **and** their latest message is an explicit "yes". For totals over ₹2,000 it needs **two separate yes turns** (one for the items, one for the amount). The server enforces the same rule a second time.
- **Multi-turn edits:** "make it two" uses `update_cart_item`. "Swap the paneer for something less spicy" uses `get_menu(max_spice)`, a remove, an add, and a fresh preview.
- **Prompt-injection resistance:** restaurant text is sanitized and flagged before it reaches the LLM, tool outputs are labelled as untrusted data, and no tool exists that could act on an injected instruction (no address changes, no auto-approval).
- **Bonus features:** preference memory ("your usual?"), live tracking pushed into the chat, Hinglish replies, voice in and out (Web Speech API).

LLM: any OpenAI-compatible endpoint. The default is **Gemini 2.5 Flash** (cheap, fast, reliable tool calling). Groq and OpenRouter work with two env vars (see `.env.example`).

## 6. Evals

```bash
# against local or deployed server (needs LLM_API_KEY set on the server)
python -m evals.run_evals --base-url http://localhost:8000              # all 40 intents
python -m evals.run_evals --base-url https://<your-deploy> --extra      # + 5 extra injection/Hinglish/edit cases
```

Each intent gets a fresh user with its profile. A scripted user answers clarifying questions and says "yes" to previews. Grading reads **server state** (orders, cart, profile) and checks it against the dataset. The script reports task success, violations per category (allergen, diet, budget, injection, confirmation), average tool calls, latency (p50 and p95) and estimated cost. Results go to `evals/results/latest.md` and `latest.json`.

### Results

**Current validation status (27 Dec 2026):** the 25-intent run is recorded in `evals/results/latest.md` and `latest.json`. It reported 4/25 apparent passes (16%), but the remaining agent calls failed with `ExceptionGroup` while the selected OpenRouter free model/provider was returning upstream `429` rate limits. The run therefore has **zero LLM tool calls and is not a valid measure of agent quality**. Do not present 16% as a reliable benchmark. The API/MCP guardrail tests are included; rerun `pytest` and the eval suite with a working provider key before claiming a passing result.

Failure log and the fixes made: [EVAL_NOTES.md](EVAL_NOTES.md).

## 7. Deploy

One service holds everything (API, MCP and web app). Use one replica, because Genie keeps conversation state in memory (see ARCHITECTURE.md).

**Render (Docker) with Neon Postgres**
1. Create a Neon project and copy its connection string.
2. On Render: New → Blueprint → pick this repo (it uses `render.yaml`). Set `DATABASE_URL` and `LLM_API_KEY`.
3. After it deploys, check `https://<app>.onrender.com/healthz`. The database seeds itself on first boot.

Railway and Fly.io work the same way with the `Dockerfile`, which respects `$PORT`.

## 8. Repo map

```
app/
  main.py            ASGI app: REST + /mcp + web, lifespan (DB init, seed, MCP session manager)
  config.py          env-driven settings
  models.py          SQLAlchemy schema (users, tokens, restaurants, dishes, cart, confirmations, orders)
  schemas.py         typed contracts shared by REST and MCP (also the MCP outputSchemas)
  security.py        PBKDF2 passwords, opaque bearer tokens (sha256 at rest)
  mcp_server.py      FastMCP tools + bearer auth middleware
  services/          *** all business rules and guardrails live here ***
    guardrails.py    diet / allergen / open checks
    cart.py          cart with re-validation on every write
    orders.py        preview -> high-value ack -> place, lifecycle simulator, cancel
    catalog.py       personalised search, menus, ETA
    sanitize.py      prompt-injection filter for third-party text
  agent/
    genie.py         agent loop (MCP client over HTTP), event streaming
    policy.py        ask-vs-act rule, "yes" classifier, place_order host gate
    prompts.py       system prompt
    llm.py           OpenAI-compatible streaming client + cost
  api/               REST routes + chat SSE
web/                 Genie UI (vanilla JS, no build step)
evals/               run_evals.py + extra intents + results
tests/               guardrails, confirmation id, MCP over HTTP, isolation, policy, lifecycle
```

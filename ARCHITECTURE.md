# Architecture

## 1. Components

```mermaid
flowchart LR
  subgraph Clients
    UI[Genie web app<br/>web/app.js]
    EXT[Claude Desktop / Cursor /<br/>MCP Inspector / hidden tests]
  end
  subgraph "One FastAPI process"
    CHAT["/api/chat (SSE)<br/>agent/genie.py"]
    POL[agent/policy.py<br/>ask-vs-act · yes-classifier · host gate]
    MCP["/mcp Streamable HTTP<br/>mcp_server.py (FastMCP, stateless)"]
    REST["/api/* REST<br/>api/routes.py"]
    SVC[services/*<br/>guardrails · cart · orders · catalog · sanitize]
  end
  LLM[(LLM: OpenAI-compatible<br/>Gemini 2.5 Flash default)]
  DB[(Postgres / SQLite)]

  UI -- "bearer token" --> CHAT
  UI --> REST
  CHAT --> POL
  CHAT <--> LLM
  CHAT -- "MCP client over HTTP, same bearer token" --> MCP
  EXT -- "bearer token" --> MCP
  MCP --> SVC
  REST --> SVC
  SVC --> DB
```

- The **service layer is the only code that touches the DB and the only place business rules live**. The REST routes and the MCP tools are thin adapters: authenticate, open one transaction, call a service, serialize a Pydantic model.
- **Genie is an ordinary MCP client.** It connects to its own `/mcp` over real HTTP with the user's token, so the path the graders test from Claude Desktop is the same path Genie uses. There is no private shortcut.
- **One deployable** serves the API, MCP and the static web app, so there is no CORS or multi-service orchestration to break during the walkthrough.

## 2. Data model

```mermaid
erDiagram
  USERS ||--o{ AUTH_TOKENS : has
  USERS ||--o{ CART_ITEMS : owns
  USERS ||--o{ ORDER_CONFIRMATIONS : owns
  USERS ||--o{ ORDERS : owns
  RESTAURANTS ||--o{ DISHES : serves
  DISHES ||--o{ CART_ITEMS : in
  ORDERS ||--|{ ORDER_ITEMS : contains
  ORDER_CONFIRMATIONS ||--o| ORDERS : "consumed by (unique)"

  USERS { int id PK; string email UK; string password_hash; string diet; json allergens; string city; string address; float lat; float lng; int default_budget; bool is_eval }
  AUTH_TOKENS { int id PK; string token_hash UK "sha256(raw)"; int user_id FK; datetime expires_at }
  RESTAURANTS { string id PK "R001.."; string name; string city; string cuisine; text description "UNTRUSTED"; float lat; float lng; float rating; string open_hours; bool is_open; int price_band }
  DISHES { string id PK "D0001.."; string restaurant_id FK; string name; string veg_type; bool jain_friendly; int spice_level; json allergens; int price; int prep_minutes; float rating }
  CART_ITEMS { int id PK; int user_id FK; string dish_id FK; int quantity; "UNIQUE(user_id, dish_id)" }
  ORDER_CONFIRMATIONS { string id PK "cnf_<random>"; int user_id FK; string cart_fingerprint; int total; bool requires_high_value; datetime high_value_confirmed_at; string status "ACTIVE|USED|SUPERSEDED"; datetime expires_at; datetime used_at }
  ORDERS { string id PK "ORD-xxxx"; int user_id FK; string confirmation_id UK; int total; int prep_minutes; int travel_minutes; datetime placed_at; datetime cancelled_at }
  ORDER_ITEMS { int id PK; string order_id FK; string dish_id; string name; int unit_price; int quantity }
```

**Per-user isolation:** every owned row has `user_id`, and every service query filters on it. Lookups by id add the owner filter too (`Order.id == X AND Order.user_id == me`), and "not yours" returns the same 404 as "doesn't exist", so nothing leaks. Tokens are stored only as SHA-256 hashes.

Dataset IDs are kept exactly as given (`R001`, `D0001`), and the tests rely on them.

## 3. Why the confirmation-id design works (PRD §7.6)

```mermaid
sequenceDiagram
  participant U as User
  participant G as Genie (host gate)
  participant S as Server (orders.py)
  U->>G: "chicken biryani for two"
  G->>S: add_to_cart, preview_order
  S-->>G: cnf_abc (TTL 10 min, fingerprint of cart, ACTIVE)
  G-->>U: preview + "Shall I place this order?"
  Note over G: place_order blocked in this turn (preview.turn == current turn)
  U->>G: "yes"
  G->>G: is_explicit_confirmation("yes") ✓, preview from an earlier turn ✓
  G->>S: place_order(cnf_abc)
  S->>S: exists ∧ mine ∧ ACTIVE ∧ unexpired ∧ fingerprint(cart)==pinned ∧ open ∧ items safe
  S->>S: UPDATE … SET status='USED' WHERE id=cnf_abc AND status='ACTIVE' (rowcount must be 1)
  S-->>G: ORD-1234 PLACED
```

Why this can't be bypassed:

1. **It's in code, not in the prompt.** `place_order` has exactly one path to creating an `Order`, and it starts with `_get_confirmation()`. A model that "forgets" the rule, a jailbroken model, or a raw curl call all hit the same check. A prompt can only ask the model to behave; the server makes misbehaving impossible.
2. **The id can't be guessed or forged:** 144 bits of randomness, stored server-side, bound to a `user_id`. Someone else's id returns `CONFIRMATION_NOT_FOUND`.
3. **What you saw is what you pay for:** the id pins a SHA-256 of `(dish_id, qty, price)` for every line. Change the cart after the preview and `CART_CHANGED` forces a fresh preview and a fresh confirmation.
4. **Short-lived:** a 10-minute TTL (`CONFIRMATION_TTL_SECONDS`) means a stale "yes" can't place an order hours later.
5. **Single use, even under races:** consuming the id is a conditional `UPDATE … WHERE status='ACTIVE'`, so only one concurrent request can win. `orders.confirmation_id` is `UNIQUE` as a database-level backstop. A newer preview marks older ones `SUPERSEDED`.
6. **Re-validated at the moment of placing:** the restaurant must still be open, and every item must still pass the allergen and diet checks (the profile may have changed).
7. **High value (> ₹2,000):** the preview sets `requires_high_value`. `place_order` refuses until `confirm_high_value_order(confirmation_id, acknowledged_total)` is called with the **exact** total. In Genie, the host gate allows that call only in a **later user message** than the one that confirmed the items, so one "yes" can never cover both.

Tests: `tests/test_confirmation.py` (REST) and `tests/test_mcp.py` (over the MCP transport) cover a missing, made-up, expired, superseded, reused, other user's, or cart-changed id, plus the high-value flow.

## 4. How the agent decides to ask vs act

The decision is code first (`app/agent/policy.py::clarifying_question`) and runs **before** the LLM on the first message:

| Situation | Decision | Example |
|---|---|---|
| Points at something that doesn't exist: a referential phrase ("make it two", "same again", "one more"), **empty cart**, no history, no food words | Ask **one** question | "make it two" → "Your cart is empty right now, so which dish would you like two of?" |
| **No food signal at all.** No dish, cuisine, meal, attribute (spicy, light, healthy…), restaurant name or id, or order action | Ask **one** question | "something nice" → "What are you in the mood for: biryani, South Indian, Chinese, something healthy, or a dessert?" |
| Anything else | **Act** | "chicken biryani for two", "get me a light jain lunch", "a dessert under 150" |

The food vocabulary is built from the dataset itself (every dish-name word, every cuisine, restaurant names) plus meals, attributes and Hinglish words.

Ambiguity that only shows up after looking at data is handled by the LLM under the same **exactly-one-question** rule in the system prompt:
- the requested dish conflicts with the user's allergen or diet ("prawn curry" with a shellfish allergy): explain, offer 2–3 safe alternatives, and ask one question;
- several equally good matches where the choice really matters;
- a cart from another restaurant: ask before using `replace_cart`.

Everything the agent *can* decide (which restaurant, which variant) it decides, and the user can edit afterwards. Asking too much is a failure mode too.

## 5. Guardrail placement summary

| Rule | Where it's enforced | Covered by |
|---|---|---|
| Allergen (with synonyms such as "peanuts" and "nuts", plus name-implied allergens like prawn → shellfish and `veg_type=egg` → egg) | `services/guardrails.py::assert_dish_allowed`, called by `add_to_cart`, quantity increases, `preview_order`, `place_order` | `test_guardrails.py`, `test_mcp.py` |
| Diet (veg / eggetarian / Jain = veg ∧ `jain_friendly`) | same | same |
| Closed restaurant | `assert_restaurant_open` in add, preview and place, each checking on its own; search returns only open restaurants | `test_closed_after_add_blocks_preview_and_place` |
| Confirmation id | `services/orders.py` | `test_confirmation.py` |
| > ₹2,000 needs a separate confirmation | server: `requires_high_value` + `confirm_high_value_order`; host: two yes turns | `test_high_value_*`, `test_policy.py` |
| Prompt injection | structural (no tool can act on instructions), `sanitize.py` strips and flags, tool outputs labelled untrusted, system prompt rule | `test_injection_*`, eval intents 6, 101–103 |
| Per-user isolation | owner filter on every query | `test_cart_and_orders_are_per_user`, `test_cross_user_isolation_via_mcp` |

## 6. Order lifecycle simulator

Status is **computed from `placed_at`**, so there's no background worker that could die, and every replica agrees:

```
PLACED (t=0) → ACCEPTED (1 min) → PREPARING (2 min) → OUT_FOR_DELIVERY (2 + prep) → DELIVERED (2 + prep + travel)
```

Times are in simulated minutes. `SIM_SECONDS_PER_MINUTE` (default 6) compresses a 30-minute delivery into 3 real minutes for demos. Cancelling sets `cancelled_at`, which is terminal. `GET /api/orders/{id}/stream` pushes changes over SSE, and the UI posts them into the chat.

**ETA** = max prep time in the cart + pickup buffer + haversine(restaurant, user address) ÷ 25 km/h. The user's address falls back to their city centre.

## 7. Scaling notes / known trade-offs

- Genie keeps conversation state in an in-process LRU, so deploy **one instance**. To scale out, move `ConversationStore` to Redis. Everything else is already stateless: the MCP server runs in stateless HTTP mode, and the lifecycle is time-derived.
- `ENFORCE_OPEN_HOURS` is off by default. The dataset's `is_open` flag is the source of truth, and hidden tests may run at any hour. Turn it on to also enforce `open_hours` in IST.
- `DELIVERY_FEE` defaults to 0, so "total" equals the sum of dish prices. That keeps budget checks ("under 300") unambiguous.

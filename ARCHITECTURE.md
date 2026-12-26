# Architecture

```
 Genie web app (React + Astryx)        Any MCP client (Claude Desktop, Inspector…)
        │  SSE /api/chat                          │  Streamable HTTP /mcp  (Bearer token)
        ▼                                         ▼
 ┌──────────────── FastAPI process ─────────────────────────────────────┐
 │  Genie agent ──(MCP client, loopback)──► Twiggy MCP server (8 tools) │
 │   guard.py state machine                        │                    │
 │   llm.py provider fallback                      ▼                    │
 │                                       service.py  ◄── Safety Kernel  │
 │                                       Commerce REST API (/api/…)     │
 └──────────────────────────────┬───────────────────────────────────────┘
                                ▼
                  SQLite (local) / Postgres (Neon) via SQLAlchemy
```

## Pieces

- **Commerce API** (`app/api.py`, `app/service.py`): users, restaurants, menus, carts, orders, status simulator
  (PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED). ETA = prep minutes + travel time from lat/lng.
  Seeded from `data/*.json`. `POST /api/eval/token` creates a user with a given profile and returns a bearer token.
- **MCP server** (`app/mcp_server.py`): exactly 8 tools, thin wrappers over `service.py`, so MCP clients and the web app
  hit the same rules. Stateless Streamable HTTP at `/mcp`; the bearer token picks the user.
- **Safety Kernel** (`app/kernel/`, pure functions): diet, allergens, closed restaurant, one restaurant per cart,
  quantity cap, budget acknowledgement, a second acknowledgement above ₹2,000, and the confirmation id.
- **Genie agent** (`app/genie/`): an LLM that can only act through the MCP tools. `guard.py` tracks the phase
  (BROWSING → CART_BUILDING → PREVIEWED → CONFIRMED → ORDERED) and gates every tool call.
- **Web app** (`frontend/`, built into `server/web/`): streaming chat, visible tool calls, live cart, order preview with
  Confirm, live order tracking, voice input. Astryx design system, Hairline illustration.

## Decisions worth defending

1. **The model proposes, the kernel disposes.** Safety rules are code, not prompt text. A jailbroken or confused model
   still cannot add a peanut dish for a peanut-allergic user, order from a closed restaurant, or skip the budget check;
   the tool returns a refusal instead. `DISABLE_KERNEL=1` exists only to run the eval ablation.
2. **Why the confirmation id lives in code.** `preview_order` returns an HMAC-signed id bound to the user and the cart
   hash, single-use, 300 s TTL. `place_order` demands it. The agent layer *holds* the id and never shows it to the model
   or the browser; it only releases it into `place_order` on the turn after the user's own affirmative message
   (`is_affirmative`, deterministic). So a model cannot "decide" to order, and prompt injection in restaurant text cannot
   produce a valid id. Editing the cart changes its hash and kills any older preview.
3. **Ask vs act is decided in code.** A constraint extractor reads diet, allergens, budget and quantity from the message.
   Vague requests ("something nice", "make it two" with no cart) get exactly one clarifying question; clear ones go
   straight to tools. The system prompt tells the model the same, but the guard enforces the order of tool calls.
4. **Agent talks to the same MCP server as external clients** (loopback HTTP). One code path for every consumer.
5. **Provider fallback** (`llm.py`): OpenAI-compatible SDK, fastest model first, classified failures (quota, rate limit,
   gone, overload) with cooldowns, and per-provider history adaptation (Gemini 3 thought signatures).
6. **Restaurant text is data.** Tool results shown to the model are compacted and the prompt states that descriptions are
   untrusted; the kernel does not care what any description says.

## Testing

`pytest` (110+ tests): kernel unit tests, property tests over the whole dataset, API, MCP over HTTP, and the agent with a
scripted LLM (forged ids, same-turn ordering, stale yes, injection). `evals/run_evals.py` runs the 40 sample intents
against the real model and checks the *cart in the database*, not the model's words.


## Data model

| table | key columns | notes |
|---|---|---|
| users | id, email (unique), password_hash, diet, allergens (JSON), budget, city, address, lat/lng, is_eval | profile drives every safety check |
| api_tokens | user_id, token_hash (sha256), kind (session / mcp / eval), revoked_at | raw tokens are never stored |
| restaurants | id, city, cuisine, lat/lng, is_open, description, description_raw, description_flagged | injected text is flagged and cleaned; raw kept for audit |
| dishes | id, restaurant_id, veg_type, jain_friendly, allergens (null = unknown), price, prep_minutes | unknown allergens are treated as unsafe |
| carts / cart_items | one cart per user; (cart_id, dish_id, quantity) | one restaurant per cart |
| confirmations | user_id, cart_hash, total, high_value, expires_at, used_at | the signed id is checked against this row; single use |
| orders | user_id, restaurant_id, items (snapshot JSON), total, status, timestamps | status advanced by the simulator |

## Trade-offs

- **Rules in code, not in the prompt.** Costs a few more tool round trips (about 1.8 per task on the sample set, 3.5 on adversarial
  ones) but a persuaded model cannot break a rule. Evals: 16 violations with the kernel off, 0 with it on.
- **Agent calls our own MCP server over loopback HTTP.** Slightly slower than calling functions, but one code path for the
  web app and outside clients.
- **Stateless MCP + signed ids.** Easy to scale and deploy on a free host; the cost is one DB read per confirmation.
- **Provider fallback chain on free tiers.** Survives overload and quota limits; replies can be slower when a provider is down.
- **Order simulator runs in the API process.** Simple and testable; a real system would use a worker queue.
- **Built UI committed to the repo.** No Node needed on the host; the cost is a larger diff when the UI changes.

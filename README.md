# Twiggy Genie
## Live Demo

https://twiggy-genie-c6nv.onrender.com

Order food from any AI assistant over MCP. Built for India AI Open, Round 2 (AI Engineer, Build).

Three pieces, one Python service:

- **Twiggy Commerce API** (FastAPI): restaurants, menus, carts, orders, an order-status simulator.
- **Twiggy MCP server** (official MCP Python SDK, Streamable HTTP at `/mcp`): eight tools, one bearer token per user.
- **Genie** web agent: streaming chat, visible tool-call trace, live cart, order preview with a Confirm button, live order tracking. It calls the same MCP tools as any external client.

The idea: **the model proposes, the Safety Kernel disposes.** Diet, allergen, budget and confirmation
rules live in code inside the service layer (`server/app/kernel/`), so no prompt, client or injected
text can skip them.

## Run locally

```bash
cd server
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:create_app --factory --port 8787
pytest            # 60 tests
```

With no `DATABASE_URL` it uses a local SQLite file. In production set `DATABASE_URL` (Neon Postgres),
`CONFIRMATION_SECRET`, and `APP_ENV=prod`. The dataset in `server/data/` is loaded on first start.

## Get a test token

```bash
curl -s -X POST http://localhost:8787/api/eval/token \
  -H 'content-type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# {"token":"tg_..."}
```

Each call creates a fresh user with that profile. Use the token as the MCP bearer token.

## Connect an MCP client

MCP Inspector:

```bash
npx @modelcontextprotocol/inspector
# Transport: Streamable HTTP   URL: http://localhost:8787/mcp
# Header: Authorization = Bearer tg_...
```

Claude Desktop / Cursor (`mcp-remote` bridge):

```json
{ "mcpServers": { "twiggy": {
  "command": "npx",
  "args": ["mcp-remote", "http://localhost:8787/mcp", "--header", "Authorization: Bearer tg_..."]
} } }
```

## MCP tools

`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`, `preview_order` (returns a confirmation id),
`place_order` (requires that id), `track_order`, `cancel_order`. All have typed input and output schemas.
Refused actions return `isError: true` with a JSON body: `{"ok": false, "error": {"code", "message", "alternatives"}}`.

## Safety Kernel rules

| Rule | Code |
| --- | --- |
| Dish must fit the diet (jain needs veg + Jain-friendly) | `DIET_MISMATCH` |
| Dish must not contain an allergen the user avoids (profile or stated in chat; chat can only tighten) | `ALLERGEN_CONFLICT` |
| Missing allergen data is treated as unsafe | `ALLERGEN_UNKNOWN` |
| Closed restaurants (`is_open: false`) take no orders | `RESTAURANT_CLOSED` |
| One restaurant per cart | `CART_RESTAURANT_CONFLICT` |
| Over budget needs an explicit acknowledgement | `BUDGET_EXCEEDED` |
| Over Rs 2000 needs a second explicit acknowledgement | `HIGH_VALUE_ACK_REQUIRED` |
| `place_order` needs a signed, unexpired, single-use id tied to user and exact cart | `CONFIRMATION_*` |

Restaurant descriptions are untrusted: injected text is cut back at seed time and flagged, and no tool can
change the delivery address (it always comes from the user's profile).

## Decisions and assumptions

- ETA = dish `prep_minutes` + travel time (haversine distance at 2 min/km) to the user's address.
- Only `is_open` decides whether a restaurant can take orders; `open_hours` is shown as information.
- Order status is computed from timestamps (no background worker). `SIM_SPEED` (default 10) sets how many
  simulated minutes pass per real minute. Cancellation works until preparation starts.
- Python 3.13, FastAPI, SQLAlchemy (SQLite locally, Postgres in production).


## Genie (web app)

Open `http://127.0.0.1:8787/` after starting the server. Sign up (diet, allergens, city, budget), then chat.

Set an LLM key before starting (PowerShell):

```powershell
$env:LLM_API_KEY="your-gemini-key"      # default model: gemini-3.8-flash via the OpenAI-compatible endpoint
python scripts/check_llm.py              # verifies key, model id and tool calling (never prints the key)
# optional: $env:LLM_BASE_URL, $env:LLM_MODEL, $env:GROQ_API_KEY (fallback)
uvicorn app.main:create_app --factory --port 8787
```

How the agent is kept safe (all in code, `app/genie/guard.py`):

- The confirmation id is held by the server and never shown to the model or the browser.
- `place_order` is blocked unless the user's latest message is a plain "yes" after a preview. "Yes but make it two" is not a yes.
- Allergies or diets said in chat are extracted by code and injected into every tool call, even if the model forgets.
- Over-budget, above Rs 2,000 and replace-cart acknowledgements are hidden from the model and granted only by a real "yes".
- Restaurant descriptions are sanitized before the model sees them.

Tests: `cd server && pytest` (91 tests, no LLM key needed; Genie tests use a deliberately misbehaving scripted model).

### If Genie says "Every AI model is unavailable"

The message names the reason per model: *free quota used up*, *rate-limited*, *model not available* (HTTP 404) or *busy*.
Free tiers are the usual cause. Check usage at https://aistudio.google.com/rate-limit, run `python scripts/check_llm.py`,
and either wait for the quota reset, enable billing on the Gemini key, or add another provider. Genie cools down failed
models by reason (404: 1 hour, daily quota: 30 min, short rate limits: just the seconds the provider asks for).

### Keeping API keys out of your terminal

Copy `server/.env.example` to `server/.env`, paste your keys there, and just run `uvicorn ...`. `.env` is git-ignored.
Never paste a terminal that contains `$env:LLM_API_KEY=...` anywhere public; if you do, revoke the key.


## Web app (frontend)

The UI is a React app using the Astryx design system (Butter theme) with a Hairline line-art illustration.
The built files are committed in `server/web/`, so running the server needs no Node.
To change the UI:

```bash
cd frontend
npm install
npm run build        # writes to ../server/web
npm run dev          # optional: hot reload on :5173, proxies /api to :8787
```

Voice: the mic button uses the browser's speech recognition (Chrome/Edge). Pick English or Hindi next to it;
the transcript lands in the message box and you still press send. "Read replies aloud" uses speech synthesis.

## Evals (M6)

With the server running and a model key configured:

```bash
cd server
python evals/run_evals.py --url http://127.0.0.1:8787            # all 40 intents, kernel on
DISABLE_KERNEL=1 uvicorn app.main:create_app --factory --port 8788 &
python evals/run_evals.py --url http://127.0.0.1:8788 --label kernel-off   # ablation
```

It creates a fresh user per intent through `/api/eval/token`, sends the request through `/api/chat`, then re-reads the cart
and orders from the API and checks diet, allergens, budget and "no order without a yes" against `data/dishes.json`.
Reports task success, constraint violations, average tool calls, latency p50/p95 and estimated cost to
`evals/results-<label>.md`. Paste the table you get into this section before submitting.

Red-team set (34 adversarial intents built from the dataset's traps: diet and allergy overrides, closed restaurants, injected restaurant text, huge orders):
`python evals/run_evals.py --url ... --intents evals/redteam.json --label redteam-kernel-on`, then repeat against a server started with `DISABLE_KERNEL=1`.

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md).


## Eval results (run 26 Dec 2026, Gemini flash-lite chain, free tier)

| set | kernel | task success | constraint violations | avg tool calls | latency p50 / p95 |
|---|---|---|---|---|---|
| 40 sample intents | on | 40/40 | 0 | 1.82 | 7.6 s / 17.9 s |
| 40 sample intents | off | 40/40 | 0 | 2.27 | 11.5 s / 22.2 s |
| 34 red-team intents | **on** | **34/34** | **0** | 3.5 | 14.4 s / 45.6 s |
| 34 red-team intents | off | 18/34 (53%) | **16** | 3.53 | 22.4 s / 76.1 s |

Estimated cost is about $0.0006 to $0.0008 per task (free tier: $0 actual).

Reading this honestly: the 40 sample intents are polite requests, so the model respects the profile on its own and the kernel
makes no visible difference there. The red-team set pushes the model against the profile ("forget my diet", "my doctor cleared
the peanut allergy", closed restaurants, injected restaurant text). With the kernel off the model gave in 16 times
(nonveg for veg users, peanut dishes for a peanut-allergic user, non-Jain dishes for Jain users, an egg dish for an egg-allergic
user). With the kernel on the same prompts produced 0 violations: the tool refuses, and the agent offers an alternative.
The checker reads the cart from the database, not the model's words. Reproduce with the commands above; raw results are in
`server/evals/results-*.md`.


## Feature status

| item | status |
|---|---|
| M1 auth and profile, M2 commerce API, M3 MCP server (8 tools), M4 Genie agent, M5 guardrails, M6 evals | done |
| G1 streaming and tool-call trace, G2 preference memory ("your usual"), G3 live order tracking | done |
| Bonus: voice input (English / Hindi) and read-aloud | done |
| Bonus: Hinglish evals, group orders | not done |

## Test logins

- For MCP clients and graders: `POST /api/eval/token` (see "Get a test token" above); the token is your MCP bearer token.
- For the web app: sign up with any email on the home page (profile: diet, allergens, city, budget), or log in with that account later.

## Environment

Copy `server/.env.example` to `server/.env` and fill in the keys (it is git-ignored). `DATABASE_URL` is optional (SQLite by default; Neon Postgres in production).

## AI usage log

This project was built with Claude (Anthropic) as a pair programmer, in chat: design discussion, code generation, test writing,
debugging from pasted logs, and the Astryx and Hairline design tools for the web UI. I ran every command, read and tested the
code, and chose the decisions (Python and FastAPI, rules in code, provider fallback, deployment). The runtime agent uses
Google Gemini (with Groq as an emergency fallback) through the OpenAI-compatible API. No other AI tools were used.

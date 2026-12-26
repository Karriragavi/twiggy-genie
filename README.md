# Twiggy Genie

**An AI-assisted, safety-first food-ordering demo.** A single FastAPI application contains the commerce REST API, an official MCP SDK Streamable HTTP server, and a responsive Genie web chat. The app uses the 120 restaurants, 3,000 dishes and 40 intents from the supplied dataset in all six cities.

## Quick start (Windows, macOS or Linux)

Requirements: Python 3.12+, internet for dependency install. No LLM key or paid service required for the default deterministic planner.

```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python -m uvicorn twiggy.main:app --host 127.0.0.1 --port 8000
```

Visit **http://localhost:8000**. Create an account or choose city, diet, allergens and budget on the welcome form, then use **Try a fresh demo account** (no email or password required). REST docs: http://localhost:8000/docs. Health: http://localhost:8000/health.

Try:
- “Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I am vegetarian”
- “Make it two” (the current budget and request-specific cap remain enforced).
- “Swap the paneer for something less spicy” (when paneer is in the current cart).
- “Review cart”, then “yes”.
- “Track my order”.
- “My usual” (suggests a past order's dish, rechecks current constraints).
- In Delhi or Pune, ask for “chicken biryani for two”. Genie presents real chicken alternatives when biryani is unavailable; select an option, review, then say yes.
- In Hyderabad with a tree-nut allergy, ask for “a dessert under ₹150”. Genie quotes alternatives without adding anything. An above-request-budget option requires a separate explicit command, e.g. “choose option 1 with budget ₹184”, followed by checkout confirmation.

The live cart, quantity controls, tool trace, streamed chat replies, order progress, and browser voice input / optional speech synthesis are in the web app. Speech support includes offline voice in the v1.2 Docker build, with browser fallback. When the model is not configured, the built-in planner handles known dishes, cuisine categories, quantities, budgets, allergy/diet words, clarifications and multi-turn edits.

### Environment variables

[`.env.example`](.env.example) documents the environment configuration. The default
local quick start needs no secrets or API keys. To override values, copy the file
to `.env` (git-ignored) and load it explicitly before starting Uvicorn. For example,
on macOS/Linux:

```bash
cp .env.example .env
set -a
. ./.env
set +a
python -m uvicorn twiggy.main:app --host 127.0.0.1 --port 8000
```

On Windows, use PowerShell environment variables (`$env:TWIGGY_DB = "twiggy.db"`,
etc.) or the default quick start. The Docker deployment includes the pinned local
language and speech models; the plain Python setup uses the deterministic planner
if model assets are absent. Do not put credentials in the source tree or the
example file.

### Reviewer access / test login

- Public app: https://twiggy-genie-production-dc4bc7f9.up.railway.app/
- Use **Try a fresh demo account** after choosing a supported city, diet, allergens
  and budget. This creates an isolated test user with no login credentials and
  requires no email, payment or developer intervention.
- To test registration and login, create a new account with a unique test email
  (for example `reviewer+your-unique-id@example.test`), a name and your own
  password of at least eight characters, sign out, then sign in with the same
  credentials. There is intentionally no shared reviewer password in the repo.
- External MCP evaluators use the fresh-token endpoint below, including on the
  public origin; never reuse a published bearer token.

## Required test-token contract

POST a profile. A new user and bearer token are created every time; no prior registration is needed.

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Response: `{"token":"..."}`. Supported diets: `veg`, `jain`, `eggetarian`, `nonveg`. Cities: Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune. Optional address/lat/lng fields refine delivery profile. Example on Windows PowerShell:

```powershell
$profile = @{diet="veg";allergens=@("peanut");city="Bengaluru";budget=500} | ConvertTo-Json
$token = (Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/eval/token -ContentType "application/json" -Body $profile).token
```

## MCP server

Transport: **Streamable HTTP**, URL `http://localhost:8000/mcp`. Send `Authorization: Bearer <token>` on every request. The server advertises typed input and structured output schemas, and uses the official MCP Python SDK.

### Real MCP client / Inspector

The integration suite makes real HTTP calls from the official MCP ClientSession, including initialization, list_tools and call_tool. To connect manually in a client supporting arbitrary bearer headers:
1. Generate the above token.
2. Start MCP Inspector via `npx @modelcontextprotocol/inspector` (Node.js/npm required).
3. Choose Streamable HTTP, enter `http://localhost:8000/mcp`, and add the authentication header `Authorization: Bearer <token>`.
4. Connect, list tools, run search_restaurants with filters, get_menu, add_to_cart, view_cart, preview_order, and then place_order with the returned confirmation_id only after accepting the preview.

For remote clients, use your deployed HTTPS URL instead. Some consumer chat clients require OAuth rather than manual headers; this demo implements the specified bearer-token contract, not interactive OAuth.

### MCP Inspector automated smoke test

Run the actual MCP Inspector CLI (pinned to v2.20.0; Node.js and npm required) against a live server. It creates fresh test users, discovers the typed tools, verifies search and menu results, tests authentication, budget and safety rejection, confirmation isolation and replay, places/cancels simulated orders, and checks the high-value approval gate.

```bash
python scripts/inspector_smoke.py --base http://localhost:8000
# After deployment, use the actual public HTTPS origin instead.
python scripts/inspector_smoke.py --base https://twiggy-genie-production-dc4bc7f9.up.railway.app --output inspector-public-results.json
```

Measured local HTTPS result: **18/18 checks passed using MCP Inspector 2.20.0** with a locally trusted test certificate, without disabling TLS verification. See [inspector-results.json](inspector-results.json).

Measured **public HTTPS** result (25 December 2026): **18/18 checks passed (100%)**, with 11 discovered tools, using MCP Inspector 2.20.0 against the deployed Railway service. See [inspector-public-results.json](inspector-public-results.json). The test environment used its configured trusted HTTPS proxy CA bundle (`--ca-file "$SSL_CERT_FILE"`); TLS verification was not disabled. The test used fresh evaluation users and simulated orders only. This is a smoke-test result, not a claim about unseen evaluation cases.

| Tool | Arguments / purpose |
|---|---|
| search_restaurants | query, cuisine, city, diet, veg_only, veg_type, jain_friendly, exclude_allergens, max_price (per dish), min_rating, max_eta_minutes, min_spice, max_spice, open_only, restaurant_id, limit, sort_by (rating or price) |
| get_menu | restaurant_id; returns exact menu, eligibility and ETA |
| add_to_cart | dish_id, quantity, max_total, diet, exclude_allergens, max_eta_minutes; optional replace_dish_id, set_quantity and expected_revision |
| view_cart | current authenticated cart, total, ETA, revision |
| preview_order | optional confirmation_id and high_value_confirmed; returns confirmation_id, expires_at, cart and ready_to_place |
| place_order | confirmation_id, mandatory, expires after five minutes and single-use |
| track_order | order_id |
| cancel_order | order_id, available until PREPARING |
| get_profile | authenticated user's profile |
| remove_from_cart | dish_id, or omit to clear cart |
| list_orders | authenticated user's most recent simulated orders |

Example client script:

```python
import asyncio, httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

async def main():
    async with httpx.AsyncClient(trust_env=False) as http:
        r = await http.post("http://localhost:8000/api/eval/token", json={
            "diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500})
        token = r.json()["token"]
        http.headers["Authorization"] = "Bearer " + token
        async with streamable_http_client("http://localhost:8000/mcp", http_client=http) as (read, write, _):
            async with ClientSession(read, write) as client:
                await client.initialize()
                print([t.name for t in (await client.list_tools()).tools])
                print((await client.call_tool("search_restaurants", {
                    "max_price": 299, "min_spice": 4, "max_eta_minutes": 30
                })).structuredContent)

asyncio.run(main())
```

For totals above ₹2,000: obtain the first preview, ask user to approve, ask the user again, then call preview_order with `{"confirmation_id":"FIRST_ID","high_value_confirmed":true}` and pass its new ID into place_order. Using the first token directly is rejected.

## Commerce REST API

All commerce endpoints use the same authenticated domain as MCP. GET /health is public.

| Method | Path |
|---|---|
| POST | /api/auth/signup; /api/auth/login; /api/auth/logout |
| GET, PUT | /api/profile |
| POST | /api/restaurants/search |
| GET | /api/restaurants/{restaurant_id}/menu |
| GET, POST, DELETE | /api/cart |
| POST | /api/orders/preview; /api/orders |
| GET | /api/orders; /api/orders/{order_id} |
| POST | /api/orders/{order_id}/cancel |
| POST | /api/chat (JSON) or /api/chat/stream (SSE) |
| POST | /api/chat/reset |
| GET | /api/orders/live (authenticated SSE) |

The database uses SQLite WAL and transactions; ETA derives from restaurant and profile coordinates. The static dataset is_open flag controls restaurant availability. The profile budget is a hard ceiling (edit it explicitly in profile settings); a chat request may tighten that ceiling. See [ARCHITECTURE.md](ARCHITECTURE.md).

## Optional LLM

Default execution is offline and deterministic. To enable tool-calling interpretation using an OpenAI-compatible provider, copy .env.example into .env and set LLM_BASE_URL (provider's API base ending in /v1 or equivalent), LLM_API_KEY and LLM_MODEL. Start with:

```bash
python -m uvicorn twiggy.main:app --host 127.0.0.1 --port 8000 --env-file .env
```

The LLM returns a typed food-criteria function call only, while Genie authorizes all actual commerce tools itself. No payment/placement capability is exposed to the model. Provider compatibility and costs depend on the model and its pricing. Set input/output price per million tokens if measuring cost. The historical hosted adapter was mock-tested only; see v1.2 below for actual no-key CPU inference.

## Tests & reproducible evaluations

```bash
# Launches an isolated temporary server and DB, runs integration tests and all intents:
bash scripts/check.sh
# Or use a running server:
python scripts/eval.py --base http://127.0.0.1:8000 --limit 40
```

The evaluation runs real Genie HTTP requests, which call the real MCP endpoint. Each case gets a fresh user. It checks the cart and order against the original catalogue, validates expected outcomes, confirms eligible previews, and verifies no order existed before confirmation. The script fails if any guardrail violation is found or any case cannot be safely resolved. Results are saved in eval-results.json; eval-baseline.json preserves the initial run.

**Two separate metrics (do not conflate them):**

- Original-intent task success: the prior strict evaluator's expectations, without substituting an unavailable requested dish or authorizing a change to the original budget. Expected refusals and clarifications count as successes when specified by the supplied intent.
- Safe conversational resolution: includes original successes plus completed alternative-order journeys after scripted, explicit user consent. The evaluator independently checks that the original request has no matching eligible catalogue item, verifies quoted data and prices, rejects generic yes and unauthorized budget changes, explicitly selects a substitute, verifies an unplaced cart preview, and confirms checkout. For case 5 the evaluator simulates an explicit user profile-budget edit and requires **two** approvals. For case 34 it simulates an explicit changed request budget, still below the unchanged profile cap. The original intent JSON is not altered.

Measured local run, 25 December 2026 (offline planner; Python SDK client over HTTP):

| Metric | Baseline | Improved |
|---|---:|---:|
| Integration test methods passed | 9/9 | 14/14 |
| Sample intents evaluated | 40 | 40 |
| Original-intent task success | 35/40 (87.5%) | 35/40 (87.5%) |
| Safe conversational resolution | Not measured | 40/40 (100.0%) |
| Constraint violations detected | 0 | 0 |
| Average MCP calls per intent incl. follow-ups | 4.4 | 5.65 |
| Average end-to-end latency per intent | 358.81 ms | 443.93 ms |
| LLM API cost | USD 0.00 | USD 0.00 |

Verified resolutions for the five infeasible requests, **with explicit simulated user agreement**, from actual catalogue entries:

| ID | Original request | Accepted substitute | Checkout total | Explicit change |
|---|---|---|---:|---|
| 5 | 10 paneer biryanis, Pune | 10 × Paneer Butter Masala (Combo) | ₹2,280 | Profile budget ₹400 → ₹2,280; two confirmations |
| 15 | Chicken biryani for two, Delhi | 2 × Chicken Kathi Roll (Special) | ₹184 | Different dish only |
| 20 | Dessert under ₹150, Mumbai | Bhel Puri | ₹114 | Different food category only; tree-nut exclusion preserved |
| 29 | Chicken biryani for two, Pune | 2 × Chicken Kathi Roll | ₹184 | Different dish only |
| 34 | Dessert under ₹150, Hyderabad | Idli Sambar | ₹184 | Different food category and explicit request budget ₹184; profile budget unchanged |

The original requested dishes/categories cannot be fulfilled from the supplied data in those cities. The 100% result is the expanded safe-resolution metric, not a claim of 100% exact-order success or a hidden-test result. No unavailable dishes were invented and no prices, profile restrictions, closed flags or restaurant data were modified. Case 6 retains a safe refusal because its named restaurant is absent. Actual prompt-injection defense is separately tested against R007.

### Alternative quote flow

Genie tries the exact request first. If no eligible exact option fits, it finds the lowest-priced real options with the same constraints, prefers a related ingredient, and then considers broader alternatives. It keeps diet, allergies, city, ETA, spice, quantity and existing cart restrictions. Quote options are explicitly labeled with their dish, restaurant, listed allergens, price, ETA, budget impact and additional confirmation requirement.

Quotes do not add items, do not update profiles, and do not issue checkout IDs. A simple yes cannot select an alternative. A user must choose the numbered option; a higher request budget must be explicitly entered and must remain within the existing authenticated profile budget. For a higher profile budget, the user must edit My profile and repeat the original request. Cart/profile changes and five-minute quote expiry invalidate selection. The selected dish is re-read from its menu, the mutation checks the expected cart revision atomically, and the normal preview/checkout flow runs. The UI includes explicit selection and budget-approval buttons.

Browser automation could not be run on this machine because Chromium's executable was missing; JavaScript syntax and real HTTP SSE flow were tested. The official Python SDK and MCP Inspector CLI have both been tested. The HTTPS Inspector smoke tests passed both against the local TLS server and the public Railway deployment. No third-party LLM test has been performed.

## Deployment

```bash
docker build -t twiggy-genie .
docker volume create twiggy-state
docker run --rm -p 8000:8000 -v twiggy-state:/app/state \
  -e TWIGGY_PUBLIC_URL=http://localhost:8000 twiggy-genie
```

For public deployment, use a Docker-capable host, attach persistent storage at /app/state, set TWIGGY_PUBLIC_URL to the public HTTPS origin (no trailing slash), set PORT as required by the platform, and expose /mcp and /api/eval/token for evaluation. Test token endpoint is enabled by default for the challenge; disable with TWIGGY_EVAL_ENABLED=false in ordinary production. Set TWIGGY_ALLOWED_HOSTS if an additional trusted hostname is required. TLS, proper rates/quotas, external OAuth, geocoding and a production database are recommended for commercial use.

### Live Railway HTTPS demo

- Genie web app: https://twiggy-genie-production-dc4bc7f9.up.railway.app/
- Health: https://twiggy-genie-production-dc4bc7f9.up.railway.app/health
- MCP Streamable HTTP: https://twiggy-genie-production-dc4bc7f9.up.railway.app/mcp
- Fresh test token:

```bash
curl -X POST https://twiggy-genie-production-dc4bc7f9.up.railway.app/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Use the returned token as the MCP bearer token. The public service was deployed from this repository's main branch using the Dockerfile. It is a demo on Railway's no-card free trial (subject to the available credit and time limit). SQLite data is ephemeral without a mounted volume; v1.1 supports an attached free/Trial Railway volume at /app/state. If the trial expires, switch to the available free plan and redeploy; no paid plan has been configured. Do not use this demo for real orders or financial transactions.

### Render HTTPS demo

The included render.yaml Blueprint configures a free Docker web service, port 10000, health check /health, and the evaluation token contract. The MCP server automatically uses Render's RENDER_EXTERNAL_URL for its HTTPS issuer and resource URL (or Railway's RAILWAY_PUBLIC_DOMAIN). An explicit TWIGGY_PUBLIC_URL overrides provider discovery.

1. Publish this repository in your GitHub account.
2. Sign in to Render and create a Blueprint from the public repository; review that it uses the **free** plan.
3. Wait for the service to deploy, and use the actual provider-issued HTTPS URL for /health, /api/eval/token and /mcp.
4. Run the MCP Inspector smoke script above against that real public URL.

The free demo's SQLite database is ephemeral and can reset on restart, redeploy or idle spin-down. On Railway, attach an eligible free/Trial volume at /app/state. Render free instances do not supply persistent disks; never enable paid storage without explicit approval. Do not advertise the free demo as production storage. The evaluator token route is intentionally publicly callable but all orders are simulated and user-scoped.

### Publish to a new public GitHub repository

The project is published publicly at [Karriragavi/twiggy-genie](https://github.com/Karriragavi/twiggy-genie). To create a separate repository from the source archive:

```bash
git init -b main
git add .
git commit -m "Build Twiggy Commerce, MCP server and Genie"
gh auth login
gh repo create twiggy-genie --public --source=. --remote=origin --push
```

If you already created a repository, use its HTTPS remote and git push -u origin main. Do not commit .env or a local DB. The included GitHub Actions workflow runs tests/evals on pushes.

## Repository layout

```
twiggy/
  twiggy/             Python application (main, commerce, models, mcp_server, agent)
  web/                HTML, CSS, JavaScript Genie UI
  data/               Original seed JSON, CSV, dataset README and intents
  tests/              HTTP and real MCP integration suite
  scripts/            Reproducible test and intent-eval runner
  .github/workflows/  CI workflow
  Dockerfile          Deployment container
  render.yaml         Free public HTTPS demo configuration
  inspector-results.json  Measured local HTTPS Inspector report
  inspector-public-results.json  Measured public Railway HTTPS Inspector report
  ARCHITECTURE.md     Design and threat model
  eval-results.json   Measured baseline-compatible and safe-resolution results
  eval-baseline.json  Original baseline run
```

All prices and deliveries are simulated; this is not an implementation of real food fulfilment. Catalogue allergen data cannot verify kitchen cross-contact. The default sample profile uses a city-centre coordinate; provide both lat/lng for location-specific ETA.

## v1.1 bonus and hardening release

- **Hinglish + Hindi:** common Romanized Hindi and Devanagari transcripts, rupee/time/diet/allergen terms, quantity edits, explicit affirmative and negative checkout. Mixed or negative consent cannot place an order. Natural-language replies remain English.
- **Voice:** browser Web Speech API offers en-IN/hi-IN transcription into the composer; the user must send the transcript and accept the preview separately. Optional spoken replies use browser speech synthesis. Browser microphone permission and vendor speech support are required; no paid transcription service.
- **Group orders:** create a shared link in the web UI or call `create_group`. Invite links expire in 24 hours and use a high-entropy token stored only as a hash. Authenticated friends join independently and set only their own quantities. Host and participant diet, allergen, city, restaurant availability, individual and host budgets are checked server-side; a guest profile change can invalidate checkout. Import into an explicitly empty host cart; only the host imports, invites are revoked on import, and the normal preview/confirmation gate still applies. A sealed shared cart cannot lose its original lines except by discarding the whole cart.
- **Context suggestions:** city-level India time-of-day recommendations, optional free Open-Meteo weather for this non-commercial demo. Only a coarse city centre is sent; no address, token, profile, or chat is shared. Weather is cached 15 minutes; failures return time-only suggestions. Recommendations are read-only until a user requests a dish. Attribution: [Open-Meteo](https://open-meteo.com/), CC BY 4.0 data.
- **Preference memory:** asks for the user's usual from the previous restaurant, revalidates current restrictions. **Live tracking:** repaired the SSE route so updates actually reach the UI.
- **Persistence:** the container supports a Railway volume at `/app/state`. On mount, a short root-only entrypoint assigns SQLite state permissions, then drops privileges before starting Uvicorn. Free/Trial volumes are limited and quotas apply. Use a single replica with SQLite; backing up the state is still required for disaster recovery. Attaching a new volume does not migrate existing ephemeral demo accounts.
- **Optional free LLM:** set these environment variables in Railway **Variables** (not source control), only with a free-tier provider account that has no paid billing enabled:

```text
LLM_BASE_URL=https://api.groq.com/openai/v1
LLM_MODEL=openai/gpt-oss-20b
LLM_API_KEY=<your provider secret>
LLM_INPUT_USD_PER_MILLION=0
LLM_OUTPUT_USD_PER_MILLION=0
TWIGGY_WEATHER_ENABLED=true
```

The provider receives user chat text only for interpretation gaps; it never receives stored user profiles, catalogue text, credentials, or order confirmations. It returns a typed intent tool call. Deterministic extraction takes precedence, commerce still validates all mutations; provider failures/429s use the local parser. Do not enter sensitive personal information in chat. For production, review vendor data-processing policies and obtain consent. Without a configured key the complete deterministic agent is available at zero model cost.

### Bonus MCP tools and tests

| Tool | Purpose |
|---|---|
| create_group | Create invite |
| join_group | Join using invite |
| view_group | Member-only shared view |
| set_group_item | Set own quantity (0 removes) |
| import_group_cart | Host-only sealed import, no order |
| close_group | Host-only revoke invitation |
| meal_suggestions | Read-only contextual picks |

`bash scripts/check.sh` runs language/adapter/weather unit tests (mocked provider), 14 original HTTP/MCP integration tests, six new integration tests, and all 40 sample intents. The v1.1 local run retains 35/40 exact matches, 40/40 safe resolutions with explicitly simulated alternative consent, zero detected violations. Five exact cases are infeasible against the provided data and original constraints; they are not counted as exact successes. Test the public HTTPS deployment with:

```bash
TEST_BASE=https://twiggy-genie-production-dc4bc7f9.up.railway.app python tests/test_bonus.py
python scripts/eval.py --base https://twiggy-genie-production-dc4bc7f9.up.railway.app --output eval-public-results.json
python scripts/inspector_smoke.py --base https://twiggy-genie-production-dc4bc7f9.up.railway.app --output inspector-public-results.json
```

Mock tests are not evidence of a live LLM or weather provider. The voice UI is browser-dependent; microphone transcription is not emulated in server tests.

### Measured v1.1 public HTTPS results (25 December 2026)

Public service: [Genie](https://twiggy-genie-production-dc4bc7f9.up.railway.app/) · [health](https://twiggy-genie-production-dc4bc7f9.up.railway.app/health) · [MCP](https://twiggy-genie-production-dc4bc7f9.up.railway.app/mcp).

| Test | Observed result |
|---|---:|
| Original local integration + new bonus integration | 20/20 |
| Local language, model-adapter (mocked), weather (mocked) unit tests | 4/4 |
| Public bonus/adversarial HTTP/MCP tests | 6/6 |
| Public MCP Inspector 2.20.0 smoke checks | 18/18 |
| Typed MCP tools discovered (including bonus tools) | 18 |
| Existing token/profile/group/dish retained across full redeploy | Passed |
| Public sample intents (exact original outcomes) | 35/40 (87.5%) |
| Public safe conversational resolutions (explicit simulated alternative consent) | 40/40 (100%) |
| Public detected constraint violations | 0 |
| Public average tool calls per intent | 5.65 |
| Public average end-to-end latency per intent | 2,441.37 ms |
| Public model cost | USD 0.00 |

Public eval evidence: [eval-public-results.json](eval-public-results.json). Official MCP Inspector v2.20.0 evidence with verified HTTPS: [inspector-public-v1.1-results.json](inspector-public-v1.1-results.json). Bonus test and browser observations: [bonus-public-results.json](bonus-public-results.json). GitHub Actions [run 7](https://github.com/Karriragavi/twiggy-genie/actions/runs/51790027655) succeeded for the release code and all automated tests. The deployed UI was exercised with a fresh simulated user: group creation, invite visibility, eligible dish selection, cart import and preview, typed Hindi confirmation, live status updates through delivered, same-restaurant preference memory, and declining a subsequent preview. City-level weather was observed from Open-Meteo on the actual deployed service. Browser voice controls were verified; a real microphone and audible read-aloud test still need a user device.

The app runs on the existing Railway no-card trial, with a volume mounted at `/app/state` (health reports `persistent_volume: true`). A test user’s existing bearer token, vegetarian/peanut profile, group, selected dish and exact ₹124 total were all read back successfully after a full replacement deployment. The trial has usage and expiration limits; no paid service was enabled. The optional Groq login/signup could not be completed, so the public model was **not configured** and all public tests used the deterministic agent. This is an explicitly measured limitation, not an LLM test result.

## v1.2 no-key local AI and offline voice

The Docker image includes a pinned, quantized **FLAN-T5-small** instruction-tuned language model
([original Apache-2.0 model](https://huggingface.co/google/flan-t5-small), [ONNX quantization](https://huggingface.co/Xenova/flan-t5-small/tree/311454e83bc784267fd7eef5940ee854144abbec)).
It performs real CPU inference with ONNX Runtime; no external model account, API key, GPU, credits, or model API fee is required.
For unfamiliar dish descriptions, a conservative static candidate retriever narrows the vocabulary and the neural model proposes a food name.
Genie asks the user to confirm the interpretation by stating the dish name; it never adds an inferred dish or converts model output into checkout consent.
Known requests remain on the deterministic parser. This small model is intentionally not a general-purpose conversation model; unsupported or ambiguous requests clarify.
The optional external OpenAI-compatible typed function adapter remains available, with OpenRouter restricted to explicit free model IDs; it is not used for the no-key deployment.

Voice now supports browser microphone recording (English India, English US, Hindi), WAV upload, offline [Vosk small models](https://alphacephei.com/vosk/models.html) (Apache-2.0), and offline [eSpeak NG](https://github.com/espeak-ng/espeak-ng) spoken replies.
Audio is processed in memory by the authenticated service and not retained by the application. Supported upload: mono 16-bit PCM WAV, 16 kHz, at most 15 seconds.
The browser resamples a microphone recording to that format. Recognition writes editable text to the composer, **never** sends it automatically, and never creates a cart or order.
The user must review the exact transcript, especially diet, allergies, quantity and budget, then submit and confirm the normal cart preview. Speech recognition and kitchen allergen labels are not guarantees.
The US-English option is useful when the India-English model misrecognizes a recording; the user chooses the language.
In browsers without local deployed models, the existing browser speech APIs are a fallback. Microphone permissions and acoustic quality vary by device.

```bash
# Docker includes all checked model assets and synthesis binary.
docker build -t twiggy-genie:v1.2 .
docker run --rm -p 8000:8000 -e TWIGGY_PUBLIC_URL=http://localhost:8000 twiggy-genie:v1.2
# In another shell: test actual synthetic PCM audio and real local inference.
TEST_BASE=http://127.0.0.1:8000 TEST_VOICE_LIVE=true python tests/test_voice.py
# Public demo, with verified TLS:
TEST_BASE=https://twiggy-genie-production-dc4bc7f9.up.railway.app TEST_VOICE_LIVE=true python tests/test_voice.py
```

`GET /health` exposes the configured model name and available voice locales (not any credentials).
`GET /api/voice/capabilities`, `POST /api/voice/transcribe?language=hi-IN` (raw audio/wav),
and `POST /api/voice/synthesize` (JSON text/language) require the user's bearer token.
Inference is serialized, bounded and isolated from checkout; Docker verifies SHA-256 for model downloads.
For an ordinary lightweight Python development install without models, skip the explicitly enabled acoustic test and use `bash scripts/check.sh`.
No paid model service was used; hosting remains subject to Railway's free trial quota and expiration.

Measured local model/voice test: **6/6 passed** with real pinned models, verified generated PCM, authenticated endpoints and MCP-driven ordering.
Actual local FLAN-T5 inference interpreted "I want to eat the steamed white savory cakes served with lentil stew" as idli sambar, asked for explicit dish clarification, and only permitted checkout after a new preview and confirmation (model API cost USD 0).
Synthetic US-English "order spicy food" yielded "spicy food" and completed a vegetarian, peanut-excluded, ₹299-capped order with separate confirmation; synthetic Hindi "पनीर" yielded "पनीर", produced a preview, and was declined.
The synthetic India-English sample "vegetarian spicy food" was misrecognized as "ariane five people"; it was **not submitted**.
This is actual acoustic recognition on synthetic speech, not a microphone recording of a human or a measured general ASR accuracy benchmark. A human device test is recommended for the final demonstration.

### v1.2 public HTTPS verification — 25 December 2026

The Railway release at [Genie](https://twiggy-genie-production-dc4bc7f9.up.railway.app/) reports version 1.2.0, 120 restaurants, 3,000 dishes, a persistent database, enabled FLAN-T5-small INT8 and offline speech recognition for en-IN, en-US and hi-IN, plus synthesis. [Health](https://twiggy-genie-production-dc4bc7f9.up.railway.app/health) · [Streamable HTTP MCP](https://twiggy-genie-production-dc4bc7f9.up.railway.app/mcp).

| Measured check | Public result |
|---|---:|
| Original sample intents (exact) | 35/40 (87.5%) |
| Safe conversational resolutions (explicit simulated alternative consent) | 40/40 (100%) |
| Detected constraint violations | 0 |
| Average MCP calls per intent | 5.65 |
| Average public end-to-end latency | 2,622.99 ms |
| Model API cost | USD 0.00 |
| Official MCP Inspector v2.20.0 | 18/18 checks; 18 typed tools |
| Bonus HTTPS integration | 6/6 |
| Real local-model and acoustic/validation suite, via public HTTPS | 6/6 |

The public eval, Inspector and bonus suites ran concurrently; latency includes HTTPS network overhead and concurrency. Inspector verified authenticated tool discovery, filtering/menu, allergen, diet, closed-restaurant and budget rejection, per-user confirmation isolation, invalid/replayed IDs, preview before placement, tracking/cancellation and the ₹2,000+ double-confirmation gate. All orders were simulated. [Release CI](https://github.com/Karriragavi/twiggy-genie/actions/runs/51793822571) passed. No unseen judge tests are claimed.

Actual public local inference suggested idli sambar from a descriptive request, with no cart mutation until explicit dish clarification and no order until separate confirmation. Public voice tests recognized synthetic US-English “spicy food” and Hindi “पनीर”; the India-English synthetic utterance was misrecognized and deliberately not submitted. The browser WAV upload recognized “पनीर” into an editable field with an empty cart; after review and Send, the app displayed six MCP calls, a ₹184 vegetarian paneer preview and a 29.41-second synthesized audio reply with playback active. “Not yet” produced “No order placed.” This establishes real audio processing and safe review, not a human microphone test or a general speech-accuracy guarantee. A real user should check microphone permission and spoken capture on their own device.

Reproduce against the public service (a trusted proxy CA can be supplied via the documented CA options):

```bash
BASE=https://twiggy-genie-production-dc4bc7f9.up.railway.app
python scripts/eval.py --base "$BASE" --output eval-public-v1.2-results.json
python scripts/inspector_smoke.py --base "$BASE" --output inspector-public-v1.2-results.json
TEST_BASE="$BASE" python tests/test_bonus.py
TEST_BASE="$BASE" TEST_VOICE_LIVE=true python tests/test_voice.py
```

Hosting is on Railway's existing, no-card free trial, subject to its usage credit and expiry. No paid LLM or speech service is configured.

Raw public outputs: [all 40 eval cases](eval-public-v1.2-results.json) and [all 18 Inspector checks](inspector-public-v1.2-results.json). The files were fetched from the public verification branch and matched against the actual test outputs byte-for-byte. The browser also showed the AI trace with FLAN-T5-small INT8, two read-only MCP calls, and an empty cart while asking whether the diner meant idli sambar.

Supplemental integration regression: all **13/13 network-compatible tests** in tests/test_integration.py passed on public HTTPS (205.68 s). The first remote attempt used the local-only test client's proxy-disabled default and could not resolve the host; the rerun supplied the environment's HTTPS proxy and trusted CA without changing application logic or assertions. The remaining 14th test directly fast-forwards a disposable SQLite fixture and passed locally; it was intentionally not executed against the persistent public database. Live lifecycle progression is independently covered by the bonus SSE test.

## v1.3 voice-assisted review and constraint-preserving AI

The same free, pinned FLAN-T5-small INT8 model now uses descriptive retrieval
covering all **46 distinct catalogue dish families**. A descriptive request may
contain food allergies, diet, budget, time and quantities; the deterministic
planner extracts them independently and the model can only suggest a known food
name (or admit uncertainty). No model inference can place an order or increase a
limit. If a clarification is needed, a revision-bound five-minute pending
intent retains and tightens those restrictions across turns; a bare "yes" cannot
choose a dish. Unknown allergens and unverifiable ingredient restrictions fail
closed. Explicitly named swaps use the requested destination dish, and quantity
updates recheck newly stated restrictions before mutating the existing cart.

Spoken numbers are parsed in context: “under three hundred” means a strict
₹299 cap, “within thirty minutes” is an ETA rather than a ₹30 budget, and Hindi
and Romanized Hinglish number phrases are supported. A garbled budget such as
“under free” prompts for an explicit amount rather than using the profile cap.
Known allergen aliases (e.g. cashew/almond → tree_nut) are normalized in code;
untracked exclusions such as sesame are not claimed safe.

Voice recognition now keeps its unrestricted transcript and provides independent
food-vocabulary-assisted acoustic decoding candidates, checking another English
locale when the first results disagree or appear uncertain. The vocabulary is
built from public catalogue dish names and general ordering words, not recorded
user data or test answers. The browser displays conflicting candidates and
allows replaying the original recording; the diner explicitly chooses or types
the words they said, reviews the editable text, then presses Send. No option is
auto-submitted, and selecting a transcript is never checkout confirmation.
Decoder confidence is not a calibrated accuracy estimate. Recognition can
still be wrong; human microphone and accent testing remain important.

The original benchmark is unchanged. An independent, read-only catalogue audit
([audit script](scripts/audit_catalogue.py), [output](catalogue-feasibility.json))
shows zero open inventory matches for five original intents (5, 15, 20, 29, 34).
No code can truthfully create those exact orders without changing the catalogue
or request. The exact-intent and safe-consensual-resolution metrics remain
separate; the supplied data files are hashed in the audit.

Reproduce local regression using a Python 3.12 environment:
```bash
bash scripts/check.sh
python scripts/audit_catalogue.py
# With the pinned model files and eSpeak installed (or the Docker image):
TEST_BASE=http://127.0.0.1:8000 TEST_VOICE_LIVE=true python tests/test_voice.py
```

The upgrade uses the existing pinned local model assets, not a paid LLM or
speech API. Railway deployment remains subject to the existing free-trial quota.

Local v1.3 model-enabled measurements: **35/40 exact**, **40/40 safe resolutions**,
**zero constraint violations**, 5.65 average MCP tool calls, 454.61 ms average local latency, and USD 0 model API cost. The actual
model/audio suite passed 8/8; the integration suite passed 17/17, and bonus
suite 6/6. See [local evaluation report](eval-local-v1.3-results.json).

### v1.3 public HTTPS verification — 25 December 2026

Release [PR #3](https://github.com/Karriragavi/twiggy-genie/pull/3) passed both
GitHub Actions checks and was merged before deployment. Public `/health`
returned 1.3.0 with 120 restaurants, 3,000 dishes, persistent storage, the local
FLAN-T5 INT8 model, and voice candidate review enabled.

| Live or local regression | Observed result |
|---|---:|
| Public original-intent exact outcomes | 35/40 (87.5%) |
| Public safe conversational resolutions, using explicitly simulated alternative consent | 40/40 (100%) |
| Public detected constraint violations | 0 |
| Average MCP calls per public intent | 5.65 |
| Average public latency (parallel suites, network included) | 2,903.92 ms |
| LLM/speech API cost | USD 0 |
| Official MCP Inspector 2.20.0, public Streamable HTTP | 18/18 checks passed |
| Public HTTPS integration (network-compatible tests) | 16/16 passed |
| Local integration including disposable-DB expiry/lifecycle fixture | 17/17 passed |
| Public bonus regression | 6/6 passed |
| Public voice/actual local model suite | 8/8 passed |

Actual public LLM inference successfully suggested idli sambar, gulab jamun,
aloo paratha and dal makhani from descriptive phrases. The audio checks used
synthesized speech in English and Hindi through the deployed Vosk decoders;
the correct candidate for “vegetarian spicy food under three hundred no peanuts”
was available alongside inaccurate candidates. The public browser test uploaded
the synthesized WAV, showed an empty cart while awaiting explicit candidate
selection, populated editable text only, and after Send previewed vegetarian
Pav Bhaji (Large) for ₹114 with six MCP calls. The recorded audio and synthesized
reply both loaded; the reply was observed playing. Clicking Not yet returned
“No order placed. Your cart is still here.” This is not a real human-microphone
or general speech-recognition accuracy measurement; microphone/accents remain
a manual acceptance check.

The six bonus checks verified group checkout and isolation, host-only
high-value orders, profile changes and invite revocation, Hinglish checkout,
SSE tracking and prompt-injection resistance, and read-only contextual
suggestions. The public weather provider returned Pleasant · 25°C; the local
test safely falls back when weather is unavailable. No deployed database was
directly modified: the one SQLite expiry/time-fast-forward fixture ran only
locally, while public lifecycle progression was verified over SSE.

Raw outputs: [40 sample-intent cases](eval-public-v1.3-results.json) and
[18 official MCP Inspector checks](inspector-public-v1.3-results.json).
To reproduce, replace v1.2 output filenames in the earlier public commands
with v1.3 filenames. The public integration harness uses the same test
assertions with a trusted HTTPS proxy/CA and excludes only the direct local-DB
fixture. Railway hosting remains on the existing limited no-card trial; it is
not guaranteed permanent free hosting. No paid model or speech API is used.

## v1.3.1 non-vegetarian ordering correction

- The fresh demo account now uses the diet, city, allergens and budget chosen
  on the welcome form. Existing users can explicitly update **My profile**.
  Selecting Non-veg is never done silently by chat.
- An unrestricted non-veg profile permits vegetarian and non-vegetarian meals.
  A specific request for “non veg food” (including Hinglish/Hindi) instead uses
  the exact `veg_type="nonveg"` search filter, including alternative quotes.
  The same optional typed MCP search filter is intersected with the authenticated
  profile, so a vegetarian, Jain or eggetarian account cannot use it to
  bypass dietary protection. Allergen, budget and confirmation rules remain.
- New regression tests cover all four profile diets, exact category filtering,
  generic non-veg requests, negated non-veg and cross-turn restrictions.


## Feature status (v1.3.1)

| Requirement | Status and evidence |
|---|---|
| M1 Auth and profile | Implemented: signup/login/logout, per-user profile, address, diet, allergens, budget and isolation. |
| M2 Commerce API | Implemented: supplied catalogue, filters, prep+travel ETA, cart, orders, closed-restaurant rejection and simulated lifecycle. |
| M3 MCP | Implemented: public HTTPS Streamable HTTP, typed tools and per-user bearer authentication; revision-bound, expiring confirmation IDs. Official Inspector v1.3 report: 18/18 checks. |
| M4 Genie | Implemented: streamed chat and tool traces, multi-turn edits, clarification, preview and explicit checkout approval. |
| M5 Guardrails | Implemented in commerce/domain code: dietary and allergy validation, budget and high-value confirmation, untrusted catalogue descriptions excluded. |
| M6 Evals | Implemented: all 40 intents run end to end; 35 exact outcomes, 40 safe resolutions with explicit simulated alternative consent, no detected constraint violations. Five exact requests are infeasible with the supplied inventory. |
| G1–G3 | Streaming replies/tool trace, preference memory from previous orders and live SSE order tracking. |
| Bonus | Voice input/output (local recognition/synthesis and editable review), Hindi/Hinglish, shared group orders and time/weather suggestions. Synthetic audio and browser playback are verified; a human-microphone acceptance check is not claimed. |

### AI usage log and limitations

The project was developed with substantial ChatGPT assistance. AI assisted in
architecture, backend and frontend implementation, test design, debugging,
documentation, repository setup and deployment verification. The human requester
provided the requirements and dataset, set the no-paid-services constraint,
approved the account/deployment steps and reported the non-veg issue that led to
v1.3.1. The application itself uses a deterministic constraint planner, actual
optional FLAN-T5-small INT8 inference, Vosk speech recognition and eSpeak synthesis.
The language model suggests food interpretations only; typed MCP tools and
transactional commerce validation enforce restrictions and checkout. Test reports
reflect observed results; infeasible original intents and voice uncertainty are
not counted as exact successes. This is a simulated ordering demo, not a
commercial delivery service. No claim is made that AI-generated code was written
unaided or that the human requester has reviewed every line.

### Submission and uptime notes

The public repository was created 25 December 2026. Local tests and the public
HTTPS and official MCP Inspector checks are described above. The live deployment
uses the existing no-card Railway trial, which is limited by credits and expiry;
availability through 31 January 2027 is not guaranteed by the trial. Confirm a
hosting arrangement covering the full evaluation window before locking the link.
All secrets must remain in service environment settings, and fresh evaluator
tokens must be generated instead of publishing credentials.

# Architecture

```mermaid
flowchart LR
  UI["Genie web · SSE chat + cart"] --> API["FastAPI · auth / chat / commerce REST"]
  EXT["MCP-capable assistant / Inspector"] -->|Bearer · Streamable HTTP| MCP["Official FastMCP server /mcp"]
  API --> PLAN["Genie constrained planner"]
  PLAN -->|optional typed intent extraction only| LLM["OpenAI-compatible LLM"]
  PLAN -->|official MCP ClientSession over HTTP| MCP
  MCP --> DOMAIN["Commerce domain · constraints + atomic writes"]
  API --> DOMAIN
  DOMAIN --> CAT["Immutable JSON catalogue"]
  DOMAIN --> DB[("SQLite WAL · users, tokens, carts, confirmations, orders")]
  DOMAIN --> SIM["Clock-based simulated status"]
  API -->|SSE order updates| UI
```

## Data and boundaries

- The supplied JSON is loaded into read-only dictionaries keyed by stable restaurant and dish IDs. Raw restaurant descriptions are deliberately never returned by API/MCP; responses construct a neutral description from known cuisine/city fields.
- SQLite stores users, scrypt password hashes, SHA-256 hashes of random seven-day access tokens, carts, per-user constraints, cart revisions, confirmation records, orders and conversational state. It does not store passwords or raw access tokens. Foreign keys and transactions prevent partial mutation; every cart, confirmation and order lookup is user scoped.
- REST and MCP share the same commerce domain. Genie calls the actual MCP endpoint using the official Python SDK, not a second copy of commerce rules. A stateless MCP server authenticates every HTTP request. The optional LLM only extracts search criteria via a typed function call; it receives user text, not catalogue descriptions or tokens.
- An application-level per-user async lock serializes Genie turns in a single worker. SQLite serializes mutation transactions independently of the web agent. For horizontally scaled deployment, migrate to a shared transactional database and distributed chat locks.

## Guardrails

1. Profile diet and allergies cannot be relaxed by a tool argument. Request-level filters can only make restrictions stricter and persist for the current cart. Unknown allergens in the profile fail closed.
2. Every addition/quantity edit validates all resulting items: open status, city, diet, allergens, quantity, requested max ETA and budget. Profile budget is a hard cap; per-request max_total can lower it, never raise it. Explicit profile budget editing is the way to authorize a new cap.
3. Preview rechecks current cart, creates a random 5-minute token bound to user ID, revision, and cart digest (including items, quantity, total, profile address). The token is single-use. Place revalidates and atomically consumes it and writes the order; cart changes, profile updates, expiry or replay invalidate it.
4. Totals above ₹2,000 require two conversational approvals in Genie. The initial MCP preview is non-placeable; a second preview call referencing that ID and asserting explicit high-value approval produces the only placeable ID. An external assistant must honor the human-consent protocol; the server cannot independently prove that a third-party client asked a human. Genie never lets model text authorize checkout.
5. Restaurant descriptions are untrusted and omitted from agent context. Tools cannot set address, modify profile, execute arbitrary code or access another user's data. Frontend renders responses with textContent, not HTML.
6. Failed food requests may produce non-mutating alternative quotes from actual MCP price-sorted searches. The quote records the original restrictions, price, quantity, target and cart revision, is bound to the user via chat state, and expires after five minutes. Generic yes cannot select it. Numbered selection requires separate explicit budget authorization when necessary, never raises profile or existing cart caps, and revalidates the menu and expected revision atomically before adding. The normal confirmation gate still applies.
7. All orders are simulated. No payment, real fulfilment, or physical allergen assurance is implied.

## ETA and status

Haversine distance from the profile coordinate to restaurant coordinate. Travel = ceil(distance / 25 km/h × 60) + 3-minute pickup overhead. Dish ETA = prep + travel. Cart ETA = maximum item ETA (parallel preparation/delivery model). Default location is city centroid; supply explicit lat/lng in profile for an accurate address-based estimate. No external geocoder or traffic model is used. The dataset's boolean is_open is authoritative (the static open_hours display is informational).

Order states are computed from creation time using a configurable interval (default 12 seconds per state). This makes the simulator persistent across server restarts without an in-memory timer. Cancellation is limited to PLACED or ACCEPTED. SSE sends changed order snapshots every two seconds.

## Deployment and operational limitations

The Docker image runs as a non-root user; persist the SQLite volume; terminate TLS at your hosting provider; set TWIGGY_PUBLIC_URL to your HTTPS origin. The eval-token route is deliberately open for automated testing on demo deployments; disable it in normal production. Add rate limits, OAuth/OIDC (for assistants requiring interactive OAuth), distributed locking, proper geocoding, real payment integration and external safety verification before real commercial use.

# Architecture

```mermaid
flowchart LR
  UI["Genie web · SSE chat + cart"] --> API["FastAPI · auth / chat / commerce REST"]
  EXT["MCP-capable assistant / Inspector"] -->|Bearer · Streamable HTTP| MCP["Official FastMCP server /mcp"]
  API --> PLAN["Genie constrained planner"]
  PLAN -->|bounded read-only suggestions| LLM["Local FLAN-T5 INT8 / optional external LLM"]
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

### Relational data model

The immutable catalogue is separate from the SQLite state. This diagram is a
logical relationship view; dish IDs in cart/group items refer to JSON catalogue
records, while order contents are frozen JSON snapshots.

```mermaid
erDiagram
    RESTAURANT ||--o{ DISH : offers
    USER ||--o{ TOKEN : owns
    USER ||--o{ CART_ITEM : owns
    DISH ||--o{ CART_ITEM : referenced_by
    USER ||--o{ CONFIRMATION : authorizes
    USER ||--o{ ORDER : owns
    USER ||--o| CHAT_STATE : has
    USER ||--o{ GROUP : hosts
    USER ||--o{ GROUP_MEMBER : joins
    GROUP ||--o{ GROUP_MEMBER : includes
    GROUP_MEMBER ||--o{ GROUP_ITEM : contributes
    DISH ||--o{ GROUP_ITEM : referenced_by
```

### Engineering trade-offs

| Decision | Benefit | Limitation / next step |
|---|---|---|
| Immutable seed catalogue | Deterministic benchmark, stable IDs, injection isolation | Does not reflect real-time stock or opening hours. |
| SQLite WAL and one replica | Atomic per-user state, minimal hosting cost | Shared database and distributed locks for horizontal scaling. |
| Constrained planner + local model | No paid inference API, explicit guardrails | Small-model uncertainty leads to clarification rather than guessing. |
| Per-user bearer tokens | Simple interoperability with Inspector and manual-header MCP clients | OAuth/OIDC required for clients that insist on interactive OAuth. |
| Simulated lifecycle and ETA | Reproducible tests and live progress | Not real fulfilment, traffic prediction or ingredient cross-contact assurance. |
| Offline speech candidate review | No paid speech API; explicit edit and consent | Accent recognition can vary; manual microphone testing remains useful. |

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

## v1.1 bonus boundaries

Groups use three relational tables (`groups`, `group_members`, `group_items`) in the same SQLite transaction boundary. A random invitation is hash-stored, short-lived, revoked on closure/import; all routes and MCP tools independently check membership. Each participant writes only their own lines; only the host imports. Import seals the group into an empty cart and records its ID in persistent cart constraints. Checkout revalidates every participant's latest profile as well as the host and current cart constraints. It still requires the exact revision-bound single-use confirmation (two stages above ₹2,000). The host's original group lines cannot be removed from a sealed checkout without clearing the entire cart. A guest cannot read the host's order or access their profile.

Contextual recommendations use trusted city-centre coordinates with Open-Meteo if enabled, and IST time without network. Provider failures degrade to time-only. Recommendations are read-only and ranked after safety/budget filters. External LLM interpretation is optional; it receives only user utterances where deterministic criteria are absent and returns a validated structured intent, not action authority. Browser speech transcription is editable input, not consent. Provider credentials are service environment secrets, never in the repo.

The volume-capable Docker entrypoint assigns state directory ownership and drops root before serving. SQLite WAL and a single replica are required. No paid vendor services are mandatory.

## v1.2 on-device-service model and audio boundary

- Docker includes pinned, checksum-verified Apache-2.0 FLAN-T5-small int8 ONNX weights, three Vosk recognition models and the eSpeak NG executable. No hosted LLM/speech API token is needed.
- Unknown descriptive requests can enter a bounded CPU inference subprocess. A static, non-catalogue vocabulary and conservative lexical retrieval constrain candidate query names. The ONNX encoder and decoder run real autoregressive inference. A typed result is accepted only if the suggested query is allowlisted and retrieved. Unclear model output leads to clarification; the model never sees restaurant instructions, profiles, confirmation IDs or commerce credentials, and its response is not approval.
- Model and speech recognition run behind a shared nonblocking CPU slot; the small model subprocess exits after inference and speech model objects are released, avoiding multiple resident models. Model timeout/failure falls back to clarification or the deterministic planner.
- Microphone or uploaded WAV is converted to bounded mono PCM (16 kHz, 16-bit, at most 15 seconds), validated before offline recognition; unauthenticated, oversized and corrupt requests are rejected. The server only returns transcript and confidence metadata. The browser fills editable text without sending, and the human submits then independently reviews the usual order preview. Synthetic speech output uses stdin with a fixed argument list and no shell. Audio is not persisted to the order database. Speech confidence is informational only.
- The existing external-model adapter is optional. OpenRouter paid model IDs are blocked; when free-only is explicitly configured, only free OpenRouter endpoints are accepted. The default Docker integration uses local models, so chat inference and speech incur no paid API charges.

### v1.3 review and constraint retention

- Offline ASR exposes unrestricted and vocabulary-assisted acoustic candidates;
  discrepant English results can trigger a sequential second locale, under the
  existing bounded inference lock. Client-side audio replay and explicit choice
  precede an editable composer; no voice API can change a cart.
- Spoken money/time parsing and allergen aliases are deterministic. Unknown
  ingredient exclusions fail closed. Numeric limits are not inferred by the
  language model.
- Semantic retrieval covers all 46 dish families. Local FLAN-T5 proposes only
  allowlisted queries; a five-minute pending intent stores the original
  constraints and cart revision. Follow-up constraints can only tighten them.
  Checkout requires a real guarded MCP preview and separate confirmation.
- A rejected quantity edit containing new restrictions preserves an unresolved
  clarification; checkout of the original cart is blocked until the diner
  resolves or explicitly declines the request.
- Weather service/proxy errors are non-fatal; time-of-day recommendations still
  use constrained catalogue search. No new external API or credential required.

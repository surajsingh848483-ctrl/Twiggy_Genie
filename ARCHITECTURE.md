# Architecture and checkout decisions

A single FastAPI process serves the browser, JSON API and Streamable HTTP MCP endpoint. Genie uses an MCP client over loopback. External clients connect to the same tool definitions.

```mermaid
flowchart TD
    UI[Genie web chat] --> Chat[genie.py]
    Chat -->|Search text| LLM[genie_llm.py and optional Groq]
    LLM -->|Validated filters| Chat
    Chat -->|Bearer token| MCP[twiggy_mcp.py]
    Client[External assistant] -->|Bearer token| MCP
    MCP --> Shop[Commerce and profile checks]
    API[FastAPI routes] --> Shop
    Shop --> Data[Catalogue JSON and SQLite]
    Shop -->|Order updates via SSE| UI
```

## Data and identity

main.py registers the restaurant, authentication, cart and Genie routers and installs MCP. restaurant_routes.py serves catalogue browsing. auth_routes.py stores salted PBKDF2 password hashes and expiring session token digests. Authenticated identity scopes cart, preview and order access. The public evaluation route creates new simulated users. It cannot select an existing user's cart.

cart_routes.py looks up dish prices by ID. It checks city, open status, diet, Jain eligibility, excluded allergens and budget. The simulator uses the dataset's is_open flag. Travel time is the straight-line distance in kilometres multiplied by three minutes per kilometre, rounded up. Preparation time is added to travel time. Default coordinates represent the city centre.

## How Genie decides

genie.html sends chat turns and displays streamed tool events, reply fragments and a live cart. The server handles explicit commands such as yes, cart edits and tracking. Ambiguous input such as “make it two” with no dish prompts one question. For actionable food requests, local extraction and an optional validated model proposal provide search filters. The planner has no purchase action. A provider error can interrupt a search.

The MCP layer omits restaurant descriptions from its structured restaurant data. The planner receives customer search text. Restaurant content never grants authority to alter a profile or approve a purchase. Extra request filters can narrow the eligible choices. The commerce checks remain active for direct tool calls.

## Why the confirmation ID lives in code

1. A preview saves a user-bound cart snapshot, a digest of a random confirmation ID and a five-minute expiry. The browser keeps the returned ID for the next turn.
2. Genie waits for explicit approval. External clients must also present the preview and collect consent. The server can verify possession of an ID but cannot independently observe the external user's conversation.
3. Checkout uses a SQLite write transaction to verify ownership, expiry and the current cart. Edits require another preview. A used ID cannot place another order.
4. Above ₹2,000 the first approval returns CONFIRM_AGAIN with a new ID. The client asks again. A budget cap still applies.
5. Successful checkout stores the order and clears the cart. Status advances every 60 seconds from PLACED to ACCEPTED, PREPARING, OUT_FOR_DELIVERY and DELIVERED. Cancellation is allowed in the first two states. The browser receives server-sent events.

## Deployment checklist

Use one instance with a writable, persistent location for twiggy_auth.sqlite3 beside auth_routes.py. Ephemeral storage loses accounts and orders on replacement. Session-specific chat state in memory may also reset on restart. Run from the project root with a POSIX shell and a platform-provided PORT.

```sh
uv sync --frozen
uv run uvicorn main:app --host 0.0.0.0 --port "$PORT"
```

Set TWIGGY_PUBLIC_HOST to the external hostname without a path or scheme. Keep PORT consistent for the loopback client. Configure GROQ_MODEL and GROQ_API_KEY in the host's secret settings when enabling the model. Terminate HTTPS at the host and allow streaming responses and Authorization headers. Apply request limits to demo signups and chat to control costs.

Verify /genie, /docs, POST /api/eval/token and authenticated /mcp on the public origin. Repeat the preview and confirmation flow with separate users. This is a deployment procedure, not a claim of a live deployment.

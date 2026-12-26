# Twiggy Genie architecture

[Live demo](https://twiggy-genie-s9ne.onrender.com/genie) · [Setup and test profiles](README.md) · [API documentation](https://twiggy-genie-s9ne.onrender.com/docs)

Twiggy Genie simulates food ordering. A browser user and an external assistant can both search the same catalogue and place a simulated order. Both paths use the same checkout rules. The optional language model proposes search filters. The commerce code calculates prices, checks the saved profile and decides whether an order may proceed.

## System diagram

```mermaid
flowchart TD
    Browser["Browser · genie.html"]
    Client["External MCP client"]
    Groq["Groq · optional search planning"]
    subgraph Service["FastAPI process · main.py"]
        Chat["Genie · POST /api/chat"]
        Planner["Planner · genie_llm.py"]
        Tools["Authenticated MCP · /mcp"]
        Routes["Profile, catalogue and cart routes"]
        Shop["Commerce functions and identity checks"]
        Events["Order status stream"]
    end
    Browser -->|Chat turns| Chat
    Chat -->|NDJSON replies and tool events| Browser
    Browser -->|Browsing and account requests| Routes
    Chat -->|Search text| Planner
    Planner <-->|Search request and proposal| Groq
    Planner -->|Validated filters| Chat
    Chat -->|Loopback HTTP with bearer token| Tools
    Client -->|Streamable HTTP with bearer token| Tools
    Tools --> Shop
    Routes --> Shop
    Shop -->|Read| Catalogue["Catalogue JSON"]
    Shop <-->|Read and write| DB["SQLite"]
    Events -->|Check owner and status| Shop
    Events -->|Server-sent events| Browser
```

[main.py](main.py) registers the HTTP routes and mounts the MCP server. [genie.py](genie.py) connects to `http://127.0.0.1:$PORT/mcp` with the user's token. External clients use the public HTTPS origin with the same `/mcp` path. The MCP server calls the Python commerce functions directly.

## From a request to a preview

Consider “Mujhe 500 ke andar chicken biryani chahiye” from a Hyderabad user with a non-vegetarian profile.

1. **Capture the request.** [genie.html](genie.html) accepts typed text or a transcript the user can review. The browser sends the text, language choice and any pending confirmation ID to `POST /api/chat`. The token travels in the authorization header.
2. **Identify the action.** Genie handles commands such as approval, cart edits and tracking in code. If “make it two” has no clear target, Genie asks which dish to change. For a food search, local matching preserves phrases such as “chicken biryani” ahead of shorter terms such as “chicken”.
3. **Build search filters.** Without a Groq key, Genie uses local rules. With a key, [genie_llm.py](genie_llm.py) can send search text to Groq. It expects one `search_restaurants` proposal, validates the arguments and rejects an inconsistent spice range. Provider errors can interrupt a search. The model has no checkout action.
4. **Check eligibility.** Genie reads the cart and searches through MCP. A stricter request can narrow the saved profile limits. A higher requested budget cannot override the profile cap. For example, changing the city to Bengaluru can leave this search with no match even when the diet allows chicken.
5. **Return a review.** Genie adds an eligible choice and requests a preview. If the search has no match, it asks about alternatives. The browser receives newline-delimited JSON containing tool progress, reply fragments and the resulting confirmation ID.

### Tool interface

[twiggy_mcp.py](twiggy_mcp.py) exposes eight tools. The [README](README.md) gives example inputs and connection steps.

| Task | Tools | Contract |
|---|---|---|
| Discover food | `search_restaurants`, `get_menu` | Return structured catalogue fields. Restaurant descriptions are excluded from tool results. |
| Manage a cart | `view_cart`, `add_to_cart` | Read or change the authenticated user's cart. Quantity zero removes a line. |
| Review and order | `preview_order`, `place_order` | Present the current preview and obtain consent before submitting its ID. |
| Follow an order | `track_order`, `cancel_order` | Check order ownership and enforce the cancellation window. |

## Data model

### Catalogue

[restaurant_routes.py](restaurant_routes.py) serves catalogue browsing. The supplied [dataset](data/twiggy_genie_v1/) contains 120 restaurants and 3,000 dishes across six cities. Each dish links to one restaurant through `restaurant_id`. The restaurant supplies the city, coordinates, cuisine and `is_open` flag. The dish supplies its price, diet classification, Jain eligibility, allergens, spice level and preparation time. Cart lines reference the original dish IDs.

### User and order records

[auth_routes.py](auth_routes.py) and [cart_routes.py](cart_routes.py) use `twiggy_auth.sqlite3`. Each row outside `users` belongs to one user through `user_id`.

| SQLite table | Key and relationship | Stored data and purpose |
|---|---|---|
| `users` | Primary key `id` | Profile JSON and optional login credentials. Registered accounts store a salt and a PBKDF2 password hash. |
| `sessions` | Primary key `digest`, many sessions per user | Token digest and expiry for bearer authentication. |
| `delivery_points` | Primary key `user_id`, zero or one per user | Optional latitude and longitude. Without a saved point, ETA uses the city centre. |
| `cart_items` | Composite key `(user_id, dish_id)` | One line per dish per user. Stored quantities range from 1 to 100. |
| `previews` | Primary key `user_id`, at most one active preview | Confirmation digest, cart snapshot, expiry and second-approval flag. A new preview replaces the previous one. |
| `orders` | Primary key `id`, many orders per user | Reviewed snapshot, placement time and cancellation flag. Later cart edits leave this snapshot unchanged. |

The browser keeps the bearer token in session storage and the pending confirmation ID in page memory. `POST /api/eval/token` creates a fresh simulated user. It cannot select another account. The MCP authentication layer checks credentials before initialization or tool discovery. It binds identity to the request and clears that context after the request finishes.

## Cart and checkout guarantees

The server reads prices from the catalogue, restricts the cart to one restaurant and checks city, open status, diet, Jain eligibility, excluded allergens and profile budget. The total is the sum of each catalogue price multiplied by its quantity. The simulator assumes dishes cook in parallel. ETA is the longest preparation time plus three minutes per kilometre of straight-line travel, with travel time rounded up. Allergen checks depend on sample labels and cannot establish real-world food safety.

### Why approval stays in code

1. `preview_order` saves a user-bound snapshot and the digest of a random confirmation ID. The ID expires after five minutes. A profile update triggers deletion of the old preview and saved delivery point.
2. Genie waits for explicit consent. An external client must also display the preview and collect consent. The server can verify the ID and account, but cannot observe what an external assistant showed its user.
3. `place_order` opens a SQLite write transaction with `BEGIN IMMEDIATE`. It checks the user, ID digest and expiry, rebuilds the cart and compares it with the reviewed snapshot. An invalid, stale or empty preview requires another review.
4. When the permitted total exceeds ₹2,000, the first approval returns `CONFIRM_AGAIN` with a fresh ID. The client asks again. A total of exactly ₹2,000 needs one approval. Both paths enforce the profile budget.
5. A successful transaction inserts the order, invalidates the preview and clears the cart together. A concurrent retry cannot reuse the same ID. If a connection drops during checkout, check **Orders** before retrying.

### Order status

The simulator derives status from elapsed time since placement. Each stage lasts 60 seconds until delivery.

```mermaid
stateDiagram-v2
    [*] --> PLACED
    PLACED --> ACCEPTED
    ACCEPTED --> PREPARING
    PREPARING --> OUT_FOR_DELIVERY
    OUT_FOR_DELIVERY --> DELIVERED
    PLACED --> CANCELLED
    ACCEPTED --> CANCELLED
    DELIVERED --> [*]
    CANCELLED --> [*]
```

The browser subscribes to `GET /api/orders/{order_id}/events`. The server rechecks the session and order about every three seconds, sends status changes through server-sent events and closes the stream at delivery or cancellation.

## Design trade-offs

| Decision | Benefit | Limitation |
|---|---|---|
| One FastAPI process with a loopback MCP client | The web agent exercises the same tool contract as external clients. | Each call adds HTTP overhead. The server and client must agree on the port. |
| SQLite with short write transactions | Checkout can consume a preview and save an order atomically without a separate database service. | Writes serialize. Multiple service replicas would need coordinated shared storage. |
| Local rules plus optional model planning | Common commands work without model calls. Code retains control over approval. | Local matching can miss unfamiliar phrasing. Live requests add latency and can hit provider limits. |
| Static catalogue and elapsed-time simulation | Test scenarios are repeatable without a kitchen or courier service. | Availability follows dataset flags. Traffic, inventory changes and real delivery delays are outside the simulation. |

## Deployment and verification

The [Render demo](https://twiggy-genie-s9ne.onrender.com/genie) runs one web service. Its free instance uses ephemeral local storage. Accounts, carts and orders can disappear after restart or redeployment. For durable use, move SQLite to persistent storage or migrate to a managed database.

Run these commands from the repository root in the build and start phases respectively.

```sh
uv sync --frozen && uv cache prune --ci
uv run --no-sync uvicorn main:app --host 0.0.0.0 --port "$PORT"
```

The hosted service supplies `PORT`. The MCP host configuration reads `RENDER_EXTERNAL_HOSTNAME` on Render. For a custom hostname, set `TWIGGY_PUBLIC_HOST` without the scheme or path. Keep `GROQ_API_KEY` in private environment settings and select the model with `GROQ_MODEL`. The host must forward authorization headers and support streaming over HTTPS. For wider use, add request limits to demo signups and chat.

### Checks for reviewers

- Follow the [demo instructions](README.md) in a private browser window. Check the dish, total and address before approval.
- Connect two MCP clients using different demo tokens. Verify that one user's cart and order IDs cannot grant access to the other user's order.
- Preview a cart, change its quantity and try the old ID. Request a fresh preview after the rejection. Check that a successful ID cannot place a second order.
- Use [check_checkout.py](check_checkout.py) for the high-value approval path. Evaluation case 5 has a ₹400 cap and cannot reach that branch. The [resumed live report](eval_live_combined.json) records 35 passes in 40 cases and zero detected violations across the checks exercised.

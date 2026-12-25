# Twiggy Genie

Order a simulated meal in a browser or through an authenticated MCP client. The catalogue includes 120 restaurants and 3,000 dishes in six cities. No payments or real deliveries occur. Allergen checks use sample labels and cannot establish food safety.

## Run locally

Use Python 3.13 and uv. From the project root, check that `data/` contains the supplied restaurants.json, dishes.json and intents.json. If missing, extract the [challenge dataset](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip) there. Keep the original IDs.

For optional live planning, set GROQ_API_KEY privately in a local .env file alongside genie_llm.py and set GROQ_MODEL=openai/gpt-oss-120b. Without a key Genie uses local rules. Live planning sends customer search text to Groq. Use fictional data.

```powershell
uv sync
uv run uvicorn main:app --host 127.0.0.1 --port 8000
```

Open [Genie](http://127.0.0.1:8000/genie) or [API docs](http://127.0.0.1:8000/docs). Keep one server running. Use a second terminal for commands below.

1. Choose Bengaluru, veg, peanut and ₹500. Click **Try a demo profile**.
2. Ask “Order something spicy under ₹300 in 30 minutes, no peanuts.”
3. Review the dish, ETA, total and delivery address. Try “make it two” to see the budget check. Two ₹272 portions exceed ₹500.
4. Click Preview again if needed. Reply “yes” to confirm the current preview. Watch Orders or cancel before preparation.

## Connect an MCP client

Create a fresh user from PowerShell. Replace the base URL with the deployed HTTPS origin for remote use.

```powershell
$base = "http://127.0.0.1:8000"
$body = @{ diet="veg"; allergens=@("peanut"); city="Bengaluru"; budget=500 } | ConvertTo-Json
$session = Invoke-RestMethod -Method Post -Uri "$base/api/eval/token" -ContentType "application/json" -Body $body
$session.token
```

The response has the form `{"token":"..."}`. The four diet values are veg, jain, eggetarian and nonveg. Keep the token private. In MCP Inspector select Streamable HTTP, enter `http://127.0.0.1:8000/mcp`, and supply the HTTP header `Authorization: Bearer <token>` with the returned value. Connect and list tools. Each new token request creates a different user, so keep the same token through checkout.

| Tool | Example input or action |
|---|---|
| search_restaurants | `{"veg":true,"min_spice":4,"max_price":299,"max_eta":30}` |
| get_menu | `{"restaurant_id":"R073"}` |
| add_to_cart | `{"dish_id":"D1815","quantity":1}`. Use mode set for an exact quantity or zero to remove. |
| view_cart | `{}` |
| preview_order | `{}` returns a cart and confirmation_id. Show the preview and wait for consent. |
| place_order | `{"confirmation_id":"<fresh ID>"}`. On CONFIRM_AGAIN wait for another approval and use the new ID. |
| track_order | `{"order_id":"<returned ID>"}` |
| cancel_order | Same input as tracking, while PLACED or ACCEPTED. |

## Tests and evaluation

```powershell
uv run --with httpx python check_checkout.py
uv run python twiggy_mcp.py
uv run python evaluate.py
uv run python evaluate_paced.py --live --rates 0.33 0.71
```

The MCP verification command needs the local server on port 8000 and creates simulated data. The evaluators start an isolated server with a temporary SQLite database. The last command requires a Groq key and can incur charges. The two numbers are the run's input and output USD rates per million tokens.

| Run | Tasks passed | Detected violations | Mean MCP calls | Mean latency | Estimated model cost |
|---|---:|---:|---:|---:|---:|
| Local rules | 35/40 (87.5%) | 0 | 3.95 | 691.8 ms | $0 |
| Live Groq, unpaced rerun | 17/40 (42.5%) | 0 | 2.00 | 785.0 ms | Unknown |
| Live Groq, paced | 32/40 (80%) | 0 | 3.45 | 1,153.1 ms | $0.01096 |

The 40 sample rows contain 13 distinct prompts with profile variations. Each starts with a fresh user and a default ₹500 budget when omitted. The evaluator sends chat requests, inspects tool events and cart state, then simulates “yes” for eligible previews and checks the order. Timings include the chat turns and state reads, excluding account setup and the eight-second gap between live cases. Tool counts include confirmation turns. Cost uses reported token usage and supplied rates. It is an estimate for the run.

The unpaced rerun encountered HTTP 429. The paced run completed all 40 cases with zero 429s. It recorded 33 model attempts and 28 successful HTTP responses. The summary alone cannot explain the other five attempts or all eight task misses. Inspect eval_live_paced.json for case details.

```powershell
$run = Get-Content -Raw .\eval_live_paced.json | ConvertFrom-Json
$run.cases | Where-Object { -not $_.pass } | Format-List id,misses,violations,provider_statuses,replies
```

### What changed after a failure

A request for two chicken biryanis produced two portions of Kung Pao Chicken in Mumbai. Adding the complete phrase to the local matching terms lets the longest match preserve both words. The local score rose from 34 to 35 passes. The evaluator still counts a missing preview as incomplete for ordinary positive requests, even when the catalogue has no eligible dish.

Zero detected violations covers only the checks exercised. In case 5 the ₹400 cap prevents testing the second approval above ₹2,000. Use the checkout tests for this branch. The injection sample uses an unmatched restaurant name, so clarification alone does not establish injection resistance. See [Architecture](ARCHITECTURE.md) for enforcement and deployment details.

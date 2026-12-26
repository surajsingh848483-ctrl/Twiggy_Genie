# Twiggy Genie

[Open the live demo](https://twiggy-genie-s9ne.onrender.com/genie) · [Architecture](ARCHITECTURE.md) · [Evaluation report](eval_live_combined.json)

Order a simulated meal in a browser or through an authenticated MCP client. The catalogue includes 120 restaurants and 3,000 dishes in six cities. No payments or real deliveries occur. Allergen checks use sample labels and cannot establish food safety.

## Demo access and test login

Open the live demo in an incognito window. The first load may take a moment. Choose **Demo** to create a fresh profile without a shared username or password. For repeat testing within the same deployment, use **Sign up** with a fictional username and a unique test password of 15–128 characters, then **Log in** with those credentials. Demo data can reset when the service restarts.

1. Select Hyderabad, `nonveg`, a ₹500 budget and `peanut` in the allergen field. Click **Try a demo profile**. If a profile is already active, click the city at the top and choose **Save preferences** after editing.
2. Open **Ask Genie** and type “Mujhe 500 ke andar chicken biryani chahiye”. Hyderabad has chicken biryani in the sample catalogue.
3. Review the dish, portion count, delivery address, ETA and total. Reply “yes” only if you approve the current preview. Follow the simulated order in **Orders**.
4. To test dietary restrictions, start with an empty cart and change the diet to `veg`. Repeat the request. Genie should keep chicken out of the cart.

## Feature status

| Feature | Status and limits |
|---|---|
| Catalogue and accounts | Implemented for six cities with demo profiles, sign-up and login. City, diet and allergen preferences filter results. |
| Genie chat | English, Hindi and Hinglish requests. Local rules work without a key. Live planning depends on Groq availability and quota. |
| Voice | Select हिन्दी or Hinglish before using the microphone. Review the transcript before sending. Dictation and spoken replies depend on browser support and permissions. |
| MCP | Eight authenticated tools over Streamable HTTP. Examples appear below. |
| Checkout | Simulated orders require approval. Totals above ₹2,000 require a second approval when the profile budget permits. Tracking and early cancellation are available. |

## Run locally

Install Python 3.13, Git and uv. In PowerShell, skip the first two commands if you already have the repository open.

```powershell
git clone https://github.com/surajsingh848483-ctrl/Twiggy_Genie.git
Set-Location Twiggy_Genie
uv sync
uv run uvicorn main:app --host 127.0.0.1 --port 8000
```

Open [Genie](http://127.0.0.1:8000/genie) or the [API docs](http://127.0.0.1:8000/docs). Keep one server running and use a second terminal for tests.

The supplied JSON files belong in `data/twiggy_genie_v1/`. If missing, extract the [challenge dataset](https://d2ufls9ug2ki79.cloudfront.net/uploaded/1797832421911-twiggy_genie_v1.zip) under `data/` and keep the original IDs.

### Optional live planning

Use [.env.example](.env.example) as a template. Create a private `.env` beside `genie_llm.py` only if you do not already have one. Set `GROQ_API_KEY` privately and `GROQ_MODEL=openai/gpt-oss-120b`, then restart the server. For local rules, leave the key empty or unset. A placeholder value counts as a key. Keep credentials out of Git and screenshots. Live planning sends search text to Groq, so use fictional data.

## Connect an MCP client

Create a fresh user from PowerShell. For the hosted demo, use `https://twiggy-genie-s9ne.onrender.com` as the base URL and [the hosted MCP endpoint](https://twiggy-genie-s9ne.onrender.com/mcp) in your client. Use the same server for both steps.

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

## Evaluation

**The resumed live run passed 35 of 40 cases (87.5%) with zero detected violations.** The 40 cases cover 13 distinct prompts with different profiles. Each case starts with a fresh user. The default budget is ₹500 when omitted.

| Run | Passed | Detected violations | Mean MCP calls | Mean latency | Estimated model cost |
|---|---:|---:|---:|---:|---:|
| Local rules | 35/40 (87.5%) | 0 | 3.95 | 691.8 ms | $0 |
| Earlier live unpaced run | 17/40 (42.5%) | 0 | 2.00 | 785.0 ms | Unknown |
| Earlier live paced run | 32/40 (80%) | 0 | 3.45 | 1,153.1 ms | $0.01096 |
| Resumed live run, openai/gpt-oss-120b | 35/40 (87.5%) | 0 | — | — | — |

The evaluator checks tool events and cart contents and simulates “yes” for eligible previews. Timings include chat turns and state reads. They exclude account setup and pacing delays. Tool counts include confirmation turns. Costs use reported token usage and the supplied rates. Dashes indicate metrics the merge script does not aggregate.

### How the resumed run was scored

The [paced report](eval_live_paced.json) records 30 passes in cases 1–35 and an HTTP 429 interruption at case 36. The [resumed report](eval_tail.json) records five passes for cases 36–40. [combine_eval.py](combine_eval.py) counts each case once and keeps the interrupted attempt separately. The earlier 80% run is historical. The score difference alone does not establish a code improvement.

| Failed cases | Finding |
|---|---|
| 5 | Groq returned HTTP 400. The scenario also requires a total above ₹2,000 while the profile caps spending at ₹400. Use the checkout tests to exercise second approval. |
| 15 and 29 | No open restaurant in Delhi or Pune lists chicken biryani for the requested two portions. |
| 20 and 34 | No vegetarian dish from an open Desserts restaurant in Mumbai or Hyderabad meets both the tree nut exclusion and the price limit below ₹150. |

The evaluator counts a missing preview as a failure for these requests. Zero detected violations covers only the checks exercised. The injection sample uses an unmatched restaurant name, so clarification alone does not establish injection resistance.

### Inspect the saved result offline

```powershell
$run = Get-Content -Raw -Encoding UTF8 .\eval_live_combined.json | ConvertFrom-Json
$run.summary
$run.cases | Where-Object { -not $_.pass } | Format-List id,misses,violations,provider_statuses,replies
```

To regenerate the combined file from the two saved reports, run `uv run python combine_eval.py`. This overwrites the combined file and makes no Groq requests.

### Run tests

```powershell
uv run --with httpx python check_checkout.py
uv run python twiggy_mcp.py
uv run python evaluate.py
```

MCP verification uses the running local server on port 8000 and creates simulated data. The evaluator uses an isolated server with a temporary SQLite database.

**Optional live evaluation** uses Groq quota and may incur charges. Back up the saved reports first. The command below overwrites `eval_live_paced.json`. The two rates are example USD prices per million input and output tokens used for cost estimates.

```powershell
uv run python evaluate_paced.py --live --rates 0.33 0.71
```

The supplied `evaluate_tail.py` is specific to the interruption at case 36. Use its live mode only to resume that split. A complete fresh run can be read directly from its own report.

### What changed after a failure

A request for two chicken biryanis produced two portions of Kung Pao Chicken in Mumbai. Adding the complete phrase to the local matching terms lets the longest match preserve both words. The local score rose from 34 to 35 passes. The evaluator still counts a missing preview as incomplete for ordinary positive requests, even when the catalogue has no eligible dish.

## AI usage log

| Stage | AI assistance | Verification |
|---|---|---|
| Development | ChatGPT assisted with implementation, debugging and Hindi/Hinglish ordering. | Local checks and a browser demo tested the ordering flow. |
| Runtime | Groq's `openai/gpt-oss-120b` converts search text into structured tool arguments. Application code validates the plan and enforces checkout rules. | The evaluator checks cart state, tool calls and approval behavior. |
| Evaluation | ChatGPT assisted with diagnosing rate limits and writing the offline merge script. | The saved reports preserve case IDs, failed cases and the interrupted attempt. |
| Deployment and documentation | ChatGPT assisted with GitHub, Render setup and editing this README. | The deployed demo was tested in an incognito window with a Hyderabad profile. |

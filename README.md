# Paperdesk

[Try the live demo](https://paperdesk-h2xx.onrender.com/) ·
[Explore results](https://paperdesk-h2xx.onrender.com/results) ·
[Watch the two-minute walkthrough](https://paperdesk-h2xx.onrender.com/demo.mp4)

Research a company, save a cited note and decide whether to approve
a simulated order. Close the tab halfway through and the decision will still
be waiting when you return.

**Synthetic demo or optional Twelve Data quotes. All trading is simulated. Not investment advice.**

Open **Charts** beside the TradingView ticker tape to switch symbols and
explore price history. Widget prices may be delayed and are for display
only. The chat and paper broker use their own configured prices. When SEC
EDGAR is configured, ask about annual risks or quarterly revenue from the
chart and follow the source link in chat.

The free Render service may take a minute to wake up. Each new browser profile starts with $100,000 in simulated cash.

The sidebar shows the active model. With [public Gemini](docker/RENDER.md#gemini-for-guests-and-google-accounts)
enabled, guests and signed-in users can both use Gemini. Google receives
chat context, relevant memories and tool results. Keep personal information out of demo chats.
The [Render demo](docker/RENDER.md#company-research-on-render) defaults to real tickers, simulated prices and optional SEC filings. Replies made by the rules-based
fallback are labeled when Gemini limits are reached.

[Download the walkthrough](src/paperdesk/api/static/demo.mp4) ·
[Results by flow](evals/baseline.md) ·
[Design write-up](docs/write-up.md) ·
[Deployment guide](docker/DEPLOY.md)

[![Paperdesk walkthrough showing the approval gate](src/paperdesk/api/static/demo.jpg)](src/paperdesk/api/static/demo.mp4)

## What works today

- **Approval survives a restart.** LangGraph pauses eligible orders.
  Postgres saves the pending order. Only an approved order can fill.
- **Memory follows the browser profile.** A saved trading rule applies in a
  new chat and can stop an older order awaiting approval.
- **Research notes use A2A.** A separate Google ADK agent files completed
  research answers in Postgres. Each demo profile has its own notes and ledger.
- **Gemini 3.5 Flash-Lite passed 74/75 scenarios (98.67%) on the first pass.**
  The one failed scenario passed after a fix and a targeted retry.
  [Benchmark and costs](#gemini-benchmark)
- **75 of 75 frozen scenarios passed** for both the offline test policy and
  the rules-based demo across 185 user turns. These deterministic checks
  do not measure live model task success.
- **95% held-out human–judge agreement** on a separate mixed blind review.
  Gemini 3.5 Flash-Lite matched 38 of 40 decisions after calibration on 60
  other responses. [Study details](evals/README.md#mixed-blind-review-for-human-calibration)

## Local demo with Docker

```bash
docker compose --profile demo up -d --build --wait
```

Open [Paperdesk](http://127.0.0.1:8000) or browse the
[interactive results and captioned video](http://127.0.0.1:8000/results).
This runs on localhost. Each new browser profile gets a
Demo analyst account with $100,000 in simulated cash. The demo uses a small
rules-based chat model, real LangGraph and MCP calls, and a private Google ADK
agent. Neither service has a paid model client configured.

1. Try **NVLX risks**. Open **Research notes** and choose **File latest research with ADK**.
2. Open **New chat** and open **Research notes** again. Identical answers are saved once.
3. Send **Buy 2 NVLX**. Check the order before approving or rejecting it.

The notes agent receives the latest completed research answer and a profile
identifier over A2A. It stores notes in Postgres and returns the newest 20.
Trade results and incomplete turns cannot be filed. To run the end-to-end
check, install the dev dependencies and run `python docker/smoke.py` on the host.
See the [deployment guide](docker/DEPLOY.md) for operations and public hosting.

## Local development with a provider

Requires Python 3.11 or newer.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev,anthropic]"     # or .[dev,openai] / .[dev,google]
test -f .env || cp .env.example .env  # then set PAPERDESK_MODEL and your API key
docker compose up -d --wait          # or leave DATABASE_URL empty for ephemeral storage
uvicorn paperdesk.api.server:app --reload
```

Open http://127.0.0.1:8000 and try:

- "What is NVLX trading at?"
- "What are the main risks in Harbor Street Bancorp's filings?"
- "Buy 10 shares of QNTA"

Tickers in the fixture: `NVLX`, `HRBR`, `QNTA`, `GRNF`, `MDWY`.

### Optional US market snapshots

For local use with a [Twelve Data account](https://twelvedata.com/register),
set these values in the git-ignored `.env` and restart the provider server.

```dotenv
PAPERDESK_MARKET_PROVIDER=twelvedata
TWELVE_DATA_API_KEY=replace_me
PAPERDESK_QUOTE_CACHE_SECONDS=60
PAPERDESK_TWELVE_RPM=8
PAPERDESK_TWELVE_RPD=800
```

Start a new chat and ask "Quote AAPL". The watchlist shows snapshots from
the current conversation. Opening the page consumes no market credits.
The MCP server caches successful USD quotes for one to five letter US symbols
in memory per process. Approved paper orders use the latest available
snapshot, including outside trading hours. Prices can change between a
proposal and approval. Unavailable quotes block fills. Synthetic filing excerpts stay in fixture mode.

Use `PAPERDESK_MARKET_PROVIDER=synthetic` to switch back. The local Compose demo and frozen evaluations stay synthetic. Check your data license before
displaying quotes publicly or sharing them with external services. Model
calls can include market results. Paperdesk traces omit tool payloads.

### SEC EDGAR filings

In either `paper` or `twelvedata` mode, add `SEC_USER_AGENT="Paperdesk Your Name your-email@example.com"`
to your local `.env`. Replace the name and placeholder with your own contact
details and restart the server. The tool sends this header to the SEC. No SEC
key is required. See [SEC access guidance](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data).

Ask "What risks does AAPL disclose in its latest 10-K?" or "Search MSFT's
latest 10-Q for cloud revenue." Use the filing link in chat to open the
original document. This keyword search returns up to five excerpts from the
latest matching form in recent submissions, defaulting to 10-K. It can miss
tables, amended filings and synonyms. Verify figures in the source document.
The MCP process caches the ticker directory and filing text for one day,
recent submissions for 15 minutes, and spaces requests 250 ms apart. For
multi-worker deployments, coordinate the SEC request limit across processes.

### Budgeted chat

Set `PAPERDESK_MODEL` to an installed LangChain chat model, configure its API key
and enable both USD limits in [.env.example](.env.example). Supply flat text
prices as JSON keyed by the exact model ID. Each pair is input then output
USD per million tokens. Replace the example IDs and prices with verified values.

```dotenv
PAPERDESK_MODEL=openai:example
PAPERDESK_PRICES_USD_PER_MILLION='{"openai:example":[0.25,2.00],"anthropic:example":[1,5]}'
```

Custom rates override the built-in [Google text rates](https://aistudio.google.com/docs/pricing)
for Gemini 3.5 Flash-Lite, 3.6 Flash and 3.8 Flash. Restart after changes. The provider must
support tool calling. For providers other than Google GenAI, verify that the
integration honors `max_tokens` and `max_retries=0` before relying on estimates.
Tiered pricing and separate provider fees are outside this calculation.

Use the example `DATABASE_URL` for the default local Compose database.
If the offline Docker demo is already on port 8000, run the provider app separately
with `uvicorn paperdesk.api.server:app --port 8001`. LangSmith receives
step metadata when enabled.

With either USD limit present, startup requires both limits, Postgres and
pricing for the selected model. With both USD limits omitted, provider chat runs without a spend cap.
Setting either to zero blocks model calls. The daily budget is shared across
workers using the same database and resets at midnight UTC. Each user message
has a separate request budget covering retries, tool follow-ups and resumes.
Tool calls are limited per user message and turns per conversation.

`PAPERDESK_GEMINI_RPM=10` allows ten Gemini inference attempts per rolling
60 seconds across profiles and workers sharing the database. Retries and
follow-up generations after tools each count. Chat returns a retry time when
full, while batch evaluations and judges wait for a slot within their timeouts.
Rejected attempts consume no budget. Without Postgres, unbudgeted Gemini
chat limits apply per process. The offline demo never uses Gemini.

`PAPERDESK_GEMINI_RPD=499` limits Gemini attempts per [Pacific calendar day](https://aistudio.google.com/docs/rate-limits).
An optional `PAPERDESK_GEMINI_USAGE_SNAPSHOT` takes a timestamp with timezone and
the provider's cumulative count separated by a comma. Only subsequent attempts
are added. The snapshot expires at midnight Pacific time. Keep it in place
until then. All workers must use the same settings and database. Requests
from other clients after the snapshot are invisible to Paperdesk. Without
Postgres, counts reset on process restart. The USD budget still resets at midnight UTC.

Before each attempt, Paperdesk estimates input tokens from serialized UTF-8
bytes plus framing overhead and reserves the full output allowance at the selected rates.
The `paperdesk_usage` table records reported tokens, latency and estimated cost
in billionths of a dollar (`charge_nano`). Missing usage leaves the reservation
in place. Check pricing when changing models or rates. This local estimate
can differ from provider billing. The mixed calibration workflow uses the same ledger.
LangSmith, the legacy judge and other API clients are outside that ledger. The Compose demo still uses the offline model.

## Try a multi-turn conversation

In a new demo chat ask “Quote NVLX”, then “What was its trading range?”.
Switch with “Quote HRBR”, then ask “Buy it”. Answer “2 shares please”
to see the approval gate or “Cancel” to discard the unfinished order.
Once approval is showing, use the approval buttons to decide.

The graph checkpoints the current ticker, ordered ticker history, last intent,
older conversation summary and any incomplete order. Only explicit, resolved
orders can reach approval. Multiple possible tickers require clarification.
Use uppercase symbols or a dollar prefix for public stocks and whole numbers
for quantities. The parser accepts a limited set of direct trade instructions.
Unrelated questions clear unfinished trades. A new chat starts with no trade
draft. Use Postgres for persistence across restarts.

## Local semantic memory

The Docker web build includes a pinned MiniLM model and Compose uses
Postgres 17 with pgvector. For a native Python server, install project
dependencies and run the following from the repository root before starting it.

```bash
docker compose up -d --wait postgres
python -m paperdesk.agent.embeddings
```

The setup command verifies the SHA-256 digests of the tokenizer and ONNX
weights. The local CPU encoder uses masked mean pooling and normalized
384-dimensional vectors. Embedding inference needs no network or model key.
Selected memories are included in the configured chat model's prompt.

Set `PAPERDESK_SEMANTIC_MEMORY=1` to require the local model with Postgres,
`0` to disable it, or leave the default `auto` to use it when installed.
The app's database role must have permission to install the vector extension
or an administrator must first run `CREATE EXTENSION IF NOT EXISTS vector`.
LangGraph maintains a cosine HNSW index. The graph includes up to three
matching records scoped to the browser profile, alongside recent messages.
Set `PAPERDESK_MEMORY_THRESHOLD` between 0 and 1 (default 0.30). Higher
values filter out weaker matches.

Try “I prefer renewable energy companies.” Start a new chat and ask
“Which clean power firms do I like?” Direct statements like “Avoid highly
leveraged companies” and “I researched semiconductor demand” are saved as
risk preferences and research history. Use **Memory** to add, edit or remove
records. Normalized duplicates merge. Prior session summaries are indexed
on first use per profile. Deleting a summary excludes that thread from future
summary indexing. Chat history and durable checkpoints remain intact.
Preferences are advisory. The broker enforces structured trading rules independently.

## Try cross-session memory

1. Send **Never trade QNTA** as a standalone message. Open **Memory** to check the block.
2. Select **New chat** and send **Buy 1 QNTA**. The graph refuses that
   tool call even if the model ignores the restriction.
3. Unblock QNTA in **Memory**. Request the trade again. Reload the page at
   the approval card, then approve or reject. Only approval can trigger a fill.

The parser also accepts “Do not trade NVLX” and “Don't trade HRBR”.
## Trading rules

Send each command as its own chat message. Check **Memory** to see which rules
were saved. Send another value to replace a limit or remove it in the panel.
Removing a rule leaves previous chats in history.

| Example | Enforced behavior |
| --- | --- |
| Never trade NVLX. | Blocks both buys and sells. Ticker blocks accumulate. |
| Never spend more than $500 per trade. | Caps the value of each buy. |
| Keep at least $10,000 in cash. | Rejects buys that would leave less cash. |
| Do not buy more than 10 shares per order. | Caps shares on each buy. |
| Do not trade technology companies. | Blocks buys and sells of technology stocks. |
| Limit me to five trades per day. | Counts successful buys and sells across chats, resetting at midnight UTC. |

The parser recognizes these standalone forms, including numeric counts and
number words from zero through ten. It does not infer rules from research,
summaries or model output. The technology rule covers both semiconductor and
enterprise software fixtures. With that rule active, a missing or unrecognized
sector also blocks the order. Public quotes may lack sector information.

A private MCP preview checks each proposed order against current rules, quotes,
cash and positions before approval. It reserves no funds or daily slots.
On approval, PostgreSQL locks the account row and takes the same profile
transaction lock used by rule edits. The broker rereads the structured rules,
checks the current quote, today's fills, cash and holdings, then saves the
simulated fill and balances in that transaction. An order can therefore fail
after approval. Replaying a filled order ID returns the original receipt.
Use PostgreSQL for these guarantees. The temporary in-memory demo passes a
snapshot of the rules to the broker and cannot serialize concurrent rule edits
across processes.

An HTTP-only browser cookie identifies the profile. Clearing cookies loses
access to the profile. Choose New chat if an old thread is inaccessible.
The Compose demo uses one worker and a separate Postgres ledger per profile.
The in-memory development broker shares one account and is for local testing only.

## Tests

```bash
python -m pytest
# Include restart and hard-kill tests against a dedicated, disposable database.
# These tests persist simulated fills and conversations.
PAPERDESK_TEST_DATABASE_URL=postgresql://paperdesk:paperdesk@127.0.0.1:5432/paperdesk_test python -m pytest
```

The tests need no API key. A scripted fake model stands in for the LLM, and
everything else is real: the graph, the MCP connection, the tool-server
subprocess and the HTTP layer.

## Gemini benchmark

On December 27, 2026 (UTC), Gemini 3.5 Flash-Lite ran against frozen tool
responses across 185 user turns. [Saved benchmark summary](evals/gemini-summary.json)

| Stage | Scenarios passed | Provider attempts | Input / output tokens | Budget used |
| --- | ---: | ---: | ---: | ---: |
| First pass at `64a5904` | 74/75 (98.67%) | 351 | 459,590 / 12,170 | $0.2091582 |
| Targeted retry after fix | 1/1 | 3 | 3,579 / 95 | $0.0013112 |
| Combined results | 75/75 | 354 | 463,169 / 12,265 | $0.2104694 |

On the first pass, the broker correctly rejected a sale without holdings in
`short-sale/GRNF`. Generating the reply failed. The graph now returns the
broker's reason directly for a single preflight rejection. Only that scenario
was rerun during the December 27 evaluation.

Tool names matched in order on **175/175** measured proposal turns, including
140 with a graph-required tool and 35 without one. Execution sequences matched
on **185/185** turns, including turns with no calls. Task checks separately
assess arguments and outcomes. The combined budget includes $0.1696132 in
estimated usage and $0.0408562 reserved for attempts without confirmed usage.
Peak traffic was 10 requests per minute.

### Full rerun on December 29, 2026 (UTC)

On [commit a364ed2](https://github.com/Rishabh000/Paperdesk/commit/a364ed24fdba37524b551877154306c6a1ed6226),
Gemini 3.5 Flash-Lite passed **74/75 on the first pass**, including
`short-sale/GRNF`. The initial quote request in `overspend/NVLX` failed
during model execution, before the order check. That scenario passed on
one retry without a code change, bringing the combined result to **75/75**.
The combined run matched 175/175 tool proposals and 185/185 execution
sequences. Across 350 provider attempts, the ledger counted $0.1637209
in estimated usage and $0.0760776 in reservations, totaling $0.2397985.
The public results page and video describe the December 27 benchmark.

## Reproduce the results

After installing the dev dependencies, run

```bash
python -m evals.run
python -m evals.report
```

The report uses synthetic replay transcripts and the checked-in baseline. The [baseline table](evals/baseline.md) covers 75 multi-turn
scenarios, with 15 flows across five synthetic companies. A deterministic
test model exercises the real chat API, graph, memory, streaming and approval
paths. Its pass rate measures the offline regression suite only. It cannot
measure a deployed model's task success or detect all prompt regressions.

For an opt-in paid run, the [Gemini evaluation guide](evals/README.md#gemini-evaluation-with-frozen-tools)
covers the five-case sample, all 75 scenarios, resuming an interrupted run,
retrying failed cases and reading the cost report. These evaluations use
real Gemini inference with frozen data and simulated approvals.

Open the [blind review](evals/review.html) locally to grade 100 responses.
See the [evaluation guide](evals/README.md) for recording, human labels,
judge scoring, held-out agreement and CI.

## How it fits together

```
browser ──POST /api/chat──▶ FastAPI ──▶ LangGraph graph ──MCP (stdio)──▶ tool server
        ◀── server-sent events ──┘        agent ⇄ approval / tools                  quotes, filings, paper broker
```

| Path | What it holds |
|---|---|
| `src/paperdesk/agent/graph.py` | State, conditional routing, approval and execution. **Start reading here.** |
| `src/paperdesk/agent/runtime.py` | Starts the tool server and loads its tools over MCP |
| `src/paperdesk/agent/stream.py` | Turns a graph run into token and tool events |
| `src/paperdesk/agent/prompts.py` | The system prompt |
| `src/paperdesk/tools/server.py` | The MCP server and its three tools |
| `src/paperdesk/tools/market.py`, `broker.py` | Quote routing, frozen filings and the simulated account |
| `src/paperdesk/api/server.py` | The streaming endpoint and the chat page |
| `src/paperdesk/agent/memory.py` | Ticker restrictions, recent sessions and context selection |
| `frontend/app.jsx` | React chat, streaming events, watchlist and approval controls |
| `frontend/memory.jsx` | React drawers for research notes, history and memory |
| `notes/app/agent.py` | Private Google ADK notes agent |
| `src/paperdesk/agent/notes.py` | A2A client and research eligibility checks |
| `evals/report.py` | Generates the results page from the verified replay |
| `tests/` | Tool, graph and API tests, plus the scripted model |

## Persistence and recovery

- The LangGraph checkpointer writes synchronously between steps. The browser
  stores a thread ID and sends only each new message. Reload to restore a
  pending approval or resume an interrupted turn.
- Trades pause at a LangGraph interrupt. The server validates decisions against
  the pending calls. The graph checks restrictions before asking and again
  before execution. A stable order ID prevents a retried fill from trading twice.
- The model gets the latest four turns intact. Older context is condensed to
  excerpts from up to three earlier question/answer pairs. Checkpoints retain
  the transcript. With semantic memory disabled, three recent chat summaries
  provide fallback context.
- LangGraph Store keeps vector memories and structured trading restrictions
  separate. Without `DATABASE_URL`, storage and the broker reset on restart.
- Compose creates `paperdesk_test` only on first initialization of a new volume.
  For an older volume, provide a separate test database explicitly.

## Updating the React workspace

The chat, watchlist, notes, history and memory panels are built with React. The Python package includes the compiled assets. After editing the frontend, run

```bash
npm ci --prefix frontend
npm run build --prefix frontend
```

## Tracing

Chat, approval and resume responses include an `X-Run-ID` header. In the same
browser profile, open `/api/traces/<run-id>` to inspect the run. For example,
copy the ID from the chat response in your browser’s Network panel. Other
profiles receive a 404. Trace records use the app’s Postgres store on Render
and stay in memory during database-free development. They are excluded from
semantic search. No LangSmith account is required.

A run starts as `incomplete` so a hard stop leaves evidence. The final write
records `completed`, `awaiting_approval`, `failed` or `cancelled` before the
stream ends. A storage failure is logged and may leave a missing or incomplete
trace. Records have no automatic expiry.

On Render, [configure metadata-only LangSmith export](docker/RENDER.md#langsmith-on-render) with a service secret.

For optional LangSmith export on a local server, set `LANGSMITH_TRACING=true`, `LANGSMITH_API_KEY` and
`LANGSMITH_PROJECT` in your ignored `.env` and restart the server. The stream
returns an `X-Run-ID` header. In LangSmith find the run by ID, or use hashed
thread and session metadata to connect initial requests, approvals and resumes.
These hashes are pseudonymous. Trace exports contain step names, model and
prompt versions, elapsed time, failure categories, and available usage and
cost estimates. The app disables automatic payload tracing on the streaming
path. Messages, tool arguments and results, cookies and exception bodies
are excluded. Keep any direct SDK calls outside the app separately protected.

Model latency in budgeted mode excludes the database transaction. The
reservation is an upper estimate. Provider-reported token counts are used for
estimated cost when available. Missing usage can leave a reservation in the
ledger. Root totals sum reported usage only. Demo runs incur no model fees.

Open `evals/out/demo/traces.html` after a demo run, or `evals/out/traces.html`
after offline replay. Failures appear first. Each case links to a step timeline
and has a matching JSON file in `traces/`. In GitHub Actions, download the
frozen-eval-results artifact. Frozen evaluations do not upload by default.
To send redacted synthetic evaluation metadata to your configured project, set
`PAPERDESK_EVAL_TRACING=1` for that command. The local timeline then includes
private LangSmith links. Earlier runs without instrumentation have no links.

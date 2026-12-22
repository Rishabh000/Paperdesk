# Paperdesk

Research a fictional company, save a cited note and decide whether to approve
a simulated order. Close the tab halfway through and the decision will still
be waiting when you return.

**Synthetic data only. No real orders. Not investment advice.**

[Two-minute walkthrough](src/paperdesk/api/static/demo.mp4) ·
[Results by flow](evals/baseline.md) ·
[Design write-up](docs/write-up.md) ·
[Deployment guide](docker/DEPLOY.md)

[![Paperdesk walkthrough showing the approval gate](src/paperdesk/api/static/demo.jpg)](src/paperdesk/api/static/demo.mp4)

## What works today

- **Approval survives a restart.** LangGraph pauses every proposed trade.
  Postgres saves the pending order. The broker runs only after approval.
- **Memory follows the browser profile.** A saved ticker block applies in a
  new chat and can stop an older order awaiting approval.
- **Research notes use A2A.** A separate Google ADK agent files completed
  research answers in Postgres. Each demo profile has its own notes and ledger.
- **75 of 75 offline scenarios passed** across 185 user turns. These are
  deterministic regression checks. Live model task success and human–judge
  agreement remain unmeasured.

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
cp .env.example .env                  # then set PAPERDESK_MODEL and your API key
docker compose up -d --wait          # or leave DATABASE_URL empty for ephemeral storage
uvicorn paperdesk.api.server:app --reload
```

Open http://127.0.0.1:8000 and try:

- "What is NVLX trading at?"
- "What are the main risks in Harbor Street Bancorp's filings?"
- "Buy 10 shares of QNTA"

Tickers in the fixture: `NVLX`, `HRBR`, `QNTA`, `GRNF`, `MDWY`.

## Try cross-session memory

1. Send **Never trade QNTA** as a standalone message. Open **Memory** to check the block.
2. Select **New chat** and send **Buy 1 QNTA**. The graph refuses that
   tool call even if the model ignores the restriction.
3. Unblock QNTA in **Memory**. Request the trade again. Reload the page at
   the approval card, then approve or reject. Only approval can trigger a fill.

The parser also accepts “Do not trade NVLX” and “Don't trade HRBR”.
Only explicit ticker blocks are enforced. Other preferences in chat may appear
in summaries but have no enforcement guarantee. Removing a block leaves old
messages in history. Chat history shows the ten most recently completed chats.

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
| `src/paperdesk/tools/market.py`, `broker.py` | Tool logic: fixture lookups and the simulated account |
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
  excerpts from up to three earlier question/answer pairs. Up to three recent
  sessions contribute similar summaries. Checkpoints retain the transcript.
- LangGraph Store keeps summaries and ticker blocks separate from checkpoints.
  Retrieval uses recency and exact ticker matching. It needs no embedding key
  or vector index. Without `DATABASE_URL`, storage and the broker reset on restart.
- Compose creates `paperdesk_test` only on first initialization of a new volume.
  For an older volume, provide a separate test database explicitly.

## Updating the React workspace

The chat, watchlist, notes, history and memory panels are built with React. The Python package includes the compiled assets. After editing the frontend, run

```bash
npm ci --prefix frontend
npm run build --prefix frontend
```

## Tracing

Set `LANGSMITH_TRACING=true` and `LANGSMITH_API_KEY` in `.env`. Every run is
then traced in LangSmith with no code changes.

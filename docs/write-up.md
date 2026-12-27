# What happens when a trading agent hears “no”?

A user types **Buy 2 NVLX**, then closes the tab before making a decision.
When they come back, should the app submit the order, forget it, or ask again?

Paperdesk restores the unanswered question. The user sees the same ticker,
side and quantity, with the same two choices. The simulated cash balance
hasn't changed. That small interaction shaped three parts of the design.

## A decision that survives a restart

The model proposes a tool call. A conditional edge in the
[LangGraph graph](../src/paperdesk/agent/graph.py) routes trades through
an interrupt. Postgres saves the thread, so the process can exit while
the user decides. The API checks that the submitted decisions cover the
pending calls. Rejection becomes a tool result and the broker never sees
the order. An approved call carries a stable order ID so a retry can find
the original fill.

There is a second decision to account for. While the order waits, the same
user might open a new chat and type **Never trade NVLX**. Paperdesk checks
the saved restriction again before execution. Even an approval on the
older tab cannot override that block.

## Research can travel separately

A quote or filing answer can become a note. The server reads the latest
completed research turn and sends the answer and browser profile identifier
over A2A to a private Google ADK agent. The agent files the text in Postgres
and deduplicates identical answers for that profile. It has no trading tool.
The [Docker smoke test](../docker/smoke.py) checks that a second browser
profile sees neither the note nor the first profile's change in cash.

## What survives a long conversation

Paperdesk keeps the active ticker, earlier tickers and incomplete order details
in checkpointed state. If someone asks to buy shares without specifying how
many, the graph asks for the missing quantity before it requests approval.
Summarizing older messages leaves those fields intact.

A separate retrieval path uses pgvector to find relevant preferences and
research within one profile. A preference can help the agent answer a
question. A trading limit lives in a structured record and the broker checks
it again in the same transaction as the simulated fill. A missed similarity
match cannot remove a restriction.

## What the benchmark caught

One early replay failed on the fifth turn of all five long conversations.
The original ticker had moved into a summary. The test model was reading
only recent user messages, so it lost the symbol. Teaching the test model
to read the summary fixed those cases. A useful failure can be in the
measurement code itself.

The [offline baseline](../evals/baseline.md) now passes 75 scenarios across
185 user turns. It uses 15 patterns, five fictional tickers and frozen tool
responses. This gives us repeatable checks on dispatch, memory, approvals
and recovery from bad inputs. The rules-based demo passed all 75 as well.

[Gemini 3.5 Flash-Lite](../evals/gemini-summary.json) passed **74 of 75**
on its first run against those same recordings. Tool names matched the
expected order on all 175 measured proposal turns. The graph required a
specific tool on 140 of those turns, leaving 35 unrestricted. All 185
execution sequences matched, including turns where no tool should run.

How can every sequence match and a scenario still fail? A user tried to sell
one GRNF share while holding none. The broker rejected the sale correctly.
The graph then asked the model to explain the decision and response generation
failed. Paperdesk now returns the broker’s reason directly for a single
preflight rejection. **Only that case was rerun**, and it passed. The
[results dashboard](http://127.0.0.1:8000/results#gemini) separates the first
pass from the combined 75/75 result.

## How well did the judge agree with a person?

One reviewer labeled 100 answers blind. We chose a threshold of 50 out of
100 using 60 labels, then scored the other 40 once. The Gemini judge
[agreed on 38 of 40](../evals/calibration-summary.json) and accepted two
answers the reviewer failed. Those 40 answers included 28 demo responses,
10 deliberately constructed errors and two Gemini responses. The 95%
agreement describes that mix. It gives us limited evidence about grading
new Gemini answers.

[Run the demo](../README.md#local-demo-with-docker) · [Watch the walkthrough](../src/paperdesk/api/static/demo.mp4)

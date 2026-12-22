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

## What 75 passes tell us

One early replay failed on the fifth turn of all five long conversations.
The original ticker had moved into a summary. The test model was reading
only recent user messages, so it lost the symbol. Teaching the test model
to read the summary fixed those cases. A useful failure can be in the
measurement code itself.

The [offline baseline](../evals/baseline.md) now passes 75 scenarios across
185 user turns. It uses 15 patterns, five fictional tickers and frozen tool
responses. This gives us repeatable checks on dispatch, memory, approvals
and recovery from bad inputs. It leaves an open question about how often a
live language model would choose the right action. The human review set
is ready, but judge agreement has yet to be measured.

[Run the demo](../README.md#local-demo-with-docker) · [Watch the walkthrough](../src/paperdesk/api/static/demo.mp4)

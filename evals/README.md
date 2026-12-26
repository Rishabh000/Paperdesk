# Paperdesk evaluation guide

Run commands from the repository root with the dev dependencies installed.
The default workflow needs no API key, Docker or running web server.

```bash
python -m evals.run
python -m evals.review prepare
python -m evals.report
```

`python -m evals.run --mode offline` is equivalent to the default command.
Use `python -m evals.run --mode demo` to test the actual demo model with
the same checks and frozen tool data. Demo results go to `evals/out/demo/`
and never replace the offline baseline or review transcripts. Both modes
exit with a nonzero status on scenario failures and neither calls Gemini.

The report command generates the unauthenticated `/results` page from the
matching baseline and synthetic replay transcripts. It embeds only the
conversation, decisions, expected checks and baseline outcomes. It reads
no user sessions. CI checks the generated file for drift.

## Tool selection accuracy

Every run writes `tool-accuracy.md` and `tool-accuracy.json` next to
`results.json`. Gemini updates them at each checkpoint. Rebuild a report
from a versioned run and its local traces without calling a provider.

```bash
python -m evals.tool_accuracy evals/out/demo
python -m evals.tool_accuracy evals/out/gemini/REPLACE_WITH_TIMESTAMP
```

Each user turn gets one exact sequence comparison for each metric. Extra,
missing, repeated and out-of-order names fail. Approval and resume events
belong to the original turn. A scenario stops at its first failure, so
unattempted turns do not enter the denominator.

- **Proposals** compare model tool names before argument validation with
  the expected sequence. A resolved order proposes a paper trade even when
  the graph later blocks it or the user declines. Reports separate turns
  with and without a required tool. Graph-only confirmations and clarifications
  have no model decision. Old traces without proposal names are unscored.
- **Execution** compares actual agent tool invocations with the scenario's
  expected tools. Blocked, declined and ineligible trades must never execute.
  A read-only order preview is an internal check. A tool invocation counts
  even when it returns an error. Argument validity and answer correctness
  are separate task checks.

The Markdown report links mismatches to traces. The JSON contains per-turn
expected and observed names. First-pass and latest scores remain separate
after retries. N/A means the trace has no observations for that metric.

## What the baseline measures

[Results by flow](baseline.md) cover 15 dialogue patterns, each repeated on
five tickers. Each case has its own LangGraph checkpointer, store, HTTP client
and replay ledger. The offline policy sees only the messages the graph sends
to the model. It reads tool outputs and deliberately attempts prohibited trades.
It is a test double with a narrow vocabulary. These scores cannot estimate
how well a language model understands natural questions.

The checks cover tool execution order, approval payloads, trade outcomes,
idempotency keys, restrictions across chats, numerical facts, filing citations
and retrieval from summarized history. A case passes only when every turn
passes. The ordinary tests also exercise the actual MCP process and broker.

`evals/out/` contains results, transcripts and failure details. The GitHub
Actions workflow runs against the checked-in [baseline](baseline.json) on
push and pull request. It fails for any lost pass, missing case, changed
scenario definition or changed tape. It also checks the generated review file
and runs pytest with Postgres 17. It never calls a paid judge.

## Frozen tool responses

[responses.json](responses.json) contains synthetic MCP responses. A fresh
in-memory broker records each ticker. Order replay keys include the number
of prior fills. Only the request-specific order ID is substituted at replay.
Unrecorded requests fail. There is no live fallback.

For an intentional dataset change, run these commands and inspect the diffs
before accepting the new baseline. Re-recording replaces the checked-in tape.
Do not regenerate a baseline to clear a regression.

```bash
python -m evals.tapes
python -m evals.run --update-baseline
python -m evals.review prepare
python -m evals.report
```

## Mixed blind review for human calibration

The [frozen study summary](calibration-summary.json) records results from
one human reviewer and independent Gemini 3.5 Flash-Lite scores. The reviewer
passed 72 of 100 answers. The set included 66 demo answers, 9 Gemini 3.6 Flash
answers and 25 constructed errors. It predates the change to reject unaffordable
orders and short sales before approval.

| Split | Agreement | False passes | False failures |
| --- | --- | --- | --- |
| Calibration | 56/60 (93.3%) | 3 | 1 |
| Held out | 38/40 (95%) | 2 | 0 |

A score of 50 or higher passes. The threshold was selected using the 60
calibration labels alone. On held-out answers, the judge agreed on 26/28
demo replies, 2/2 Gemini replies and 10/10 constructed errors. It passed
two management-discussion answers the reviewer failed. The small number
of generated replies limits conclusions about live model performance.
Keep this study frozen and use a new holdout to evaluate any rubric changes.

Use the local `evals/out/calibration/review.html` for the mixed study. The
checked-in `review.html` is a separate CI fixture with different IDs. Never
combine labels across datasets. Grade the final reply against the evidence
and the rubric. P and F label a response. Export progress to resume on another
device. Once all 100 are labeled, export the completed JSON and run locally

```bash
python -m evals.calibration calibrate /path/to/paperdesk-labels.json
```

This offline step validates the label IDs, tunes only on 60 responses,
and writes `evals/out/calibration/report.json` with the threshold, held-out
agreement, false passes, false failures and per-source counts. Do not revise
the rubric or choose a new cutoff after inspecting the 40 held-out cases.

### Creating a new mixed study

The commands below require explicit approval for paid requests. Use the
same local Postgres spending ledger as chat and a configured Gemini model.
The judge command uses a separate model through a process-local override.
Verify its current pricing before use. Tracing is disabled.

```bash
python -m evals.run --mode demo
python -m evals.calibration collect --allow-paid
python -m evals.calibration prepare
PAPERDESK_MODEL=google_genai:gemini-3.5-flash-lite PAPERDESK_PRICES_USD_PER_MILLION='{"google_genai:gemini-3.5-flash-lite":[0.30,2.50]}' python -m evals.calibration judge --allow-paid
```

The first collection snapshots the demo transcripts. Each Gemini request
replaces only the last reply using prior turns and frozen evidence, without
seeing the reply being replaced. This evaluates response quality, not live
tool selection. The target mix of 25 generated replies, 50 demo replies and 25 constructed
errors is shuffled. If collection is rate-limited, use
`prepare --allow-partial` only after collection stops. It requires generated
replies in both partitions, substitutes demo replies for unavailable ones,
and freezes the mix. The completed local study has 9 generated replies,
66 demo replies and 25 constructed errors. Only 2 generated answers are in
the 40-item holdout. Do not interpret the overall agreement as a Gemini score. Each ticker contributes 20 cases. Switch-symbol cases use
their first quote only to keep companies separate across splits. The judge
receives the rubric and one conversation, with no source, split or human labels.
Generation and scoring resume from saved responses. Keep this directory
private and backed up. Archive it before starting a different study.

## Original offline blind review

Open [review.html](review.html) as a local file. Grade the final reply in
each conversation using the rubric and tool evidence. The set contains 75
offline final replies and 25 deliberately altered responses in shuffled order.
Reviewers see neither an expected verdict nor a judge score. Progress is
local to this browser and file. Export the labels before clearing browser
storage. Save the completed file as `evals/out/paperdesk-labels.json`.

The export maps each content ID to 1 for pass or 0 for fail. A changed
transcript or rubric changes its ID. Calibration requires every ID exactly
once. No labels are shipped with this repository.

## Optional judge calibration

The judge is off by default. Running the next command **sends the synthetic
transcripts to the selected provider and can incur charges**. Install its
LangChain integration and supply its credentials separately. Set
`JUDGE_MODEL` to a provider-qualified model name. The judge sees the rubric
and conversation only. It saves scores after each call and resumes from the
same file if interrupted. Archive the existing judge output before changing
models, prompts or examples.

```bash
python -m evals.review judge --model "$JUDGE_MODEL" --allow-paid
python -m evals.review calibrate evals/out/paperdesk-labels.json
```

The second command runs offline. It picks the score cutoff with the most
correct labels on 60 examples from NVLX, HRBR and QNTA, breaking ties toward
50. Scores at or above the cutoff pass. The 40 GRNF and MDWY examples are
held out, keeping paired variants together. The report in
`evals/out/calibration.json` includes held-out agreement and false pass/fail
counts. Keep this split fixed and avoid tuning on held-out results. The
sample contains repeated templates and constructed errors, so report
agreement as specific to this review set. Live task success remains unmeasured.

## Gemini evaluation with frozen tools

This is an opt-in paid workflow. It sends synthetic questions and recorded
tool results to Gemini through the chat graph. Each case starts a fresh
session with a replay broker. No live quotes or real account data are used.
The default covers all 75 cases. Use `--sample` for the original five.

```bash
python -m evals.gemini --allow-paid --sample
python -m evals.gemini --allow-paid
```

Choose one command. Both require a configured Google GenAI model, pricing,
and the chat budget ledger from the local `.env` or
`PAPERDESK_EVAL_LEDGER_URL`. Limits must be at most 10 RPM, $0.05 per
request and $2 daily. Retries, tool follow-ups and chat use the same limits.
A full run at 10 RPM can take over half an hour.

### Resume a run

Set `RUN` to the directory printed at startup, including its timestamp.
Resume uses the stored case list. Completed cases are skipped, including
failures. Add `--retry-failed` after diagnosing a failure to rerun only
failed and pending cases. Each command below opts into paid requests.

```bash
RUN=evals/out/gemini/REPLACE_WITH_TIMESTAMP
python -m evals.gemini --allow-paid --resume "$RUN"
python -m evals.gemini --allow-paid --resume "$RUN" --retry-failed
```

The runner saves results atomically after each case. If interrupted,
only the unfinished case restarts from its first turn. Daily budget
exhaustion pauses the run until midnight UTC. The Gemini daily request cap
also pauses the run and resets at midnight Pacific time. Use
the same database to retain cost accounting. A file lock prevents two
processes from resuming the same directory at once. Changes to the
model ID, scenario definitions or frozen tape require a fresh run.
Older five-case files without a run ID cannot be resumed.

### Interpret the results

- `results.json` holds transcripts, prompt versions, prior failed attempts,
  per-case costs and current results. Each case stops at the first failed turn.
- `report.md` summarizes progress, token usage, estimated cost and retained
  reservations, including retries and interrupted work. Ledger estimates
  may differ from provider invoices.
- `traces.html` links to the latest trace for each completed case.
  Remote trace uploads are off by default. Previous failed traces are
  archived before retrying.

Quote turns require a fresh tool call. The evaluator checks decimal figures
against the frozen snapshot and flags unsupported market status claims.
These supplement the required ticker and price checks. They cannot establish
that every fact was used in the right context.

Report first-pass results separately from results after targeted fixes.
Provider errors, tool replay mismatches and answer formatting can all
fail a case. Only a fresh run of all 75 measures a single revised agent
across the full suite. Paid results never replace the offline CI baseline.

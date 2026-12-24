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

## Five-case Gemini check (paid, local only)

Run `python -m evals.gemini --allow-paid` only with a configured Gemini
provider and budget ledger. It runs one case each for daily change, symbol
switching, clarification, filing risk and summarized history. The same
HTTP checks and frozen tool responses apply. Each case stops on its first
failed turn. Results are saved after each scenario to a timestamped directory
under `evals/out/gemini/` and never used to update the offline baseline.
Model requests use the shared chat spending ledger from the local `.env`
or `PAPERDESK_EVAL_LEDGER_URL`. Both spend limits are mandatory. Approval
decisions use only the in-memory replay broker. Tracing is disabled.

Provider failures, tool replay mismatches and answer formatting can all
fail a case. Report them separately from reasoning errors.

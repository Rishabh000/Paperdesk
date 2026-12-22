# Paperdesk evaluation guide

Run commands from the repository root with the dev dependencies installed.
The default workflow needs no API key, Docker or running web server.

```bash
python -m evals.run
python -m evals.review prepare
python -m evals.report
```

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

## Blind review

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

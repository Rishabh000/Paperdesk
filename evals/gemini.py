"""Paid Gemini evaluation against frozen tools, with case-level checkpoints."""
import argparse
import asyncio
import fcntl
import hashlib
import json
import os
import re
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
from dotenv import dotenv_values

from paperdesk import config
from paperdesk.agent import monitor
from paperdesk.agent.budget import Budget, NANOS
from paperdesk.agent.rate import gemini_rpm
from . import tool_accuracy, traces
from .run import OUTPUT, evaluate, require
from .scenarios import scenarios
from .tapes import HERE, TAPE

SAMPLE = ("daily-change/NVLX", "switch-symbol/HRBR", "clarification/QNTA", "risk/GRNF", "summary/MDWY")
ROOT = OUTPUT / "gemini"


def failure_reason(exc):
    detail = str(exc)
    if detail in {"unsupported market status or closing price", "unsupported number in quote response"}:
        return detail
    if detail.startswith("Error: "):
        return "Tool error during frozen replay"
    if detail.startswith("missing "):
        return detail.split(" in ", 1)[0][:100]
    if detail.startswith(("expected ", "unexpected ", "wrong ", "repeat ", "turn still open")):
        return detail[:150]
    if detail.startswith("DailyQuotaReached:"):
        return "Gemini daily request limit reached"
    if detail.startswith(("LimitReached:", "SpendLimit:")):
        return "Daily budget reached" if "Daily model budget" in detail else "Request or token limit reached"
    code = re.search(r"\b(400|401|403|404|408|429|500|502|503|504|RESOURCE_EXHAUSTED|UNAVAILABLE|NodeTimeoutError)\b", detail)
    return "Request error " + code[1] if code else type(exc).__name__


def fingerprint(cases, records):
    # Same data signature as the frozen regression suite.
    return hashlib.sha256(json.dumps([records, list(cases.items())], sort_keys=True, default=asdict).encode()).hexdigest()


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2) + "\n" if isinstance(value, dict) else value)
    tmp.replace(path)


async def ledger(url, run_id):
    """Include every reservation, even after a worker dies before writing its trace."""
    async with await psycopg.AsyncConnection.connect(url) as conn:
        cursor = await conn.execute("""
            SELECT split_part(request_id, ':', 3), input_tokens, output_tokens, charge_nano,
                   latency_ms, request_id, started
            FROM paperdesk_usage WHERE request_id LIKE %s ORDER BY started
        """, (f"eval:{run_id}:%",))
        return await cursor.fetchall()


def cost(rows):
    charged = sum(r[3] for r in rows if r[1] is not None)
    retained = sum(r[3] for r in rows if r[1] is None)
    requests = {}
    left = peak = 0
    for i, row in enumerate(rows):
        requests[row[5]] = requests.get(row[5], 0) + row[3]
        while (row[6] - rows[left][6]).total_seconds() >= 60:
            left += 1
        peak = max(peak, i - left + 1)
    return dict(attempts=len(rows), input_tokens=sum(r[1] or 0 for r in rows),
                output_tokens=sum(r[2] or 0 for r in rows), estimated_usd=charged/NANOS,
                retained_usd=retained/NANOS, total_usd=(charged+retained)/NANOS,
                max_request_usd=max(requests.values(), default=0)/NANOS, peak_rpm=peak,
                model_latency_ms=sum(r[4] or 0 for r in rows))


def checkpoint(directory, data, rows):
    results = data["cases"]
    for key, result in results.items():
        result["cost"] = cost([row for row in rows if row[0] == key])
    first = {**results, **{key: prior[0] for key, prior in data["history"].items() if prior}}
    summary = data["summary"] = dict(total=len(data["keys"]), completed=len(results),
                                    first_completed=len(first),
                                    first_passed=sum(r["passed"] for r in first.values()),
                                    retries=sum(map(len, data["history"].values())),
                                    passed=sum(r["passed"] for r in results.values()),
                                    failed=sum(not r["passed"] for r in results.values()), **cost(rows))
    save(directory / "results.json", data)
    metrics = tool_accuracy.write_report(directory, data)
    lines = ["# Gemini frozen evaluation", "", data["model"], "",
             f"[Tool selection](tool-accuracy.md) · Proposals {tool_accuracy.display(metrics['proposals'])} · "
             f"Execution {tool_accuracy.display(metrics['execution'])}", "",
             f"First pass: {summary['first_passed']}/{summary['first_completed']} completed cases passed. "
             f"Scenario retries started: {summary['retries']}.", "",
             f"Latest: {summary['passed']} passed, {summary['failed']} failed, {summary['total']-len(results)} pending.",
             f"{summary['attempts']} provider attempts · {summary['input_tokens']} input tokens · "
             f"{summary['output_tokens']} output tokens · peak {summary['peak_rpm']} RPM.",
             f"Highest cost for a single request: ${summary['max_request_usd']:.7f}.",
             f"Estimated usage ${summary['estimated_usd']:.7f} + retained reservations "
             f"${summary['retained_usd']:.7f} = ${summary['total_usd']:.7f}.",
             "Costs include prior attempts and interrupted work. They are ledger estimates, not an invoice.",
             "", "| Case | First pass | Latest result | Provider attempts | Total USD |",
             "|---|---|---|---:|---:|"]
    for key, result in results.items():
        info = result["cost"]
        reason = "Pass" if result["passed"] else f"Turn {result['turn']} · {result['failure']}"
        initial = "Pass" if first[key]["passed"] else f"[Fail]({first[key]['trace']})"
        lines.append(f"| [{key}]({result['trace']}) | {initial} | {reason} | "
                     f"{info['attempts']} | {info['total_usd']:.7f} |")
    save(directory / "report.md", "\n".join(lines)+"\n")
    traces.index(directory, results)


def plan(directory, cases, records, model_name, sample, retry):
    path = directory / "results.json"
    if path.exists():
        data = json.loads(path.read_text())
        require(data.get("suite") == fingerprint(cases, records) and data["model"] == model_name,
                "Model, suite or frozen responses changed. Start a new evaluation.")
        require(data["keys"] in (list(SAMPLE), list(cases)), "Unexpected case list")
        require(re.fullmatch("[a-f0-9]{32}", data["id"]), "Invalid run ID")
        require(set(data["cases"]) <= set(data["keys"]), "Unexpected saved case")
        for key, result in data["cases"].items():
            require(result["trace"] == "traces/" + key.replace("/", "-") + ".html", "Invalid trace path")
    else:
        data = dict(id=uuid4().hex, model=model_name, suite=fingerprint(cases, records),
                    keys=list(SAMPLE) if sample else list(cases), cases={}, history={})
    pending = [k for k in data["keys"] if k not in data["cases"] or (retry and not data["cases"][k]["passed"])]
    return data, pending


async def execute(directory, budget, model, sample, retry):
    cases, records = dict(scenarios()), json.loads(TAPE.read_text())
    data, pending = plan(directory, cases, records, budget.pricing.model, sample, retry)
    results = data["cases"]

    async def persist():
        rows = await ledger(budget.url, data["id"])
        require(len(rows) >= data.get("summary", {}).get("attempts", 0),
                "Ledger history is missing. Resume using the original budget database.")
        checkpoint(directory, data, rows)

    await persist()
    for key in pending:
        transcript = []
        result = dict(transcript=transcript, passed=False, prompt=monitor.PROMPT,
                      trace="traces/" + key.replace("/", "-") + ".html")
        if key in results:
            # Keep the original transcript and trace, including failures after a fix.
            previous = results.pop(key)
            history = data["history"].setdefault(key, [])
            old = directory / previous["trace"]
            archived = old.with_stem(old.stem + f"-attempt-{len(history)+1}")
            for ext in (".json", ".html"):
                archived.with_suffix(ext).write_bytes(old.with_suffix(ext).read_bytes())
            previous["trace"] = str(archived.relative_to(directory))
            history.append(previous)
            await persist()
        scoped = replace(budget, request_prefix=f"eval:{data['id']}:{key}:")
        try:
            with traces.case_trace(directory, key, transcript):
                await evaluate(cases[key], records, transcript, model=model, budget=scoped)
            result["passed"] = True
        except Exception as exc:
            result.update(failure=failure_reason(exc), turn=len(transcript)+1)
            if result["failure"] in {"Gemini daily request limit reached", "Daily budget reached",
                                     "Request error 401", "Request error 403"}:
                await persist()
                raise SystemExit(f"Paused at {key}: {result['failure']}. Resume with --resume {directory}") from None
        results[key] = result
        await persist()
        print(f"{len(results)}/{len(data['keys'])}", key, result.get("failure", "PASS"),
              f"${data['summary']['total_usd']:.6f}", flush=True)
    print(json.dumps(data["summary"], indent=2))
    return not data["summary"]["failed"]


async def run(args):
    name = os.getenv("PAPERDESK_MODEL", "")
    if not config.budget_enabled() or not name.startswith("google_genai:gemini-"):
        raise SystemExit("Configure a Gemini model and both chat budgets first.")
    url = os.getenv("PAPERDESK_EVAL_LEDGER_URL") or dotenv_values(HERE.parent / ".env").get("DATABASE_URL")
    budget = await Budget.configured(url, wait_for_slot=True)
    if not (0 < budget.daily <= 2*NANOS and 0 < budget.request <= 50_000_000 and gemini_rpm(name) <= 10):
        raise SystemExit("Requires positive caps of at most $2/day, $0.05/request and 10 RPM.")
    directory = args.resume or ROOT / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if args.resume:
        if not (directory / "results.json").is_file():
            raise SystemExit("Missing run checkpoint")
    else:
        directory.mkdir(parents=True)
    print("Run directory", directory, flush=True)
    with (directory / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another process is already running this evaluation.") from None
        model = config.load_model(output_limit=budget.output)
        return await execute(directory, budget, model, args.sample, args.retry_failed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-paid", action="store_true", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--resume", type=Path, metavar="RUN_DIRECTORY")
    mode.add_argument("--sample", action="store_true", help="Run the original five scenarios only")
    parser.add_argument("--retry-failed", action="store_true")
    args = parser.parse_args()
    if args.retry_failed and not args.resume:
        parser.error("--retry-failed requires --resume")
    raise SystemExit(0 if asyncio.run(run(args)) else 1)

"""Opt-in five-case Gemini evaluation. Only model inference uses the network."""
import argparse
import asyncio
import json
import os
import re
from datetime import datetime, timezone

from dotenv import dotenv_values

from paperdesk import config
from paperdesk.agent.budget import Budget
from . import traces
from .run import OUTPUT, evaluate
from .scenarios import scenarios
from .tapes import HERE, TAPE

SAMPLE = ("daily-change/NVLX", "switch-symbol/HRBR", "clarification/QNTA", "risk/GRNF", "summary/MDWY")


def failure_reason(exc):
    detail = str(exc)
    code = re.search(r"\b(400|401|403|404|408|429|500|502|503|504|RESOURCE_EXHAUSTED|UNAVAILABLE|NodeTimeoutError)\b", detail)
    if code:
        return "Request error " + code[1]
    if detail.startswith("missing "):
        return detail.split(" in ", 1)[0][:100]
    if detail.startswith(("expected ", "unexpected ", "wrong ", "repeat ", "turn still open")):
        return detail[:150]
    return type(exc).__name__


async def run():
    if not config.budget_enabled() or not os.getenv("PAPERDESK_MODEL", "").startswith("google_genai:gemini-"):
        raise SystemExit("Configure a Gemini model and both chat budgets first.")
    # The offline eval package deliberately blanks DATABASE_URL. Only the usage
    # ledger needs storage. No user history, real account or MCP service is used.
    url = os.getenv("PAPERDESK_EVAL_LEDGER_URL") or dotenv_values(HERE.parent / ".env").get("DATABASE_URL")
    budget = await Budget.configured(url)
    if not (0 < budget.daily <= 2_000_000_000 and 0 < budget.request <= 50_000_000):
        raise SystemExit("Requires positive caps of at most $2/day and $0.05/request.")
    model = config.load_model(output_limit=budget.output)
    cases = dict(scenarios())
    records = json.loads(TAPE.read_text())
    directory = OUTPUT / "gemini" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    directory.mkdir(parents=True)
    results = {}
    for key in SAMPLE:
        transcript = []
        result = {"transcript": transcript, "passed": False}
        try:
            with traces.case_trace(directory, key, transcript):
                await evaluate(cases[key], records, transcript, model=model, budget=budget)
            result["passed"] = True
        except Exception as exc:
            # Do not persist provider error bodies or credentials.
            result["failure"] = failure_reason(exc)
            result["turn"] = len(transcript) + 1
        result["trace"] = "traces/" + key.replace("/", "-") + ".html"
        results[key] = result
        traces.index(directory, results)
        (directory / "results.json").write_text(json.dumps({"model": budget.pricing.model, "cases": results}, indent=2))
        print(key, "PASS" if result["passed"] else f"FAIL on turn {result['turn']}", flush=True)
    print(f"{sum(r['passed'] for r in results.values())}/{len(results)} passed. Results in {directory}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--allow-paid", action="store_true", required=True)
    parser.parse_args()
    asyncio.run(run())

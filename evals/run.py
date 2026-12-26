"""Exercise the real HTTP, graph, memory and interrupt paths with isolated replay tools."""
import argparse
import asyncio
import hashlib
import json
import re
from decimal import Decimal
from collections import Counter
from dataclasses import asdict

import httpx
from langgraph.checkpoint.memory import InMemorySaver

from paperdesk.agent.demo import DemoModel
from paperdesk.agent.graph import build_graph
from paperdesk.api.server import create_app
from . import tool_accuracy, traces
from .policy import OfflinePolicy
from .scenarios import scenarios
from .tapes import HERE, TAPE, TRADE, Replay

BASELINE = HERE / "baseline.json"
OUTPUT = HERE / "out"
MODELS = {"offline": OfflinePolicy, "demo": DemoModel}


def require(ok, detail):
    if not ok:
        raise ValueError(detail)


def check_quote_evidence(reply, quote):
    """Check additional claims in simple frozen quote replies, including unrequested prices."""
    if "price" not in quote:
        return
    if quote.get("market_open") is None:
        require(not re.search(r"\b(?:market (?:is |was )?(?:closed|open)|closed at|closing (?:at|price))\b",
                              reply, re.I), "unsupported market status or closing price")
    facts = {abs(Decimal(str(quote[field]))) for field in
             ("price", "prev_close", "day_low", "day_high", "change", "change_pct", "volume")}
    for amount in re.findall(r"(?<![\d.])\d[\d,]*\.\d+\b", reply):
        require(Decimal(amount.replace(",", "")) in facts, "unsupported number in quote response")


async def post(client, path, **payload):
    response = await client.post(path, json=payload)
    response.raise_for_status()
    events = [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line]
    require(events[-1]["type"] == "done", "missing stream terminator")
    for event in events:
        if event["type"] == "error":
            raise ValueError(event["message"])
    return events


async def evaluate(turns, records, transcript, mode="offline", *, model=None, budget=None):
    replay = Replay(records)
    graph = build_graph(model if model is not None else MODELS[mode](), replay.tools(), InMemorySaver(), budget=budget)
    transport = httpx.ASGITransport(app=create_app(graph))
    thread = "eval-thread-0001"
    async with httpx.AsyncClient(transport=transport, base_url="http://eval") as client:
        for i, turn in enumerate(turns):
            if turn.new_chat:
                thread = f"eval-thread-{i + 1:04d}"
            before = len(replay.calls)
            events = await post(client, "/api/chat", thread_id=thread, message=turn.question)
            prompts = [e for e in events if e["type"] == "approval_required"]
            require(len(prompts) == int(bool(turn.decision)), "unexpected or missing approval")
            if prompts:
                require(len(replay.calls) == before, "side effect before approval")
                trade, = prompts[0]["trades"]
                requests = [e for e in events if e["type"] == "tool_start" and e["name"] == TRADE]
                require(len(requests) == 1 and requests[0]["args"] == trade["args"]
                        and requests[0]["id"] == trade["id"], "approval differs from requested trade")
                events += await post(client, f"/api/threads/{thread}/approval",
                                     decisions={trade["id"]: turn.decision})
            require(sum(e["type"] == "approval_required" for e in events) == len(prompts), "repeat approval")
            calls = tuple(name for name, _ in replay.calls[before:])
            require(calls == turn.tools, f"expected {turn.tools}, executed {calls}")
            evidence = []
            for e in events:
                if e["type"] != "tool_end":
                    continue
                if e["is_error"]:
                    require(turn.outcome == "blocked" and "restriction" in e["content"], e["content"])
                    evidence.append({"status": "blocked", "reason": e["content"]})
                else:
                    data = json.loads(e["content"])
                    if e["name"] == TRADE:
                        require(data["simulated"] is True, "missing simulation flag")
                        if data["status"] == "filled":
                            require(turn.decision == "approve" and prompts, "unapproved fill")
                            require(all(data[k] == v for k, v in trade["args"].items()), "fill differs from approval")
                            require(data["order_id"] == f"{thread}:{trade['id']}", "wrong order ID")
                    evidence.append(data)
            if turn.outcome:
                require(len(evidence) == 1 and evidence[0].get("status") == turn.outcome, "wrong trade result")
            reply = "".join(e["text"] for e in events if e["type"] == "token")
            if turn.tools == ("quote",):
                check_quote_evidence(reply, evidence[0])
            for fragment in turn.contains:
                require(fragment.lower() in reply.lower(), f"missing {fragment!r} in {reply!r}")
            state = (await client.get(f"/api/threads/{thread}")).json()
            require(not state["unfinished"] and not state["pending_approval"], "turn still open")
            if turn.new_chat:
                saved = (await client.get("/api/memory")).json()
                require(turn.question.split()[-1].strip(".") in saved["blocked"], "lost restriction")
                require(len(saved["sessions"]) == 2, "lost prior session")
            transcript.append({"user": turn.question, "new_chat": turn.new_chat, "decision": turn.decision,
                               "evidence": evidence, "assistant": reply})


def compare(current, baseline):
    require(current["suite"] == baseline["suite"], "suite or tape changed — review before rebaselining")
    require(set(current["cases"]) == set(baseline["cases"]), "scenario IDs differ")
    regressions = [key for key, passed in baseline["cases"].items() if passed and not current["cases"][key]]
    require(not regressions, f"regressions: {regressions}")


def table(result, mode="offline"):
    totals, successes = Counter(), Counter()
    for key, passed in result["cases"].items():
        group = key.split("/")[0]
        totals[group] += 1
        successes[group] += int(passed)
    lines = ["# Offline graph regression baseline", "",
             "Deterministic policy with frozen MCP responses. This suite measures workflow behavior. Judge calibration uses a separate review set.",
             "", "| Conversation flow | Passed | Total |", "|---|---:|---:|"]
    if mode == "demo":
        lines[0] = "# Demo model evaluation"
        lines[2] = "Paperdesk DemoModel with frozen MCP responses."
    lines += [f"| {g} | {successes[g]} | {n} |" for g, n in sorted(totals.items())]
    lines.append(f"| **Total** | **{successes.total()}** | **{totals.total()}** |")
    return "\n".join(lines) + "\n"


async def run(update=False, mode="offline"):
    require(not update or mode == "offline", "Only offline mode can update the baseline")
    output = OUTPUT if mode == "offline" else OUTPUT / mode
    cases = list(scenarios())
    require(len(set(k for k, _ in cases)) == len(cases) and 60 <= len(cases) <= 100, "invalid suite size")
    require(all(len(turns) >= 2 for _, turns in cases), "single-turn scenario")
    records = json.loads(TAPE.read_text())
    spec = json.dumps([records, cases], sort_keys=True, default=asdict).encode()
    result = {"suite": hashlib.sha256(spec).hexdigest(), "cases": {}}
    transcripts, failures = {}, {}
    for key, turns in cases:
        transcripts[key] = []
        try:
            with traces.case_trace(output, key, transcripts[key]):
                await evaluate(turns, records, transcripts[key], mode)
        except Exception as exc:
            failures[key] = f"turn {len(transcripts[key]) + 1}: {exc}"
            print(key, failures[key], output / "traces" / (key.replace("/", "-") + ".html"))
        result["cases"][key] = key not in failures
    output.mkdir(parents=True, exist_ok=True)
    for name, obj in (("results", result), ("transcripts", transcripts), ("failures", failures)):
        (output / f"{name}.json").write_text(json.dumps(obj, indent=2) + "\n")
    traces.index(output, result["cases"])
    metrics = tool_accuracy.write_report(output, result)
    print(table(result, mode))
    print("Tool proposals", tool_accuracy.display(metrics["proposals"]),
          "· Execution", tool_accuracy.display(metrics["execution"]))
    if mode == "demo":
        if failures:
            raise SystemExit(f"{len(failures)} demo scenarios failed. See {output / 'failures.json'}")
        return
    if update:
        require(not failures, "refusing to baseline failures")
        BASELINE.write_text(json.dumps(result, indent=2) + "\n")
        (HERE / "baseline.md").write_text(table(result))
    else:
        compare(result, json.loads(BASELINE.read_text()))
        require(not failures, "one or more scenarios failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--update-baseline", action="store_true")
    parser.add_argument("--mode", choices=MODELS, default="offline",
                        help="Replay frozen tools with the offline policy (default) or the actual demo model")
    args = parser.parse_args()
    if args.update_baseline and args.mode != "offline":
        parser.error("--update-baseline requires --mode offline")
    asyncio.run(run(args.update_baseline, args.mode))

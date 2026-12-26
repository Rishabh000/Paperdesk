"""Exact tool sequences per user turn, from local traces only. No model calls."""
import argparse
import hashlib
import json
import re
from dataclasses import asdict
from pathlib import Path

from .scenarios import scenarios
from .tapes import TAPE, TRADE

TOOLS = {"quote": "get_quote", "filing": "search_filings", "trade": TRADE}


def safe_name(name):
    return name if name in TOOLS.values() else "unknown"


def turns_from_trace(runs):
    """Approval and resume are continuations, not further user turns."""
    grouped = []
    for run in runs:
        if run["action"] == "chat":
            grouped.append([])
        elif not grouped or run["action"] not in {"approval", "resume"}:
            raise ValueError("Unexpected trace action")
        grouped[-1].extend(run["steps"])
    return grouped


def score_turn(turn, steps):
    expected = [TOOLS[x] for x in turn.tools]
    # Every resolved order is proposed for validation, including a blocked,
    # declined or rejected order. Only approved, eligible orders should execute.
    proposal = [TRADE] if turn.outcome else expected
    responses = [s for s in steps if "tool_count" in s]
    actual = [safe_name(s.get("tool")) for s in steps if s["name"] == "Execute MCP tool"]
    names = None
    if responses and all("proposed_tools" in s for s in responses):
        names = [safe_name(n) for s in responses for n in s["proposed_tools"]]
    # No provider response and no rule/clarification response means that a
    # failure occurred before a routing decision. Don't count it as abstention.
    observed = bool(responses or actual or any(
        s.get("status") in {"rule_confirmation", "clarification_or_cancel"} for s in steps))
    return {
        "expected_proposals": proposal, "proposals": names,
        "forced": any(s.get("tool_choice_required") for s in responses) if names is not None else None,
        "expected_execution": expected, "execution": actual if observed else None,
    }


def metric(rows, field):
    scored = [row for row in rows if row[field] is not None]
    correct = sum(row[field] == row["expected_" + field] for row in scored)
    return {"correct": correct, "scored": len(scored),
            "accuracy": correct / len(scored) if scored else None}


def summarize(rows):
    result = {"attempted": len(rows), "proposals": metric(rows, "proposals"),
              "execution": metric(rows, "execution")}
    for forced, label in ((True, "forced"), (False, "unforced")):
        result[label] = metric([r for r in rows if r["forced"] is forced], "proposals")
    result["by_expected"] = {}
    groups = {label: [name] for label, name in TOOLS.items()}
    groups["no tool"] = []
    for field in ("proposals", "execution"):
        result["by_expected"][field] = {
            label: metric([r for r in rows if r["expected_" + field] == expected], field)
            for label, expected in groups.items()
        }
    return result


def score_cases(directory, specs, results):
    rows = []
    for key, result in results.items():
        if key not in specs:
            raise ValueError("Unknown evaluation case")
        stem = key.replace("/", "-")
        name = result["trace"] if isinstance(result, dict) else f"traces/{stem}.html"
        path = Path(name).with_suffix(".json")
        if not re.fullmatch(rf"traces/{re.escape(stem)}(?:-attempt-[0-9]+)?[.]html", name):
            raise ValueError("Unexpected trace path")
        trace = json.loads((directory / path).read_text())
        if trace["case"] != key:
            raise ValueError("Trace case mismatch")
        grouped = turns_from_trace(trace["runs"])
        if len(grouped) > len(specs[key]):
            raise ValueError("Too many user turns in trace")
        for i, steps in enumerate(grouped):
            rows.append(dict(case=key, turn=i+1, trace=name, **score_turn(specs[key][i], steps)))
    return {"summary": summarize(rows), "turns": rows}


def display(item):
    if not item["scored"]:
        return "N/A"
    return f"{item['correct']}/{item['scored']} ({item['accuracy']:.1%})"


def markdown(report):
    lines = ["# Tool selection accuracy", "", f"Suite `{report['suite'][:12]}`", "", "Each score requires the exact ordered list of tool names for a user turn.",
             "Proposals are measured before validation. Execution counts tool invocations after the approval gate.",
             "Incorrect arguments and failed tool results are assessed by task checks separately.",
             "N/A means no measured decisions. Older traces lack proposal names. Graph-only replies skip model selection.",
             "", "| Metric | First pass | Latest |", "|---|---:|---:|"]
    summaries = [report[stage]["summary"] for stage in ("first", "latest")]
    lines.append("| Attempted turns | " + " | ".join(str(s["attempted"]) for s in summaries) + " |")
    for field, label in (("proposals", "Model proposals"), ("unforced", "No required tool"),
                         ("forced", "Graph required a tool"), ("execution", "Executed sequence")):
        lines.append(f"| {label} | " + " | ".join(display(s[field]) for s in summaries) + " |")
    if report["model"]:
        lines.insert(2, f"Model `{report['model']}`")
    for field in ("proposals", "execution"):
        lines.extend(["", f"## By expected tool ({field})", "",
                      "| Expected | First pass | Latest |", "|---|---:|---:|"])
        for name in summaries[0]["by_expected"][field]:
            lines.append(f"| {name} | " + " | ".join(
                display(s["by_expected"][field][name]) for s in summaries) + " |")
    for stage in ("first", "latest"):
        lines.extend(["", f"## {stage.title()} pass mismatches", ""])
        mismatches = []
        for row in report[stage]["turns"]:
            for field in ("proposals", "execution"):
                expected, actual = row["expected_" + field], row[field]
                if actual is not None and actual != expected:
                    mismatches.append(f"- [{row['case']} · turn {row['turn']}]({row['trace']}) "
                                      f"{field} expected {expected}, observed {actual}")
        lines.extend(mismatches or ["No mismatches among scored turns."])
    return "\n".join(lines) + "\n"


def write_report(directory, data):
    specs = dict(scenarios())
    cases = data["cases"]
    first = {**cases, **{k: v[0] for k, v in data.get("history", {}).items() if v}}
    latest = score_cases(directory, specs, cases)
    report = {"suite": data["suite"], "model": data.get("model"), "latest": latest,
              "first": score_cases(directory, specs, first) if first != cases else latest}
    for ext, content in (("json", json.dumps(report, indent=2) + "\n"), ("md", markdown(report))):
        path = directory / f"tool-accuracy.{ext}"
        tmp = path.with_suffix(f".{ext}.tmp")
        tmp.write_text(content)
        tmp.replace(path)
    return latest["summary"]


def regenerate(directory):
    data = json.loads((directory / "results.json").read_text())
    payload = json.dumps([json.loads(TAPE.read_text()), list(scenarios())], sort_keys=True, default=asdict)
    if data.get("suite") != hashlib.sha256(payload.encode()).hexdigest():
        raise ValueError("Cannot score a different or unversioned suite")
    return write_report(directory, data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    regenerate(directory)
    print((directory / "tool-accuracy.md").read_text())

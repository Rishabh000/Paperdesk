"""Build a standalone report only from an exact replay of the approved baseline."""
import json
from collections import defaultdict

from .scenarios import scenarios
from .run import BASELINE, HERE, OUTPUT, require

STATIC = HERE.parent / "src/paperdesk/api/static"
LABELS = {
    "cross-session": "Block a trade across chats",
    "approval": "Approve a purchase",
    "decline": "Reject an order",
    "round-trip": "Buy and partially sell",
    "overspend": "Exceed available cash",
    "short-sale": "Sell without holdings",
    "clarification": "Supply a missing quantity",
    "risk": "Cite a risk factor",
    "filing-followup": "Compare two filings",
    "empty-search": "Recover from no matches",
    "daily-change": "Check the daily change",
    "range": "Check the trading range",
    "switch-symbol": "Switch companies",
    "unknown-recovery": "Correct an unknown ticker",
    "summary": "Recall an earlier ticker",
}


def gemini_metrics(suite):
    snapshot = json.loads((HERE / "gemini-summary.json").read_text())
    require(snapshot["suite"] == suite, "Gemini benchmark uses a different frozen suite")
    first, combined = snapshot["first"], snapshot["combined"]
    tools = snapshot["tools"]
    require(snapshot["retry_cases"] == ["short-sale/GRNF"] and combined["retries"] == 1,
            "update the Gemini retry description")
    return {
        "first": f'{first["passed"]}/{first["total"]}',
        "rate": f'{first["passed"] / first["total"]:.2%}',
        "combined": f'{combined["passed"]}/{combined["total"]}',
        "proposed": '{correct}/{scored}'.format(**tools["proposals"]),
        "executed": '{correct}/{scored}'.format(**tools["execution"]),
        "forced": tools["forced"]["scored"], "free": tools["unforced"]["scored"],
        "attempts": combined["attempts"], "inputs": f'{combined["input_tokens"]:,}',
        "outputs": f'{combined["output_tokens"]:,}', "total": combined["total_usd"],
        "retained": combined["retained_usd"], "rpm": combined["peak_rpm"],
    }


def build():
    baseline = json.loads(BASELINE.read_text())
    results = json.loads((OUTPUT / "results.json").read_text())
    require(results == baseline, "report requires a matching baseline run")
    transcripts = json.loads((OUTPUT / "transcripts.json").read_text())
    require(transcripts.keys() == results["cases"].keys(), "transcripts do not match run")
    groups = defaultdict(dict)
    specs = dict(scenarios())
    for case, passed in results["cases"].items():
        flow, ticker = case.split("/")
        turns = []
        for turn, expected in zip(transcripts[case], specs[case], strict=True):
            require(turn["user"] == expected.question, "transcript question differs from scenario")
            turns.append({
                "user": turn["user"], "assistant": turn["assistant"], "new_chat": turn["new_chat"],
                "decision": turn["decision"], "expected": expected.contains,
                "tools": expected.tools, "outcome": expected.outcome,
            })
        groups[flow][ticker] = {"passed": passed, "turns": turns}
    require(groups.keys() == LABELS.keys(), "update report flow descriptions")
    data = [{"name": name, "cases": groups[key]} for key, name in LABELS.items()]
    template = (HERE / "report.template.html").read_text()
    for key, value in gemini_metrics(results["suite"]).items():
        template = template.replace(f"__GEMINI_{key}__", str(value))
    return (template
            .replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("<", r"\u003c"))
            .replace("__SUITE__", results["suite"][:12]))


if __name__ == "__main__":
    (STATIC / "results.html").write_text(build())

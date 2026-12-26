import json

import pytest

from evals import run, tool_accuracy as tools, traces
from evals.scenarios import Turn, scenarios
from evals.tapes import TAPE, TRADE
from tests.fakes import ScriptedChatModel, tool_call


def proposal(*names, forced=False):
    return {"name": "Invoke LLM", "tool_count": len(names), "proposed_tools": list(names),
            "tool_choice_required": forced}


def execution(name):
    return {"name": "Execute MCP tool", "tool": name}


def test_exact_sequence_includes_wrong_extra_missing_and_no_tool():
    quote = Turn("Quote", (), ("quote",))
    nothing = Turn("Recall", ())
    rows = [
        tools.score_turn(quote, [proposal("get_quote", forced=True), execution("get_quote"), proposal()]),
        tools.score_turn(quote, [proposal("search_filings"), execution("search_filings")]),
        tools.score_turn(quote, [proposal("get_quote", "get_quote"), execution("get_quote"), execution("get_quote")]),
        tools.score_turn(quote, [proposal()]),
        tools.score_turn(nothing, [proposal()]),
        tools.score_turn(nothing, [proposal("unexpected-private-name")]),
    ]
    metrics = tools.summarize(rows)
    assert metrics["proposals"]["correct"] == 2
    assert metrics["execution"]["correct"] == 3
    assert metrics["forced"]["accuracy"] == 1
    assert metrics["unforced"]["accuracy"] == 1/5
    assert metrics["by_expected"]["proposals"]["no tool"]["accuracy"] == 0.5
    assert "unexpected-private-name" not in json.dumps(rows)


def test_legacy_and_graph_only_responses_are_not_model_selections():
    legacy = tools.score_turn(Turn("quote", (), ("quote",)),
                              [{"name": "Invoke LLM", "tool_count": 1}, execution("get_quote")])
    clarify = tools.score_turn(Turn("buy", ()), [{"name": "Generate response", "status": "clarification_or_cancel"}])
    failed = tools.score_turn(Turn("query", ()), [{"name": "Invoke LLM", "failure": "timeout"}])
    stats = tools.summarize([legacy, clarify, failed])
    assert stats["attempted"] == 3
    assert stats["proposals"]["accuracy"] is None
    assert stats["execution"]["scored"] == stats["execution"]["correct"] == 2


@pytest.mark.parametrize("flow", ["decline", "short-sale", "overspend", "cross-session"])
def test_denied_orders_should_be_proposed_but_never_executed(flow):
    order = dict(scenarios())[flow + "/NVLX"][-1]
    stats = tools.summarize([tools.score_turn(order, [proposal(TRADE)])])
    assert stats["proposals"]["accuracy"] == stats["execution"]["accuracy"] == 1


async def test_approval_continuation_and_retry_history(tmp_path):
    key = "approval/NVLX"
    turns = dict(scenarios())[key]
    with traces.case_trace(tmp_path, key, []):
        await run.evaluate(turns, json.loads(TAPE.read_text()), [], mode="demo")
    path = tmp_path / "traces/approval-NVLX.json"
    old = json.loads(path.read_text())
    old["runs"][0]["steps"] = [proposal("search_filings")]
    path.with_name("approval-NVLX-attempt-1.json").write_text(json.dumps(old))
    report = {"suite": "test", "cases": {key: {"trace": "traces/approval-NVLX.html"}},
              "history": {key: [{"trace": "traces/approval-NVLX-attempt-1.html"}]}}
    latest = tools.write_report(tmp_path, report)
    assert latest["attempted"] == latest["proposals"]["correct"] == latest["execution"]["correct"] == 2
    first = json.loads((tmp_path / "tool-accuracy.json").read_text())["first"]
    assert first["summary"]["proposals"]["accuracy"] == .5
    assert "approval-NVLX-attempt-1.html" in (tmp_path / "tool-accuracy.md").read_text()


async def test_invalid_proposal_recorded_before_graph_checks(tmp_path):
    key = "approval/NVLX"
    model = ScriptedChatModel(script=[tool_call(TRADE, {"ticker": "HRBR", "side": "buy", "quantity": 3})])
    with pytest.raises(ValueError), traces.case_trace(tmp_path, key, []):
        await run.evaluate(dict(scenarios())[key], json.loads(TAPE.read_text()), [], model=model)
    trace = (tmp_path / "traces/approval-NVLX.json").read_text()
    assert "HRBR" not in trace
    row, = tools.score_cases(tmp_path, dict(scenarios()), {key: False})["turns"]
    assert row["proposals"] == [TRADE] and row["execution"] == []


def test_rejects_changed_suite(tmp_path):
    (tmp_path / "results.json").write_text('{"suite":"wrong"}')
    with pytest.raises(ValueError, match="different"):
        tools.regenerate(tmp_path)

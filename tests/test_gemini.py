"""Runner tests never send provider requests."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from evals import gemini as g
from paperdesk.agent.pricing import pricing_for


def budget():
    return g.Budget("fake", 2*g.NANOS, g.NANOS//20, 1000, 5, 20, 20000,
                    pricing_for("google_genai:gemini-3.5-flash-lite"), True)


def test_suite_matches_baseline_and_sample_is_opt_in(tmp_path):
    cases, tape = dict(g.scenarios()), json.loads(g.TAPE.read_text())
    name = budget().pricing.model
    data, pending = g.plan(tmp_path, cases, tape, name, False, False)
    assert len(pending) == 75
    assert data["suite"] == json.loads((g.HERE / "baseline.json").read_text())["suite"]
    assert g.plan(tmp_path, cases, tape, name, True, False)[1] == list(g.SAMPLE)
    g.save(tmp_path / "results.json", data)
    for model, records in [(name, {}), ("other", tape)]:
        with pytest.raises(ValueError, match="changed"):
            g.plan(tmp_path, cases, records, model, False, False)


def test_ledger_accounts_for_failed_reservations_and_rolling_peak():
    when = datetime.now(timezone.utc)
    info = g.cost([
        ("quote", 10, 20, 1000, 25, "r1", when),
        ("quote", None, None, 5000, None, "r1", when+timedelta(seconds=30)),
        ("risk", 30, 40, 2000, 50, "r2", when+timedelta(seconds=60)),
    ])
    assert info == dict(attempts=3, input_tokens=40, output_tokens=60, estimated_usd=.000003,
                        retained_usd=.000005, total_usd=.000008, max_request_usd=.000006,
                        peak_rpm=2, model_latency_ms=75)


async def test_resume_and_explicit_retry_preserve_history(tmp_path, monkeypatch):
    calls = []
    async def ledger(url, run_id):
        return []
    async def evaluate(turns, records, transcript, *, model, budget):
        key = budget.request_prefix.split(":")[2]
        calls.append(key)
        if len(calls) == 2:
            raise ValueError("missing 'example' in sensitive payload")
        if len(calls) == 3:
            raise asyncio.CancelledError
    monkeypatch.setattr(g, "ledger", ledger)
    monkeypatch.setattr(g, "evaluate", evaluate)
    with pytest.raises(asyncio.CancelledError):
        await g.execute(tmp_path, budget(), None, True, False)
    assert calls == list(g.SAMPLE[:3])
    assert not await g.execute(tmp_path, budget(), None, False, False)
    assert calls[3:] == list(g.SAMPLE[2:])
    assert await g.execute(tmp_path, budget(), None, False, True)
    assert calls[6:] == [g.SAMPLE[1]]
    result = json.loads((tmp_path / "results.json").read_text())
    prior, = result["history"][g.SAMPLE[1]]
    assert (tmp_path / prior["trace"]).is_file()
    assert prior["failure"] == "missing 'example'"
    assert "sensitive" not in json.dumps(result)
    assert result["summary"]["passed"] == 5
    assert result["summary"]["first_passed"] == 4
    assert result["summary"]["retries"] == 1
    assert "4/5 completed cases passed" in (tmp_path / "report.md").read_text()


@pytest.mark.parametrize("error", [
    "LimitReached: Daily model budget reached.",
    "DailyQuotaReached: Gemini daily request limit reached (499).",
])
async def test_daily_cap_pauses_before_grading(tmp_path, monkeypatch, error):
    async def ledger(url, run_id):
        return []
    async def stop(*args, **kwargs):
        raise ValueError(error)
    monkeypatch.setattr(g, "ledger", ledger)
    monkeypatch.setattr(g, "evaluate", stop)
    with pytest.raises(SystemExit, match="Paused"):
        await g.execute(tmp_path, budget(), None, True, False)
    assert json.loads((tmp_path / "results.json").read_text())["cases"] == {}


async def test_short_sale_uses_broker_reason_without_another_model_call():
    from langchain_core.messages import AIMessage
    from tests.fakes import ScriptedChatModel, tool_call

    model = ScriptedChatModel(script=[
        tool_call("get_quote", {"ticker": "GRNF"}, "quote"),
        AIMessage("GRNF $21.47"),
        tool_call("place_paper_trade", {"ticker": "GRNF", "side": "sell", "quantity": 1}, "sell"),
        ValueError("The model should never be asked to rewrite the rejection"),
    ])
    transcript = []
    await g.evaluate(dict(g.scenarios())["short-sale/GRNF"], json.loads(g.TAPE.read_text()),
                     transcript, model=model)
    assert len(model.calls) == 3
    assert transcript[-1]["assistant"] == transcript[-1]["evidence"][0]["reason"]

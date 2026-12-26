import asyncio
import os
from datetime import date
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from paperdesk.agent.budget import Budget, LimitReached
from paperdesk.agent.pricing import pricing_for
from paperdesk.agent.graph import build_graph
from paperdesk.agent.stream import send_message
from paperdesk.config import budget_enabled
from tests.fakes import ScriptedChatModel, converse, tool_call


MODEL = "google_genai:gemini-3.6-flash"


def test_custom_prices_are_model_specific(monkeypatch):
    monkeypatch.setenv("PAPERDESK_PRICES_USD_PER_MILLION", '{"custom:example":[0.25,2]}')
    assert pricing_for("custom:example").cost(100, 10, date.today()) == 45_000
    with pytest.raises(ValueError, match="Missing or invalid"):
        pricing_for("other:example")


@pytest.mark.parametrize("name", [MODEL, "google_genai:gemini-3.8-flash"])
def test_standard_text_rates(name):
    cost = pricing_for(name).cost
    assert cost(1000, 1000, date(2026, 12, 21)) == 4_500_000
    assert cost(1000, 1000, date(2027, 1, 1)) == 9_000_000


async def test_input_and_turn_limits_prevent_model_calls():
    b = Budget("", 1, 1, 100, 0, 1, 50, pricing_for(MODEL))
    user = HumanMessage("Hello")
    with pytest.raises(LimitReached, match="Input"):
        await b.invoke(None, [user], [], [user])
    with pytest.raises(LimitReached, match="Turn"):
        await b.invoke(None, [user], [], [user, user])


async def test_partial_configuration_fails_closed(monkeypatch):
    monkeypatch.delenv("PAPERDESK_DEMO", raising=False)
    monkeypatch.setenv("PAPERDESK_MODEL", MODEL)
    monkeypatch.setenv("PAPERDESK_DAILY_BUDGET_USD", "2")
    monkeypatch.delenv("PAPERDESK_REQUEST_BUDGET_USD", raising=False)
    assert budget_enabled()
    with pytest.raises(ValueError, match="DATABASE_URL"):
        await Budget.configured(None)
    with pytest.raises(ValueError, match="REQUEST_BUDGET_USD"):
        await Budget.configured("unused")
    monkeypatch.setenv("PAPERDESK_DEMO", "1")
    assert not budget_enabled()


async def test_stream_reports_limit_without_calling_model():
    model = ScriptedChatModel(script=[])
    graph = build_graph(model, [], InMemorySaver(), budget=Budget("", 0, 0, 100, 0, 2, 1, pricing_for(MODEL)))
    events = [event async for event in send_message(graph, uuid4().hex, "Hello")]
    assert not model.calls
    assert any("Input limit" in event.get("text", "") for event in events)
    assert events[-1]["type"] == "done"


async def test_tool_budget_stops_before_approval(monkeypatch):
    async def reserve(*args):
        return uuid4()

    monkeypatch.setattr(Budget, "reserve", reserve)
    model = ScriptedChatModel(script=[tool_call("place_paper_trade", {"ticker":"NVLX","quantity":1,"side":"buy"})])
    graph = build_graph(model, [], InMemorySaver(), budget=Budget("", 1, 1, 100, 0, 2, 10000, pricing_for(MODEL)))
    result = await converse(graph, "Buy one NVLX")
    assert len(model.calls) == 1 and "Tool limit" in result["messages"][-1].text


async def test_postgres_concurrent_reservations_and_settlement(monkeypatch):
    url = os.getenv("PAPERDESK_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Requires test Postgres")
    # Keep this spending-only test independent of previous runs in the rolling window.
    monkeypatch.setattr("paperdesk.agent.rate.gemini_rpm", lambda model: None)
    monkeypatch.setenv("PAPERDESK_MODEL", MODEL)
    monkeypatch.setenv("PAPERDESK_REQUEST_BUDGET_USD", "0.05")
    monkeypatch.setenv("PAPERDESK_DAILY_BUDGET_USD", "2")
    b = await Budget.configured(url)
    import psycopg
    key = uuid4().hex
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        try:
            attempts = await asyncio.gather(b.reserve(key, 30_000_000), b.reserve(key, 30_000_000),
                                            return_exceptions=True)
            assert sum(isinstance(a, LimitReached) for a in attempts) == 1
            assert sum(isinstance(a, Exception) for a in attempts) == 1
            monkeypatch.setenv("PAPERDESK_DAILY_BUDGET_USD", "0")
            zero = await Budget.configured(url)
            with pytest.raises(LimitReached, match="Daily"):
                await zero.reserve(key, 1)
            user = HumanMessage("Hello", id=key)
            model = ScriptedChatModel(script=[AIMessage("ok", usage_metadata={
                "input_tokens": 10, "output_tokens": 5, "total_tokens": 15})])
            await b.invoke(model, [user], [], [user])
            row = await (await conn.execute(
                "SELECT input_tokens, output_tokens, model FROM paperdesk_usage WHERE request_id=%s AND latency_ms IS NOT NULL",
                (key,))).fetchone()
            assert row == (10, 5, MODEL)
        finally:
            await conn.execute("DELETE FROM paperdesk_usage WHERE request_id=%s", (key,))

@pytest.mark.parametrize("provider", ["openai", "anthropic", "custom"])
def test_provider_with_configured_prices(monkeypatch, provider):
    from paperdesk import config
    from unittest.mock import Mock
    import json

    name = provider + ":example"
    monkeypatch.setenv("PAPERDESK_MODEL", name)
    monkeypatch.setenv("PAPERDESK_DAILY_BUDGET_USD", "2")
    monkeypatch.delenv("PAPERDESK_DEMO", raising=False)
    monkeypatch.setenv("PAPERDESK_PRICES_USD_PER_MILLION", json.dumps({name: [1, 4]}))
    factory = Mock()
    monkeypatch.setattr(config, "init_chat_model", factory)
    config.load_model(output_limit=500)
    factory.assert_called_once_with(name, max_tokens=500, max_retries=0)
    assert pricing_for(name).cost(10, 20, date.today()) == 90_000


def test_custom_prices_override_defaults(monkeypatch):
    monkeypatch.setenv("PAPERDESK_PRICES_USD_PER_MILLION", '{"google_genai:gemini-3.6-flash":[1,2]}')
    assert pricing_for(MODEL).cost(10, 20, date.today()) == 50_000


def test_flash_lite_pricing_and_rate(monkeypatch):
    from paperdesk.agent.rate import gemini_rpm
    name = "google_genai:gemini-3.5-flash-lite"
    monkeypatch.delenv("PAPERDESK_GEMINI_RPM", raising=False)
    monkeypatch.delenv("PAPERDESK_PRICES_USD_PER_MILLION", raising=False)
    assert pricing_for(name).cost(1000, 1000, date.today()) == 2_800_000
    assert gemini_rpm(name) == 10
    assert gemini_rpm("openai:example") is None
    monkeypatch.setenv("PAPERDESK_GEMINI_RPM", "0")
    with pytest.raises(ValueError, match="positive"):
        gemini_rpm(name)


async def test_gemini_shared_rolling_window(monkeypatch):
    import psycopg
    from psycopg.conninfo import make_conninfo
    from paperdesk.agent.rate import RateLimited, admit_unbudgeted
    url = os.getenv("PAPERDESK_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Requires test Postgres")
    monkeypatch.setenv("PAPERDESK_MODEL", "google_genai:gemini-3.5-flash-lite")
    monkeypatch.setenv("PAPERDESK_REQUEST_BUDGET_USD", "0.05")
    monkeypatch.setenv("PAPERDESK_DAILY_BUDGET_USD", "2")
    monkeypatch.setenv("PAPERDESK_GEMINI_RPM", "10")
    monkeypatch.delenv("PAPERDESK_GEMINI_USAGE_SNAPSHOT", raising=False)
    monkeypatch.setenv("PAPERDESK_GEMINI_RPD", "12")
    schema = "rpm_" + uuid4().hex
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        await conn.execute(f"CREATE SCHEMA {schema}")
        try:
            await conn.execute(f"SET search_path TO {schema}")
            isolated = make_conninfo(url, options=f"-c search_path={schema}")
            chat = await Budget.configured(isolated)
            monkeypatch.setenv("PAPERDESK_MODEL", MODEL)
            other = await Budget.configured(isolated)
            results = await asyncio.gather(*(
                (chat if i % 2 else other).reserve(str(i), 1) for i in range(14)
            ), return_exceptions=True)
            assert sum(isinstance(r, RateLimited) for r in results) == 4
            with pytest.raises(RateLimited, match="10 requests per minute"):
                await admit_unbudgeted(isolated, 10)
            fake = ScriptedChatModel(script=[])
            user = HumanMessage("Hello", id="extra")
            with pytest.raises(RateLimited):
                await chat.invoke(fake, [user], [], [user])
            assert not fake.calls
            assert (await (await conn.execute("SELECT count(*),sum(charge_nano) FROM paperdesk_usage")).fetchone()) == (10, 10)
            await conn.execute("""UPDATE paperdesk_gemini_requests SET started=clock_timestamp()-interval '61 seconds'
                                  WHERE ctid=(SELECT ctid FROM paperdesk_gemini_requests LIMIT 1)""")
            await chat.reserve("new", 1)
            with pytest.raises(RateLimited):
                await other.reserve("blocked", 1)
            from paperdesk.agent.rate import DailyQuotaReached
            # Eleven admissions already count today, even after the minute expires.
            # Keep test timestamps inside today's window even just after midnight.
            await conn.execute("UPDATE paperdesk_gemini_requests SET started=clock_timestamp()")
            final = await asyncio.gather(*(admit_unbudgeted(isolated, 20) for _ in range(4)), return_exceptions=True)
            assert sum(isinstance(r, DailyQuotaReached) for r in final) == 3
            with pytest.raises(DailyQuotaReached):
                await chat.reserve("blocked_daily", 1)
            assert (await (await conn.execute("SELECT count(*) FROM paperdesk_usage")).fetchone()) == (11,)
        finally:
            await conn.execute(f"DROP SCHEMA {schema} CASCADE")


async def test_local_gemini_window_waits_for_expiry(monkeypatch):
    from collections import deque
    from types import SimpleNamespace
    from paperdesk.agent import rate
    clock = [0]
    async def sleep(delay):
        clock[0] += delay
    monkeypatch.setattr(rate, "_local", deque())
    monkeypatch.setattr(rate, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(rate, "asyncio", SimpleNamespace(sleep=sleep))
    await rate.admit_unbudgeted(None, 1)
    clock[0] = 59
    with pytest.raises(rate.RateLimited, match="Retry after 1s"):
        await rate.admit_unbudgeted(None, 1)
    await rate.admit_unbudgeted(None, 1, wait=True)
    assert clock[0] == 60


@pytest.mark.parametrize("stamp,reset", [
    ("2026-12-26T04:12:18+00:00", "2026-12-26T08:00:00+00:00"),
    ("2026-06-10T20:00:00+00:00", "2026-06-11T07:00:00+00:00"),
])
def test_gemini_snapshot_expires_at_pacific_midnight(monkeypatch, stamp, reset):
    from datetime import datetime, timedelta
    from paperdesk.agent.rate import daily_window
    monkeypatch.setenv("PAPERDESK_GEMINI_RPD", "499")
    monkeypatch.setenv("PAPERDESK_GEMINI_USAGE_SNAPSHOT", stamp + ",445")
    boundary = datetime.fromisoformat(reset)
    assert daily_window(boundary - timedelta(seconds=1)) == (499, datetime.fromisoformat(stamp), 445)
    assert daily_window(boundary) == (499, boundary, 0)


async def test_54_remaining_then_stop_without_wait(monkeypatch):
    from collections import deque
    from datetime import datetime, timezone
    from paperdesk.agent import rate
    monkeypatch.setenv("PAPERDESK_GEMINI_USAGE_SNAPSHOT", datetime.now(timezone.utc).isoformat() + ",445")
    monkeypatch.setenv("PAPERDESK_GEMINI_RPD", "499")
    monkeypatch.setattr(rate, "_local", deque())
    monkeypatch.setattr(rate, "_local_day", deque())
    for _ in range(54):
        await rate.admit_unbudgeted(None, 100)
    with pytest.raises(rate.DailyQuotaReached, match="499"):
        await rate.admit_unbudgeted(None, 100, wait=True)
    assert len(rate._local_day) == 54

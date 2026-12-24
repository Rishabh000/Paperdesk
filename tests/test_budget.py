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

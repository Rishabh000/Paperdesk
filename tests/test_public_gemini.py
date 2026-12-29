"""Public Gemini must have a ledger and use the same approval gate for everyone."""
import asyncio
import os
from dataclasses import replace
from uuid import uuid4

import httpx
import psycopg
import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from docker.render_start import gemini_settings
from paperdesk import config
from paperdesk.agent import monitor, rate
from paperdesk.agent.budget import Budget, SpendLimit
from paperdesk.agent.graph import build_graph
from paperdesk.agent.pricing import LITE, pricing_for
from paperdesk.api import auth
from paperdesk.api.server import create_app
from tests.fakes import ScriptedChatModel
from tests.test_api import parse_sse


def settings(monkeypatch):
    monkeypatch.setenv("PAPERDESK_DEMO", "1")
    monkeypatch.setenv("PAPERDESK_PUBLIC_GEMINI", "1")
    monkeypatch.setenv("PAPERDESK_MODEL", LITE)
    monkeypatch.setenv("GOOGLE_API_KEY", "fake-test-key")
    monkeypatch.setenv("PAPERDESK_MONTHLY_BUDGET_USD", "10")
    monkeypatch.setenv("PAPERDESK_REQUEST_BUDGET_USD", "0.05")
    monkeypatch.setenv("PAPERDESK_DAILY_BUDGET_USD", "2")
    monkeypatch.setenv("PAPERDESK_PROFILE_RPD", "20")


def test_public_provider_requires_explicit_switch_and_key(monkeypatch):
    settings(monkeypatch)
    assert config.budget_enabled()
    assert gemini_settings()["PAPERDESK_MODEL"] == LITE
    with pytest.raises(ValueError, match="ledger"):
        config.load_model()
    monkeypatch.delenv("GOOGLE_API_KEY")
    with pytest.raises(SystemExit):
        gemini_settings()
    monkeypatch.delenv("PAPERDESK_PUBLIC_GEMINI")
    assert gemini_settings() == {}
    assert not config.budget_enabled()
    assert config.load_model()._llm_type == "paperdesk-demo"


async def test_guests_and_google_use_the_same_provider_with_distinct_quotas(monkeypatch):
    settings(monkeypatch)
    prefixes = []

    async def reserve(self, key, amount):
        prefixes.append(self.request_prefix)
        return uuid4()

    async def session(token):
        return ("account-id", "test@example.test") if token == "logged-in" else None

    login = auth.GoogleLogin("id", "secret", "https://test", None)
    monkeypatch.setattr(login, "session", session)
    monkeypatch.setattr(auth, "configured", lambda: login)
    monkeypatch.setattr(Budget, "reserve", reserve)
    model = ScriptedChatModel(script=[AIMessage("provider response")], loop=True)
    budget = Budget("", 1, 1, 100, 5, 20, 20000, pricing_for(LITE), profile_rpd=20)
    graph = build_graph(model, [], InMemorySaver(), budget=budget)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(graph)), base_url="https://test") as c:
        for signed_in in (False, True):
            if signed_in:
                c.cookies.set(auth.SESSION, "logged-in")
            response = await c.post("/api/chat", json={"thread_id": uuid4().hex, "message": "Hello"})
            assert "provider response" in response.text
            assert "fake-test-key" not in response.text
    assert len(model.calls) == 2 and len(set(prefixes)) == 2
    assert prefixes[1] == "public:" + monitor.opaque("account-id") + ":"


@pytest.mark.parametrize("failure,reason,fragment", [
    (SpendLimit("private", reason="request_budget"), "request_budget", "shorter question"),
    (SpendLimit("private", reason="daily_budget"), "daily_budget", "daily budget"),
    (SpendLimit("private", reason="monthly_budget"), "monthly_budget", "first of the month"),
    (SpendLimit("private", reason="workspace_daily"), "workspace_daily", "workspace used"),
    (rate.RateLimited(10, 2), "minute", "in a minute"),
    (rate.DailyQuotaReached(), "shared_daily", "Pacific time"),
    (type("ProviderQuota", (Exception,), {"code": 429})("private"), "google_quota", "429"),
    (type("ProviderBusy", (Exception,), {"code": 503})("private"), "google_service", "server error"),
])
async def test_budget_fallback_without_provider_call(monkeypatch, failure, reason, fragment):
    settings(monkeypatch)

    async def refuse(*args):
        raise failure

    monkeypatch.setattr(Budget, "reserve", refuse)
    model = ScriptedChatModel(script=[])
    budget = Budget("", 1, 1, 100, 5, 20, 20000, pricing_for(LITE), profile_rpd=20)
    graph = build_graph(model, [], InMemorySaver(), budget=budget)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(graph)), base_url="https://test") as c:
        result = await c.post("/api/chat", json={"thread_id": uuid4().hex, "message": "Hello"})
        assert "Rules-based reply" in result.text and not model.calls
        assert fragment in result.text and "private" not in result.text
        trace = await c.get("/api/traces/" + result.headers["x-run-id"])
        assert any(s.get("fallback_reason") == reason for s in trace.json()["steps"])
        assert "private" not in trace.text
        assert parse_sse(result.text)[-1]["type"] == "done"


async def test_profile_and_monthly_caps_are_atomic(monkeypatch):
    db = os.getenv("PAPERDESK_TEST_DATABASE_URL")
    if not db:
        pytest.skip("Requires test Postgres")
    settings(monkeypatch)
    monkeypatch.setattr(rate, "gemini_rpm", lambda _: None)
    prefix = uuid4().hex
    budget = replace(await Budget.configured(db), profile_rpd=1, request_prefix=prefix)
    async with await psycopg.AsyncConnection.connect(db, autocommit=True) as conn:
        try:
            results = await asyncio.gather(*(budget.reserve(prefix + str(n), 1000) for n in range(2)),
                                           return_exceptions=True)
            assert sum(isinstance(r, SpendLimit) for r in results) == 1
            other = replace(budget, request_prefix=prefix+"other:")
            with pytest.raises(SpendLimit, match="Monthly"):
                await replace(other, monthly=0).reserve(other.request_prefix+"1", 1000)
            await other.reserve(other.request_prefix+"2", 1000)
        finally:
            await conn.execute("DELETE FROM paperdesk_usage WHERE starts_with(request_id, %s)", (prefix,))


async def test_reason_survives_tool_call_then_next_turn_tries_gemini(monkeypatch):
    from langchain_core.tools import tool

    @tool
    def get_quote(ticker: str):
        """Get a synthetic quote."""
        return dict(ticker=ticker, price=10, name="Test", change=1, change_pct=1,
                    day_low=9, day_high=11, as_of="2026-12-29")

    settings(monkeypatch)
    attempts = []

    async def reserve(*args):
        attempts.append(True)
        if len(attempts) == 1:
            raise rate.RateLimited(10, 3)
        return uuid4()

    monkeypatch.setattr(Budget, "reserve", reserve)
    model = ScriptedChatModel(script=[AIMessage("provider recovered")])
    budget = Budget("", 1, 1, 100, 5, 20, 20000, pricing_for(LITE), profile_rpd=20)
    graph = build_graph(model, [get_quote], InMemorySaver(), budget=budget)
    thread = uuid4().hex
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(graph)), base_url="https://test") as c:
        first = await c.post("/api/chat", json={"thread_id": thread, "message": "Quote NVLX"})
        assert "in a minute" in first.text and "tool_end" in first.text and not model.calls
        second = await c.post("/api/chat", json={"thread_id": thread, "message": "Hello"})
        assert "provider recovered" in second.text and "Rules-based" not in second.text

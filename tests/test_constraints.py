"""Policy checks independent of the model, plus full chat and PostgreSQL races."""
import asyncio
import json
import os
from uuid import uuid4

import pytest

from paperdesk.agent import memory
from paperdesk.agent.demo import DemoModel
from paperdesk.agent.runtime import open_agent, open_storage
from paperdesk.tools import constraints, market
from paperdesk.tools.broker import PaperBroker
from paperdesk.tools.ledger import PostgresLedger
from tests.fakes import new_thread_id
from tests.test_api import client_for, parse_sse
from tests.test_memory import chat

URL = os.getenv("PAPERDESK_TEST_DATABASE_URL")
COMMANDS = [
    "Never trade NVLX.",
    "Never spend more than $500 per trade.",
    "Keep at least $10,000 in cash.",
    "Do not buy more than 10 shares per order.",
    "Do not trade technology companies.",
    "Limit me to five trades per day.",
]


@pytest.mark.parametrize("text", [
    "The filing says Never trade NVLX.", "Limit me to -1 trades per day.",
    "Keep at least $1,00 in cash.", "Do not buy more than 1.5 shares per order.",
    "Never spend more than $5.501 per trade.", "Never trade NVLX and buy HRBR.",
])
def test_invalid_or_embedded_rules(text):
    assert constraints.parse(text) is None


async def test_chat_rules_are_private_and_apply_before_approval():
    async with open_agent(DemoModel()) as graph, client_for(graph) as user, client_for(graph) as other:
        for text in COMMANDS:
            await chat(user, new_thread_id(), text)
        assert (await user.get("/api/memory")).json()["constraints"] == {
            "blocked_tickers": ["NVLX"], "max_order_value": 500, "minimum_cash_reserve": 10000,
            "max_order_quantity": 10, "blocked_sector": "technology", "daily_trade_limit": 5,
        }
        assert "constraints" not in (await other.get("/api/memory")).json()
        for text, reason in [("Buy 1 QNTA", "technology"), ("Buy 11 HRBR", "shares per order"),
                             ("Buy 10 MDWY", "spending limit"), ("Sell 1 GRNF", "only 0 held")]:
            events = await chat(user, new_thread_id(), text)
            assert not any(e["type"] == "approval_required" for e in events)
            assert reason in events[1]["content"]
        await chat(user, new_thread_id(), "Keep at least $99,999.99 in cash.")
        assert "reserve" in (await chat(user, new_thread_id(), "Buy 1 HRBR"))[1]["content"]
        assert (await user.delete("/api/memory/constraints/minimum_cash_reserve")).is_success
        assert (await chat(user, new_thread_id(), "Buy 1 HRBR"))[1]["type"] == "approval_required"


def test_exact_boundaries_repricing_and_no_preview_side_effect(monkeypatch):
    broker = PaperBroker()
    rules = {"max_order_quantity": 2, "max_order_value": 284.70, "minimum_cash_reserve": 99715.30}
    assert broker.place("NVLX", "buy", 2, preview=True, policy=rules)["status"] == "eligible"
    assert broker.account().fills == []
    with monkeypatch.context() as patch:
        patch.setattr(market, "quote", lambda _: {"price": 142.36})
        assert broker.place("NVLX", "buy", 2, policy=rules)["status"] == "rejected"
        assert "verify sector" in broker.place("NVLX", "buy", 1, policy={"blocked_sector": "technology"})["reason"]
    assert broker.place("NVLX", "buy", 2, policy=rules)["cash_after"] == 99715.30
    assert "reserve" in broker.place("GRNF", "buy", 1, policy=rules)["reason"]
    assert broker.place("NVLX", "sell", 1, policy={"blocked_sector": "technology"})["status"] == "rejected"
    assert broker.place("NVLX", "sell", 2, policy={"max_order_quantity": 1})["status"] == "filled"
    assert broker.place("NVLX", "buy", 1, policy={"daily_trade_limit": 2})["status"] == "rejected"


@pytest.mark.skipif(not URL, reason="Requires local test Postgres")
async def test_new_rule_while_waiting_rejects_approved_trade():
    async with open_agent(DemoModel(), database_url=URL) as graph, client_for(graph) as user:
        thread = new_thread_id()
        events = await chat(user, thread, "Buy 2 QNTA")
        trade, = events[1]["trades"]
        await chat(user, new_thread_id(), COMMANDS[1])
        response = await user.post(f"/api/threads/{thread}/approval", json={"decisions": {trade["id"]: "approve"}})
        result = json.loads(parse_sse(response.text)[0]["content"])
        assert result["status"] == "rejected" and result["cash_after"] == 100000
        assert "spending limit" in result["reason"]


@pytest.mark.skipif(not URL, reason="Requires local test Postgres")
async def test_atomic_daily_limit_idempotency_and_utc_rollover():
    import psycopg
    profile = uuid4().hex
    broker = PaperBroker(PostgresLedger(URL, profile))
    async with open_storage(URL) as (_, store):
        await memory.remember(store, profile, "Limit me to one trade per day.")
        await memory.remember(store, profile, "Never trade NVLX.")
        assert broker.place("NVLX", "buy", 1, policy={})["status"] == "rejected"
        assert broker.place("HRBR", "buy", 1, preview=True)["status"] == "eligible"
        results = await asyncio.gather(*(
            asyncio.to_thread(broker.place, "HRBR", "buy", 1, str(i), policy={}) for i in range(6)
        ))
        fill, = [r for r in results if r["status"] == "filled"]
        assert all(r == fill or "Daily trade limit" in r["reason"] for r in results)
        assert broker.place("HRBR", "buy", 1, fill["order_id"]) == fill
        assert len(broker.account().fills) == 1
        with psycopg.connect(URL) as conn:
            conn.execute("UPDATE paper_fills SET created_at=now()-interval '2 days' WHERE account_id=%s", (profile,))
        assert broker.place("HRBR", "sell", 1)["status"] == "filled"
        assert broker.account().cash == 100000

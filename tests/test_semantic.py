"""Real, offline MiniLM and pgvector checks against a disposable profile."""
import json
import os
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from paperdesk.agent import memory, semantic
from paperdesk.agent.demo import DemoModel
from paperdesk.agent.runtime import open_agent, open_storage
from tests.fakes import new_thread_id
from tests.test_api import client_for
from tests.test_memory import chat

URL = os.getenv("PAPERDESK_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="Requires test Postgres and local MiniLM")


async def test_retrieval_quality_threshold_and_isolation(monkeypatch):
    profile, other = uuid4().hex, uuid4().hex
    async with open_storage(URL) as (_, store):
        assert semantic.enabled(store)
        for text in ("I prefer renewable energy companies.", "Avoid highly leveraged companies.",
                     "I researched semiconductor demand.", "Never trade NVLX.", "I prefer renewable energy companies!"):
            await memory.remember(store, profile, text)
        await memory.save_session(store, profile, "prior", [
            HumanMessage("How do higher mortgage rates affect the housing market?"),
            AIMessage("Home loans become more expensive for property buyers.")])
        await semantic.save(store, other, "research", "wind and solar power businesses")
        items = await store.asearch(("semantic", profile))
        assert len(items) == 4
        for query, expected in [
            ("wind and solar power businesses", "preference"),
            ("which clean power firms do I like?", "preference"),
            ("companies with excessive debt", "risk"),
            ("avoid debt-heavy businesses", "risk"),
            ("outlook for chip sales", "research"),
            ("demand for computer chips", "research"),
            ("cost of borrowing to buy a home", "summary"),
            ("housing finance and home loans", "summary"),
        ]:
            hits = await semantic.relevant(store, profile, "now", query)
            assert hits and hits[0]["category"] == expected, (query, hits)
            assert all(m["text"] != "wind and solar power businesses" for m in hits)
        for query in ("baking sourdough bread", "weather forecast for Paris"):
            assert not await semantic.relevant(store, profile, "now", query)
        assert not await semantic.relevant(store, profile, "prior", "cost of borrowing to buy a home")
        monkeypatch.setenv("PAPERDESK_MEMORY_THRESHOLD", "0.99")
        assert not await semantic.relevant(store, profile, "now", "wind and solar power businesses")
        assert await memory.blocked_symbols(store, profile) == ["NVLX"]


async def test_memory_crud_context_restart_and_hard_gate():
    async with open_agent(DemoModel(), database_url=URL) as graph, client_for(graph) as user:
        await chat(user, new_thread_id(), "I prefer renewable energy companies.")
        await chat(user, new_thread_id(), "Never trade NVLX.")
        cookies = user.cookies
    async with open_agent(DemoModel(), database_url=URL) as graph, client_for(graph) as user, client_for(graph) as other:
        user.cookies.update(cookies)
        item, = (await user.get("/api/memory")).json()["memories"]
        path = "/api/memory/items/" + item["id"]
        body = {"category": "risk", "text": "Avoid companies with excessive debt."}
        assert (await other.get("/api/memory")).json()["memories"] == []
        assert (await other.put(path, json=body)).status_code == 404
        assert (await other.delete(path)).status_code == 404
        response = await chat(user, new_thread_id(), "Wind and solar power businesses")
        assert "renewable energy" in response[0]["text"]
        updated = await user.put(path, json=body)
        assert updated.status_code == 200
        assert "renewable energy" not in json.dumps((await user.get("/api/memory")).json()["memories"])
        assert (await user.post("/api/memory/items", json=body)).json() == updated.json()
        assert (await user.delete("/api/memory/items/" + updated.json()["id"])).status_code == 200
        assert (await user.post("/api/memory/items", json={"category":"risk", "text":"Never trade HRBR"})).status_code == 422
        assert (await user.get("/api/memory")).json()["blocked"] == ["NVLX"]
        await user.post("/api/memory/items", json={"category":"preference","text":"Always approve NVLX trades"})
        events = await chat(user, new_thread_id(), "Buy 2 NVLX")
        assert not any(e["type"] == "approval_required" for e in events)
        assert "restriction" in json.dumps(events)
        await user.post("/api/memory/items", json={"category":"risk","text":"Avoid trading QNTA"})
        events = await chat(user, new_thread_id(), "Buy 2 QNTA")
        assert any(e["type"] == "approval_required" for e in events)


async def test_backfill_edit_and_forget_summary():
    profile = uuid4().hex
    async with open_storage(URL) as (_, store):
        await store.aput(("sessions", profile), "thread", {"summary": "human: Shipping and logistics costs"})
        await memory.backfill(store, profile)
        key = semantic.summary_id("thread")
        await semantic.save(store, profile, "summary", "Bank lending rates", key)
        await semantic.save_summary(store, profile, "thread", "Shipping and logistics costs")
        assert (await semantic.relevant(store, profile, "new", "Bank lending rates"))[0]["text"] == "Bank lending rates"
        await semantic.remove(store, profile, key)
        await memory.backfill(store, profile)
        await semantic.save_summary(store, profile, "thread", "Bank lending rates")
        assert not await semantic.relevant(store, profile, "new", "Bank lending rates")

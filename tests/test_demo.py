import json

import pytest
from fastapi import HTTPException
from langchain_core.messages import HumanMessage

from paperdesk.agent import notes
from paperdesk.agent.demo import DemoModel, reply
from paperdesk.agent.runtime import open_agent
from tests.fakes import new_thread_id
from tests.test_api import client_for, parse_sse


async def test_demo_research_and_approval(monkeypatch):
    filed = []
    async def send(profile, body=None):
        filed.append((profile, body))
        return {"filed": True}

    monkeypatch.setattr(notes, "send", send)
    thread = new_thread_id()
    path = f"/api/threads/{thread}"
    async with open_agent(DemoModel()) as graph, client_for(graph) as client, client_for(graph) as other:
        assert (await client.post(path + "/notes")).status_code == 409
        await client.post("/api/chat", json={"thread_id": thread, "message": "NVLX risks"})
        assert (await other.post(path + "/notes")).status_code == 404
        assert (await client.post(path + "/notes")).status_code == 200
        assert len(filed) == 1 and "[NVLX-10K" in filed[0][1]
        response = await client.post("/api/chat", json={"thread_id": thread, "message": "Buy 2 QNTA"})
        trade = parse_sse(response.text)[1]["trades"][0]
        assert (await client.post(path + "/notes")).status_code == 409
        response = await client.post(path + "/approval", json={"decisions": {trade["id"]: "approve"}})
        assert json.loads(parse_sse(response.text)[0]["content"])["position_after"] == 2
        assert (await client.post(path + "/notes")).status_code == 409


def test_demo_requires_explicit_order():
    for message in ("Don't buy 2 NVLX", "Sell HRBR", "Should I buy 10 QNTA?"):
        assert not reply(HumanMessage(message)).tool_calls


async def test_rate_limit_cannot_be_reset_by_dropping_cookie(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr("paperdesk.api.server.time", SimpleNamespace(monotonic=lambda: 1234))
    monkeypatch.setenv("PAPERDESK_DEMO", "1")
    async with open_agent(DemoModel()) as graph, client_for(graph) as client:
        for _ in range(60):
            client.cookies.clear()
            assert (await client.get("/api/memory")).status_code == 200
        assert (await client.get("/api/memory")).status_code == 429
        assert (await client.get("/api/health")).status_code == 200


async def test_notes_service_missing(monkeypatch):
    monkeypatch.delenv("PAPERDESK_NOTES_URL", raising=False)
    with pytest.raises(HTTPException) as error:
        await notes.send("unused")
    assert error.value.status_code == 503

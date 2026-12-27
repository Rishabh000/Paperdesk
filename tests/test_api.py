"""The HTTP layer: request validation and the server-sent event stream."""

import json

import httpx
from langchain_core.messages import AIMessage

from paperdesk.agent.runtime import open_agent
from paperdesk.api.server import create_app
from tests.fakes import ScriptedChatModel, new_thread_id, tool_call


def parse_sse(body: str) -> list[dict]:
    return [json.loads(block[len("data: "):]) for block in body.strip().split("\n\n")]


def client_for(graph) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=create_app(graph))
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def test_chat_streams_events_for_a_tool_using_turn():
    model = ScriptedChatModel(
        script=[tool_call("search_filings", {"query": "dividend", "ticker": "GRNF"}), AIMessage("They cut it by 20%.")]
    )
    async with open_agent(model) as graph, client_for(graph) as client:
        response = await client.post(
            "/api/chat", json={"thread_id": new_thread_id(), "message": "Did GRNF change its dividend?"}
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(response.text)
    assert [e["type"] for e in events] == ["tool_start", "tool_end", "token", "done"]
    assert json.loads(events[1]["content"])["results"][0]["id"] == "GRNF-10Q-2026Q3-mdna-1"


async def test_chat_passes_prior_turns_to_the_model():
    model = ScriptedChatModel(script=[AIMessage("A synthetic company."), AIMessage("Yes.")])
    thread = new_thread_id()
    async with open_agent(model) as graph, client_for(graph) as client:
        for message in ("What is NVLX?", "Is it in the fixture?"):
            response = await client.post("/api/chat", json={"thread_id": thread, "message": message})
            assert response.status_code == 200

    sent = model.calls[1]
    assert [m.type for m in sent] == ["system", "human", "ai", "human"]


async def test_chat_rejects_bad_requests():
    model = ScriptedChatModel(script=[])
    async with open_agent(model) as graph, client_for(graph) as client:
        for body in (
            {"thread_id": new_thread_id(), "message": ""},
            {"thread_id": "short", "message": "hello"},
            {"messages": [{"role": "assistant", "content": "hi"}]},
            {"thread_id": new_thread_id(), "message": "x" * 5000},
        ):
            assert (await client.post("/api/chat", json=body)).status_code == 422
    assert model.calls == []


async def test_pending_trade_only_accepts_a_matching_decision():
    call_id = new_thread_id()  # hex IDs also look like LangGraph interrupt IDs
    trade = tool_call("place_paper_trade", {"ticker": "QNTA", "side": "buy", "quantity": 1}, call_id)
    model = ScriptedChatModel(script=[trade, AIMessage("Declined.")])
    thread = new_thread_id()
    path = f"/api/threads/{thread}"
    body = {"thread_id": thread, "message": "Buy one QNTA"}
    async with open_agent(model) as graph, client_for(graph) as client:
        await client.post("/api/chat", json=body)
        assert (await client.get(path)).json()["pending_approval"]["trades"][0]["id"] == call_id
        assert (await client.post("/api/chat", json=body)).status_code == 409
        assert (await client.post(path + "/resume")).status_code == 409
        stale = await client.post(path + "/approval", json={"decisions": {"stale": "approve"}})
        assert stale.status_code == 422
        response = await client.post(path + "/approval", json={"decisions": {call_id: "reject"}})
        assert parse_sse(response.text)[0]["declined"]
        assert not (await client.get(path)).json()["pending_approval"]


async def test_health_and_index_page():
    model = ScriptedChatModel(script=[])
    async with open_agent(model) as graph, client_for(graph) as client:
        health = await client.get("/api/health")
        page = await client.get("/")

    assert health.json() == {"status": "ok"}
    assert page.status_code == 200
    assert "<title>Paperdesk</title>" in page.text


async def test_results_and_seekable_walkthrough():
    from paperdesk.agent.graph import build_graph
    from langgraph.checkpoint.memory import InMemorySaver

    graph = build_graph(ScriptedChatModel(script=[]), [], InMemorySaver())
    async with client_for(graph) as client:
        page = (await client.get("/")).text
        for name in ("app.js", "app.css", "dm-sans.woff2", "plane.svg"):
            assert f"/assets/{name}" in page
            asset = await client.get("/assets/" + name)
            assert asset.status_code == 200 and asset.content
        assert "/results" in (await client.get("/assets/app.js")).text
        dashboard = (await client.get("/api/demo")).json()
        prices = {stock["ticker"]: stock["price"] for stock in dashboard["watchlist"]}
        assert prices == {"NVLX": 142.35, "HRBR": 38.12, "GRNF": 21.47, "MDWY": 76.58, "QNTA": 264.90}
        report = await client.get("/results")
        assert report.status_code == 200
        assert "Offline replay" in report.text and "__DATA__" not in report.text
        assert "__GEMINI_" not in report.text
        assert "Gemini 3.5 Flash-Lite" in report.text
        assert "74/75" in report.text and "98.67%" in report.text
        assert "After one targeted retry</dt><dd>75/75" in report.text
        assert 'src="/demo.mp4"' in report.text
        video = await client.get("/demo.mp4", headers={"Range": "bytes=0-31"})
        assert video.status_code == 206 and video.headers["content-type"] == "video/mp4"
        assert video.content[4:8] == b"ftyp"
        captions = await client.get("/demo.vtt")
        assert captions.text.startswith("WEBVTT") and "00:02:00.000" in captions.text
        assert (await client.get("/demo.jpg")).headers["content-type"] == "image/jpeg"

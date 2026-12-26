from langchain_core.messages import AIMessage

from paperdesk.agent.runtime import open_agent
from tests.fakes import ScriptedChatModel, new_thread_id, tool_call
from tests.test_api import client_for, parse_sse


def order():
    return tool_call("place_paper_trade", {"ticker": "qnta", "side": "buy", "quantity": 2})


async def chat(client, thread, message):
    response = await client.post("/api/chat", json={"thread_id": thread, "message": message})
    assert response.status_code == 200
    events = parse_sse(response.text)
    assert not any(e["type"] == "error" for e in events), events
    return events


async def test_cross_session_constraint_blocks_tool_and_stays_private():
    model = ScriptedChatModel(script=[order(), AIMessage("Blocked.")])
    first = new_thread_id()
    async with open_agent(model) as graph, client_for(graph) as client, client_for(graph) as other:
        confirmation = await chat(client, first, "Never trade QNTA.")
        assert confirmation[0]["text"] == "QNTA blocked." and not model.calls
        events = await chat(client, new_thread_id(), "Buy two QNTA")
        assert "blocked_tickers" in model.calls[0][0].text
        assert "QNTA blocked." in model.calls[0][0].text
        assert [e["type"] for e in events] == ["tool_start", "tool_end", "token", "done"]
        assert events[1]["is_error"] and "restriction" in events[1]["content"]
        assert (await other.get("/api/memory")).json() == {"blocked": [], "sessions": []}
        assert (await other.get(f"/api/threads/{first}")).status_code == 404
        assert (await client.get("/api/memory")).json()["blocked"] == ["QNTA"]
        await client.delete("/api/memory/blocked/QNTA")
        assert (await client.get("/api/memory")).json()["blocked"] == []


async def test_block_added_while_approval_is_pending():
    model = ScriptedChatModel(script=[order(), AIMessage("Blocked.")])
    thread = new_thread_id()
    async with open_agent(model) as graph, client_for(graph) as client:
        assert (await chat(client, thread, "Buy two QNTA"))[1]["type"] == "approval_required"
        await chat(client, new_thread_id(), "Do not trade QNTA")
        response = await client.post(f"/api/threads/{thread}/approval", json={"decisions": {"call-1": "approve"}})
        result = parse_sse(response.text)[0]
        assert result["is_error"] and "restriction" in result["content"]


async def test_old_turns_summarized_without_losing_transcript():
    model = ScriptedChatModel(script=[AIMessage("ok")] * 5)
    thread = new_thread_id()
    async with open_agent(model) as graph, client_for(graph) as client:
        for i in range(5):
            await chat(client, thread, f"question {i}")
        sent = model.calls[-1]
        assert "older_turns" in sent[0].text and "question 0" in sent[0].text
        assert sent[1].text == "question 1"
        assert len((await client.get(f"/api/threads/{thread}")).json()["items"]) == 10

"""Run only against a dedicated test database. Never use the live demo account."""

import json
import os
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage

from paperdesk.agent.runtime import open_agent
from tests.fakes import ScriptedChatModel, new_thread_id, tool_call
from tests.test_api import client_for, parse_sse

URL = os.getenv("PAPERDESK_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="Set PAPERDESK_TEST_DATABASE_URL for restart tests")


async def test_restart_preserves_approval_fill_and_memory():
    ticker = "QNTA"
    thread = new_thread_id()
    path = f"/api/threads/{thread}"
    trade = tool_call("place_paper_trade", {"ticker": ticker, "side": "buy", "quantity": 1}, uuid4().hex)
    model = ScriptedChatModel(script=[trade])
    async with open_agent(model, database_url=URL) as graph, client_for(graph) as client:
        await client.post("/api/chat", json={"thread_id": new_thread_id(), "message": "Never trade NVLX"})
        response = await client.post("/api/chat", json={"thread_id": thread, "message": "Buy one QNTA"})
        assert parse_sse(response.text)[1]["type"] == "approval_required"
        trace_path = "/api/traces/" + response.headers["x-run-id"]
        cookies = client.cookies

    model = ScriptedChatModel(script=[ValueError("interrupted after fill")])
    async with open_agent(model, database_url=URL) as graph, client_for(graph) as client:
        client.cookies.update(cookies)
        saved = (await client.get(trace_path)).json()
        assert saved["status"] == "awaiting_approval" and saved["steps"]
        memory = (await client.get("/api/memory")).json()
        assert memory["blocked"] == ["NVLX"] and "NVLX blocked." in memory["sessions"][0]["summary"]
        pending = (await client.get(path)).json()["pending_approval"]
        call = pending["trades"][0]["id"]
        response = await client.post(path + "/approval", json={"decisions": {call: "approve"}})
        events = parse_sse(response.text)
        assert events[0]["type"] == "tool_end", events
        assert json.loads(events[0]["content"])["status"] == "filled"
        assert events[1]["type"] == "error"

    model = ScriptedChatModel(script=[AIMessage("Filled.")])
    async with open_agent(model, database_url=URL) as graph, client_for(graph) as client:
        client.cookies.update(cookies)
        assert (await client.get(path)).json()["unfinished"]
        response = await client.post(path + "/resume")
        assert [e["type"] for e in parse_sse(response.text)] == ["token", "done"]
        resumed = (await client.get("/api/traces/" + response.headers["x-run-id"])).json()
        assert resumed["action"] == "resume" and resumed["status"] == "completed"
        assert not (await client.get(path)).json()["unfinished"]
        assert (await client.post(path + "/resume")).status_code == 409
        assert "NVLX" in model.calls[0][0].text


async def test_hard_kill_during_model_call_resumes_after_tool():
    """Kill the Python worker with a completed quote and an in-flight model call."""
    import asyncio
    import sys

    from paperdesk.agent import stream

    thread = new_thread_id()
    worker = """
import asyncio, os, sys
from langchain_core.messages import AIMessage
from paperdesk.agent import stream
from paperdesk.agent.runtime import open_agent
from tests.fakes import ScriptedChatModel, tool_call

async def main():
    model = ScriptedChatModel(script=[tool_call("get_quote", {"ticker": "HRBR"}), 60, AIMessage("unused")])
    async with open_agent(model, database_url=os.environ["PAPERDESK_TEST_DATABASE_URL"]) as graph:
        async def consume():
            async for event in stream.send_message(graph, sys.argv[1], "Price of HRBR?"):
                if event["type"] == "error":
                    raise RuntimeError(event["message"])
        task = asyncio.create_task(consume())
        while len(model.calls) < 2 and not task.done():
            await asyncio.sleep(.01)
        if not task.done():
            print("ready", flush=True)
        await task

asyncio.run(main())
"""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-c", worker, thread, stdout=asyncio.subprocess.PIPE,
        env={**os.environ, "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false"},
    )
    try:
        assert await asyncio.wait_for(process.stdout.readline(), 20) == b"ready\n"
    finally:
        if process.returncode is None:
            process.kill()
        await process.wait()

    model = ScriptedChatModel(script=[AIMessage("38.12.")])
    async with open_agent(model, database_url=URL) as graph:
        assert (await stream.thread_snapshot(graph, thread))["unfinished"]
        events = [event async for event in stream.resume(graph, thread)]
        assert [event["type"] for event in events] == ["token", "done"]
        assert model.calls[0][-1].type == "tool"


async def test_pending_trade_and_context_survive_restart():
    from paperdesk.agent.demo import DemoModel
    from paperdesk.agent.stream import thread_config
    from tests.test_memory import chat

    thread = new_thread_id()
    async with open_agent(DemoModel(), database_url=URL) as graph, client_for(graph) as client:
        for prompt in ["Quote NVLX", "Quote HRBR", "What was its range?", "How much did it move?", "Buy it"]:
            await chat(client, thread, prompt)
        cookies = client.cookies

    async with open_agent(DemoModel(), database_url=URL) as graph, client_for(graph) as client:
        client.cookies.update(cookies)
        saved = (await graph.aget_state(thread_config(thread))).values
        assert saved["pending_trade"] == {"side": "buy", "ticker": "HRBR"}
        assert saved["missing_arguments"] == ["quantity"]
        assert saved["active_ticker"] == "HRBR" and saved["previous_tickers"] == ["NVLX", "HRBR"]
        assert saved["last_intent"] == "trade" and "NVLX" in saved["conversation_summary"]
        events = await chat(client, thread, "2 shares please")
        assert events[1]["type"] == "approval_required"
        assert events[1]["trades"][0]["args"] == {"side": "buy", "quantity": 2, "ticker": "HRBR"}

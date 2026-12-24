import json
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from evals import run, traces
from paperdesk.agent import monitor
from paperdesk.agent.demo import DemoModel
from paperdesk.agent.graph import build_graph
from paperdesk.agent.pricing import pricing_for
from tests.fakes import ScriptedChatModel, new_thread_id
from tests.test_api import client_for, parse_sse


async def test_trace_correlation_and_secrets():
    from evals.tapes import Replay, TAPE
    graph = build_graph(DemoModel(), Replay(json.loads(TAPE.read_text())).tools(), InMemorySaver())
    thread = new_thread_id()
    runs = []
    token = monitor.CAPTURE.set(runs)
    try:
        async with client_for(graph) as client:
            result = await client.post("/api/chat", json={"thread_id": thread, "message": "Buy 2 QNTA"})
            trade = parse_sse(result.text)[1]["trades"][0]
            assert UUID(result.headers["x-run-id"]) == UUID(runs[0]["id"])
            await client.post(f"/api/threads/{thread}/approval", json={"decisions": {trade["id"]: "reject"}})
    finally:
        monitor.CAPTURE.reset(token)
    assert len(runs) == 2 and runs[0]["id"] != runs[1]["id"]
    for key in ("session_id", "thread_id", "prompt_version", "model"):
        assert runs[0][key] == runs[1][key]
    assert all(s not in json.dumps(runs) for s in (thread, trade["id"], "QNTA", "Buy 2"))
    assert any(s.get("status") == "interrupted" for s in runs[0]["steps"])
    assert "Resume execution" in [s["name"] for s in runs[1]["steps"]]


async def test_failed_frozen_tool_has_local_trace_link(tmp_path):
    key = "daily-change/NVLX"
    transcript = []
    with pytest.raises(ValueError):
        with traces.case_trace(tmp_path, key, transcript):
            await run.evaluate(dict(run.scenarios())[key], {}, transcript, mode="demo")
    traces.index(tmp_path, [key])
    details = json.loads((tmp_path / "traces/daily-change-NVLX.json").read_text())
    assert details["failure"] == {"turn": 1, "step": "Execute MCP tool", "category": "tool_error"}
    assert "traces/daily-change-NVLX.html" in (tmp_path / "traces.html").read_text()
    assert "quote:NVLX" not in json.dumps(details)


async def test_remote_payload_omits_messages_and_failure_details(monkeypatch):
    posted = []
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setattr(monitor.RunTree, "post", lambda self, **kw: posted.append(self))
    graph = build_graph(ScriptedChatModel(script=[ValueError("private-failure")]), [], InMemorySaver())
    async with client_for(graph) as client:
        await client.post("/api/chat", json={"thread_id": new_thread_id(), "message": "private-message"})
    root, = posted
    assert root.error == "execution_error"
    assert any(child.error == "execution_error" and child.name == "Invoke LLM" for child in root.child_runs)
    for item in [root, *root.child_runs]:
        assert "private-" not in repr((item.inputs, item.outputs, item.error, item.extra))
        assert item.end_time >= item.start_time


def test_estimated_cost_includes_reasoning_and_http_classification():
    from types import SimpleNamespace
    budget = SimpleNamespace(pricing=pricing_for("google_genai:gemini-3.6-flash"))
    span = {}
    monitor.usage(span, AIMessage("hidden", usage_metadata={"input_tokens": 10, "output_tokens": 2,
                                                             "total_tokens": 15}), budget)
    assert span["output_tokens"] == 5 and span["estimated_cost_usd"] > 0
    assert monitor.category(SimpleNamespace(code=429)) == "rate_limit"
    assert monitor.category(SimpleNamespace(status_code=503)) == "provider_unavailable"

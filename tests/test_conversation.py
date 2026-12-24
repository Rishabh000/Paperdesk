import json

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from evals.tapes import Replay, TAPE
from paperdesk.agent.demo import DemoModel
from paperdesk.agent.graph import build_graph
from paperdesk.agent.stream import send_message, thread_config
from tests.fakes import ScriptedChatModel, new_thread_id, tool_call


def setup_graph(model=None):
    replay = Replay(json.loads(TAPE.read_text()))
    return build_graph(model or DemoModel(), replay.tools(), InMemorySaver()), replay


async def ask(graph, thread, message):
    events = [event async for event in send_message(graph, thread, message)]
    assert not any(e["type"] == "error" for e in events), events
    return events


async def state(graph, thread):
    return (await graph.aget_state(thread_config(thread))).values


@pytest.mark.parametrize("request_text,answer,missing", [
    ("Buy NVLX", "2 shares please", "quantity"),
    ("Buy 2 shares", "NVLX", "ticker"),
    ("Trade 2 NVLX", "buy", "side"),
    ("Buy 2 NVLX or HRBR", "NVLX", "ticker"),
])
async def test_only_complete_order_reaches_approval(request_text, answer, missing):
    graph, replay = setup_graph()
    thread = new_thread_id()
    events = await ask(graph, thread, request_text)
    assert [e["type"] for e in events] == ["token", "done"]
    draft = await state(graph, thread)
    assert draft["missing_arguments"] == [missing]
    assert missing not in draft["pending_trade"]
    events = await ask(graph, thread, answer)
    assert events[1]["type"] == "approval_required"
    assert events[1]["trades"][0]["args"] == {"side": "buy", "quantity": 2, "ticker": "NVLX"}
    assert not replay.calls
    assert (await state(graph, thread))["pending_trade"] is None


@pytest.mark.parametrize("interrupt", ["Cancel it", "Never mind", "Quote HRBR", "Sell 0 NVLX"])
async def test_no_stale_draft_after_cancel_or_switch(interrupt):
    graph, replay = setup_graph()
    thread = new_thread_id()
    await ask(graph, thread, "Buy NVLX")
    await ask(graph, thread, interrupt)
    assert (await state(graph, thread))["pending_trade"] is None
    events = await ask(graph, thread, "2 shares please")
    assert not any(e["type"] == "approval_required" for e in events)
    assert not any(name == "trade" for name, _ in replay.calls)


async def test_ambiguous_reference_never_becomes_it_or_an_arbitrary_symbol():
    graph, replay = setup_graph()
    thread = new_thread_id()
    await ask(graph, thread, "Quote NVLX")
    await ask(graph, thread, "Compare NVLX and QNTA")
    events = await ask(graph, thread, "Buy 2 shares of it")
    assert "Which ticker" in events[0]["text"]
    assert (await state(graph, thread))["active_ticker"] is None
    assert replay.calls == [("quote", "NVLX")]


async def test_wrong_model_proposal_cannot_reach_approval():
    model = ScriptedChatModel(script=[tool_call("place_paper_trade", {"ticker": "HRBR", "quantity": 2, "side": "buy"})])
    graph, replay = setup_graph(model)
    events = await ask(graph, new_thread_id(), "Buy 2 NVLX")
    assert [e["type"] for e in events] == ["token", "done"]
    assert not replay.calls


async def test_earliest_ticker_outlasts_summary_and_active_ticker_follows_switch():
    graph, replay = setup_graph()
    thread = new_thread_id()
    for prompt in ["Quote NVLX", "Quote HRBR"] + ["How much did it move?"] * 8:
        await ask(graph, thread, prompt)
    events = await ask(graph, thread, "Which ticker was first?")
    saved = await state(graph, thread)
    assert saved["previous_tickers"] == ["NVLX", "HRBR"]
    assert saved["active_ticker"] == "HRBR"
    assert saved["conversation_summary"] and "NVLX" not in saved["conversation_summary"]
    assert "NVLX" in events[0]["text"]
    assert replay.calls[-1] == ("quote", "HRBR")
    other = await ask(graph, new_thread_id(), "What was its price?")
    assert "Which ticker" in other[0]["text"]


async def test_unknown_quote_does_not_authorize_an_unresolved_pronoun():
    graph, replay = setup_graph()
    thread = new_thread_id()
    await ask(graph, thread, "Quote NVLX")
    await ask(graph, thread, "Quote ZZZZ")
    assert (await state(graph, thread))["active_ticker"] is None
    events = await ask(graph, thread, "Sell 1 share of it")
    assert "Which ticker" in events[0]["text"]
    assert replay.calls == [("quote", "NVLX"), ("quote", "ZZZZ")]


async def test_successful_tool_resolves_company_name_for_followup():
    model = ScriptedChatModel(script=[
        tool_call("get_quote", {"ticker": "NVLX"}), AIMessage("NVLX"),
        tool_call("place_paper_trade", {"ticker": "NVLX", "side": "buy", "quantity": 2}),
    ])
    graph, replay = setup_graph(model)
    thread = new_thread_id()
    await ask(graph, thread, "Quote Novalux")
    assert (await state(graph, thread))["active_ticker"] == "NVLX"
    events = await ask(graph, thread, "Buy 2 of it")
    assert events[1]["type"] == "approval_required"
    assert replay.calls == [("quote", "NVLX")]

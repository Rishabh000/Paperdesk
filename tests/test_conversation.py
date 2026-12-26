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


async def test_gemini_refreshes_followups_only_on_first_call():
    """Exercise Gemini's binding path without using the network or a provider SDK."""
    from langchain_core.runnables import RunnableLambda

    choices = []

    class GeminiStub(ScriptedChatModel):
        @property
        def _llm_type(self):
            return "chat-google-generative-ai"

        def bind_tools(self, tools, **kwargs):
            async def call(prompt):
                choices.append(kwargs.get("tool_choice"))
                return await self.ainvoke(prompt)
            return RunnableLambda(call)

    model = GeminiStub(script=[
        tool_call("get_quote", {"ticker": "HRBR"}, "a"), AIMessage("HRBR"),
        tool_call("get_quote", {"ticker": "QNTA"}, "b"), AIMessage("QNTA"),
        tool_call("get_quote", {"ticker": "QNTA"}, "c"), AIMessage("+6.75 USD"),
        AIMessage("HRBR"),
    ])
    graph, replay = setup_graph(model)
    thread = new_thread_id()
    for text in ("Quote HRBR", "Now quote QNTA", "How much did it move today?",
                 "Which ticker did I ask about first?"):
        await ask(graph, thread, text)
    assert choices == ["get_quote", None] * 3 + [None]
    assert replay.calls == [("quote", "HRBR"), ("quote", "QNTA"), ("quote", "QNTA")]


@pytest.mark.parametrize("text", [
    "Compare NVLX and QNTA", "Buy 2 NVLX", "Never trade NVLX", "Never trade NVLX at any price",
    "What was its trading range?", "Cite a risk from the filing.",
])
def test_no_forced_quote_for_unresolved_or_unrelated_turns(text):
    from paperdesk.agent import conversation
    state, _ = conversation.resolve({}, text)
    assert not conversation.needs_quote(state, text)


async def test_literal_filing_search_does_not_invent_a_ticker():
    from paperdesk.agent import conversation
    model = ScriptedChatModel(script=[
        tool_call("search_filings", {"query": "annual", "ticker": "XYZZY"}),
        AIMessage("No matching filings."),
    ])
    graph, replay = setup_graph(model)
    events = await ask(graph, new_thread_id(), "Find filings for xyzzy.")
    assert replay.calls == [("filing", None)]
    assert events[0]["args"] == {"query": "xyzzy"}
    assert not events[1]["is_error"]
    for text in ("Find filings for AAPL", "Find filings for $ibm", "Find filings for qnta"):
        update, _ = conversation.resolve({}, text)
        assert not conversation.filing_keyword(update, text)


async def test_gemini_trade_proposal_still_uses_profile_gate():
    from langchain_core.runnables import RunnableLambda
    from tests.test_api import client_for
    from tests.test_memory import chat
    choices = []

    class GeminiStub(ScriptedChatModel):
        @property
        def _llm_type(self):
            return "chat-google-generative-ai"

        def bind_tools(self, tools, **kwargs):
            async def call(prompt):
                choices.append(kwargs.get("tool_choice"))
                return await self.ainvoke(prompt)
            return RunnableLambda(call)

    model = GeminiStub(script=[
        tool_call("place_paper_trade", {"ticker": "HRBR", "side": "buy", "quantity": 2}),
        AIMessage("Saved restriction. No order placed."),
    ])
    graph, replay = setup_graph(model)
    async with client_for(graph) as client:
        await chat(client, new_thread_id(), "Never trade HRBR.")
        events = await chat(client, new_thread_id(), "Buy 2 HRBR")
    assert '"blocked_tickers": ["HRBR"]' in model.calls[0][0].text
    assert choices == ["place_paper_trade", None]
    assert "restriction" in events[1]["content"] and events[1]["is_error"]
    assert not replay.calls

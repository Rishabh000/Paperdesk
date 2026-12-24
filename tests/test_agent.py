"""The graph end to end: scripted model, real tools over a real MCP connection."""

import asyncio
import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.errors import NodeTimeoutError
from langgraph.graph import END

from paperdesk.agent import stream
from paperdesk.agent.graph import is_transient, pending_tool_calls, route_after_model
from paperdesk.agent.prompts import SYSTEM_PROMPT
from paperdesk.agent.runtime import open_agent
from tests.fakes import ScriptedChatModel, converse, new_thread_id, tool_call

BUY_QNTA = {"ticker": "QNTA", "side": "buy", "quantity": 10}


def tool_payload(message: ToolMessage) -> dict:
    return json.loads(stream.tool_text(message))


async def events_of(run) -> list[dict]:
    return [event async for event in run]


# --- Routing ---------------------------------------------------------------


def test_route_after_model_picks_end_tools_or_approval():
    assert route_after_model({"messages": [AIMessage("All done.")]}) == END
    assert route_after_model({"messages": [tool_call("get_quote", {"ticker": "NVLX"})]}) == "tools"
    assert route_after_model({"messages": [tool_call("place_paper_trade", BUY_QNTA)]}) == "approval"


def test_pending_tool_calls_are_the_ones_without_a_result():
    two_calls = AIMessage(
        content="",
        tool_calls=[
            {"name": "get_quote", "args": {"ticker": "NVLX"}, "id": "a"},
            {"name": "get_quote", "args": {"ticker": "HRBR"}, "id": "b"},
        ],
    )
    answered_a = ToolMessage("{}", tool_call_id="a")
    assert [c["id"] for c in pending_tool_calls([two_calls])] == ["a", "b"]
    assert [c["id"] for c in pending_tool_calls([two_calls, answered_a])] == ["b"]
    assert pending_tool_calls([HumanMessage("hi")]) == []


# --- The tool loop ---------------------------------------------------------


async def test_tools_are_discovered_over_mcp_and_bound_to_the_model():
    model = ScriptedChatModel(script=[AIMessage("hi")])
    async with open_agent(model) as graph:
        await converse(graph, "hello")
    assert sorted(model.bound_tool_names) == ["get_quote", "place_paper_trade", "search_filings"]


async def test_the_model_never_sees_the_order_id_argument():
    model = ScriptedChatModel(script=[AIMessage("hi")])
    async with open_agent(model) as graph:
        await converse(graph, "hello")
    trade = next(t["function"] for t in model.bound_tools if t["function"]["name"] == "place_paper_trade")
    assert sorted(trade["parameters"]["properties"]) == ["quantity", "side", "ticker"]


async def test_model_calls_a_tool_then_answers_from_its_result():
    model = ScriptedChatModel(
        script=[tool_call("get_quote", {"ticker": "NVLX"}), AIMessage("NVLX is at 142.35.")]
    )
    async with open_agent(model) as graph:
        result = await converse(graph, "What is NVLX trading at?")

    human, ai_call, tool_result, ai_answer = result["messages"]
    assert isinstance(human, HumanMessage)
    assert ai_call.tool_calls[0]["name"] == "get_quote"
    assert isinstance(tool_result, ToolMessage)
    assert tool_payload(tool_result)["price"] == 142.35
    assert ai_answer.content == "NVLX is at 142.35."

    # The system prompt is sent on every model call but never stored in state.
    for call in model.calls:
        assert call[0].content.startswith(SYSTEM_PROMPT)
        context = json.loads(call[0].text.rsplit("\n", 1)[-1])["conversation"]
        assert context["active_ticker"] == "NVLX" and context["last_intent"] == "quote"
    assert not any(m.type == "system" for m in result["messages"])
    # The second model call saw the tool result.
    assert isinstance(model.calls[1][-1], ToolMessage)


async def test_a_bad_tool_call_becomes_an_error_the_model_can_read():
    model = ScriptedChatModel(
        script=[
            tool_call("get_quote", {"symbol": "QNTA"}),
            tool_call("no_such_tool", {}, "call-2"),
            AIMessage("Those calls were not valid."),
        ]
    )
    async with open_agent(model) as graph:
        result = await converse(graph, "Quote QNTA")

    errors = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert [m.status for m in errors] == ["error", "error"]
    assert "no tool named 'no_such_tool'" in errors[1].content
    assert result["messages"][-1].content == "Those calls were not valid."


# --- Memory across turns (the checkpointer) --------------------------------


async def test_a_second_turn_on_the_same_thread_sees_the_first():
    model = ScriptedChatModel(
        script=[tool_call("get_quote", {"ticker": "NVLX"}), AIMessage("142.35."), AIMessage("Yes, it rose.")]
    )
    thread = new_thread_id()
    async with open_agent(model) as graph:
        await converse(graph, "NVLX price?", thread)
        await converse(graph, "Is that up on the day?", thread)

    # The third model call got the whole first turn, tool result included.
    assert [m.type for m in model.calls[2]] == ["system", "human", "ai", "tool", "ai", "human"]


async def test_threads_do_not_share_messages():
    model = ScriptedChatModel(script=[AIMessage("one"), AIMessage("two")])
    async with open_agent(model) as graph:
        await converse(graph, "first thread")
        await converse(graph, "second thread")
    assert [m.type for m in model.calls[1]] == ["system", "human"]


# --- Approval before trades ------------------------------------------------


async def test_a_trade_stops_for_approval_and_fills_only_once_approved():
    model = ScriptedChatModel(script=[tool_call("place_paper_trade", BUY_QNTA, "c1"), AIMessage("Bought.")])
    thread = new_thread_id()
    async with open_agent(model) as graph:
        asked = await events_of(stream.send_message(graph, thread, "Buy 10 QNTA"))
        waiting = await stream.thread_snapshot(graph, thread)
        answered = await events_of(stream.send_decisions(graph, thread, {"c1": "approve"}))
        finished = await stream.thread_snapshot(graph, thread)

    assert [e["type"] for e in asked] == ["tool_start", "approval_required", "done"]
    assert asked[1]["trades"] == [{"id": "c1", "args": BUY_QNTA}]
    # While waiting, the trade has no result and the model has been called once.
    assert waiting["pending_approval"] == {"trades": [{"id": "c1", "args": BUY_QNTA}]}
    assert waiting["items"][-1]["content"] is None
    assert len(model.calls) == 2  # the second call happened only after approval

    assert [e["type"] for e in answered] == ["tool_end", "token", "done"]
    fill = json.loads(answered[0]["content"])
    assert fill["status"] == "filled" and fill["position_after"] == 10
    # The order id ties the fill to this exact tool call on this thread.
    assert fill["order_id"] == f"{thread}:c1"
    assert finished["pending_approval"] is None and finished["unfinished"] is False


async def test_a_rejected_trade_is_never_placed_and_the_model_is_told():
    model = ScriptedChatModel(
        script=[
            tool_call("place_paper_trade", BUY_QNTA, "c1"),
            AIMessage("Not placed."),
            tool_call("place_paper_trade", {"ticker": "QNTA", "side": "sell", "quantity": 1}, "c2"),
            AIMessage("Nothing to sell."),
        ]
    )
    thread = new_thread_id()
    async with open_agent(model) as graph:
        rejected = await converse(graph, "Buy 10 QNTA", thread, decision="reject")
        # If the buy had gone through, this sell would fill.
        sell = await converse(graph, "Sell 1 QNTA", thread)

    verdict = rejected["messages"][2]
    assert isinstance(verdict, ToolMessage)
    assert tool_payload(verdict)["status"] == "rejected_by_user"
    assert rejected["messages"][-1].content == "Not placed."
    sell_result = tool_payload(sell["messages"][-2])
    assert sell_result["status"] == "rejected" and "only 0 held" in sell_result["reason"]


async def test_other_tools_in_the_same_step_still_run_when_a_trade_is_rejected():
    both = AIMessage(
        content="",
        tool_calls=[
            {"name": "get_quote", "args": {"ticker": "QNTA"}, "id": "q"},
            {"name": "place_paper_trade", "args": BUY_QNTA, "id": "t"},
        ],
    )
    model = ScriptedChatModel(script=[both, AIMessage("QNTA is 264.90; the trade was not placed.")])
    thread = new_thread_id()
    async with open_agent(model) as graph:
        asked = await events_of(stream.send_message(graph, thread, "Quote QNTA and buy 10"))
        answered = await events_of(stream.send_decisions(graph, thread, {"t": "reject"}))

    # Only the trade is put to the user, and nothing runs before they answer.
    assert [e["type"] for e in asked] == ["tool_start", "tool_start", "approval_required", "done"]
    assert [t["id"] for t in asked[2]["trades"]] == ["t"]
    ends = {e["id"]: e for e in answered if e["type"] == "tool_end"}
    assert ends["t"]["declined"] is True
    assert ends["q"]["declined"] is False and json.loads(ends["q"]["content"])["price"] == 264.9


async def test_trades_in_one_session_share_one_account():
    model = ScriptedChatModel(
        script=[
            tool_call("place_paper_trade", BUY_QNTA, "c1"),
            tool_call("place_paper_trade", {"ticker": "QNTA", "side": "sell", "quantity": 4}, "c2"),
            AIMessage("Done."),
        ]
    )
    async with open_agent(model) as graph:
        result = await converse(graph, "Buy 10 QNTA then sell 4.")

    fills = [tool_payload(m) for m in result["messages"] if isinstance(m, ToolMessage)]
    assert [f["status"] for f in fills] == ["filled", "filled"]
    assert fills[1]["position_after"] == 6
    assert all(f["simulated"] is True for f in fills)


# --- Timeouts, retries and resuming ----------------------------------------


def test_only_failures_that_might_pass_are_retried():
    class RateLimited(Exception):
        status_code = 429

    class GoogleServiceUnavailable(Exception):
        code = 503

    assert is_transient(GoogleServiceUnavailable())

    class BadRequest(Exception):
        status_code = 400

    class APIConnectionError(Exception):
        pass

    assert is_transient(RateLimited()) and is_transient(APIConnectionError()) and is_transient(ConnectionError())
    assert is_transient(NodeTimeoutError("agent", 1.0, kind="run", run_timeout=1.0))
    assert not is_transient(BadRequest()) and not is_transient(ValueError("bad arguments"))


async def test_a_model_call_that_hangs_is_cancelled_and_retried():
    # First attempt sleeps past the timeout; the retry answers at once.
    model = ScriptedChatModel(script=[5, AIMessage("never sent"), AIMessage("Second attempt.")])
    async with open_agent(model, model_timeout=0.2) as graph:
        events = await events_of(stream.send_message(graph, new_thread_id(), "hello"))

    assert events == [{"type": "token", "text": "Second attempt."}, {"type": "done"}]
    assert len(model.calls) == 2


async def test_a_failure_that_cannot_pass_is_not_retried_and_the_turn_can_be_resumed():
    model = ScriptedChatModel(
        script=[tool_call("get_quote", {"ticker": "NVLX"}), ValueError("bad request"), AIMessage("142.35.")]
    )
    thread = new_thread_id()
    async with open_agent(model) as graph:
        failed = await events_of(stream.send_message(graph, thread, "NVLX price?"))
        stopped = await stream.thread_snapshot(graph, thread)
        resumed = await events_of(stream.resume(graph, thread))
        finished = await stream.thread_snapshot(graph, thread)

    assert [e["type"] for e in failed] == ["tool_start", "tool_end", "error", "done"]
    assert "bad request" in failed[2]["message"]
    assert len(model.calls) == 3  # one attempt at the failing call, then the resume
    assert stopped["unfinished"] is True
    # Resuming starts at the failed step: the tool is not run a second time.
    assert [e["type"] for e in resumed] == ["token", "done"]
    assert [i["type"] for i in finished["items"]] == ["user", "tool", "assistant"]
    assert finished["unfinished"] is False


async def test_a_run_that_is_cancelled_part_way_resumes_from_its_last_step():
    # What a dropped browser connection does: the run is cancelled mid-node.
    model = ScriptedChatModel(
        script=[tool_call("get_quote", {"ticker": "HRBR"}), 30, AIMessage("never sent"), AIMessage("38.12.")]
    )
    thread = new_thread_id()
    async with open_agent(model) as graph:
        run = asyncio.create_task(events_of(stream.send_message(graph, thread, "HRBR price?")))
        while len(model.calls) < 2:  # wait until the second model call is hanging
            await asyncio.sleep(0.01)
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)

        stopped = await stream.thread_snapshot(graph, thread)
        resumed = await events_of(stream.resume(graph, thread))

    assert stopped["unfinished"] is True
    assert [i["type"] for i in stopped["items"]] == ["user", "tool"]
    assert stopped["items"][1]["content"] is not None  # the tool result was saved
    assert resumed == [{"type": "token", "text": "38.12."}, {"type": "done"}]


# --- The event stream ------------------------------------------------------


async def test_stream_emits_tool_activity_then_tokens_then_done():
    model = ScriptedChatModel(
        script=[tool_call("get_quote", {"ticker": "HRBR"}), AIMessage("HRBR is at 38.12.")]
    )
    async with open_agent(model) as graph:
        events = await events_of(stream.send_message(graph, new_thread_id(), "HRBR price?"))

    assert [e["type"] for e in events] == ["tool_start", "tool_end", "token", "done"]
    start, end, token, _ = events
    assert start == {"type": "tool_start", "id": "call-1", "name": "get_quote", "args": {"ticker": "HRBR"}}
    assert end["id"] == "call-1" and end["name"] == "get_quote" and end["is_error"] is False
    assert json.loads(end["content"])["price"] == 38.12
    assert token["text"] == "HRBR is at 38.12."


async def test_a_model_that_never_stops_is_cut_off_with_an_error_event():
    model = ScriptedChatModel(script=[tool_call("get_quote", {"ticker": "NVLX"})], loop=True)
    async with open_agent(model) as graph:
        events = await events_of(stream.send_message(graph, new_thread_id(), "loop forever"))

    assert events[-1] == {"type": "done"}
    assert events[-2]["type"] == "error"
    assert "without reaching an answer" in events[-2]["message"]

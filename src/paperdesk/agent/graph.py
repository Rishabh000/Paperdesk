"""The agent graph, written by hand so every moving part is visible.

A LangGraph graph has three ingredients:

  1. State   - a typed dict that every node reads from and writes to.
  2. Nodes   - functions that take the state and return an update to it.
  3. Edges   - which node runs next; a conditional edge decides at run time.

This graph is the tool-calling loop with a human checkpoint in front of trades:

    START -> agent -> (no tool calls) ---------------------------> END
               ^   -> (a trade)  -> approval -> tools -+
               |   -> (other tools) ----------> tools -+
               +---------------------------------------+

LangChain's create_agent() builds the plain loop in one line. It is written
out here to expose the approval and memory checks.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from typing import Annotated, Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, SystemMessage, ToolCall, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.errors import GraphBubbleUp, NodeTimeoutError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore
from langgraph.types import RetryPolicy, interrupt
from typing_extensions import NotRequired, TypedDict

from paperdesk.agent import memory
from paperdesk.agent.prompts import SYSTEM_PROMPT
from paperdesk.config import MODEL_TIMEOUT, TOOL_TIMEOUT

AGENT = "agent"
APPROVAL = "approval"
TOOLS = "tools"

# The one tool that changes something, so the one that needs a human's yes.
TRADE_TOOL = "place_paper_trade"
# An argument of TRADE_TOOL that the graph fills in and the model never sees.
ORDER_ID_ARG = "order_id"

APPROVE = "approve"
REJECT = "reject"
# The status in the tool result that stands in for a trade the user rejected.
REJECTED_BY_USER = "rejected_by_user"


class AgentState(TypedDict):
    """Everything the graph remembers about one conversation.

    `add_messages` is a reducer: when a node returns {"messages": [new]}, the
    new messages are appended to the list instead of replacing it. Without a
    reducer, a node's return value overwrites the key.

    With a checkpointer attached, this state is saved after every step under
    the conversation's thread id. That is what lets a run stop for approval,
    or be killed, and pick up where it left off.
    """

    profile: NotRequired[str]
    blocked: NotRequired[list[str]]
    messages: Annotated[list[AnyMessage], add_messages]


def pending_tool_calls(messages: Sequence[AnyMessage]) -> list[ToolCall]:
    """The tool calls in the latest AI message that have no result yet."""
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message, AIMessage):
            answered = {m.tool_call_id for m in messages[index + 1 :] if isinstance(m, ToolMessage)}
            return [call for call in message.tool_calls if call["id"] not in answered]
    return []


def route_after_model(state: AgentState) -> Literal["approval", "tools", "__end__"]:
    """Conditional edge: finish, run the tools, or ask the user about a trade first."""
    last = state["messages"][-1]
    if not (isinstance(last, AIMessage) and last.tool_calls):
        return END
    if any(call["name"] == TRADE_TOOL for call in last.tool_calls):
        return APPROVAL
    return TOOLS


def request_approval(state: AgentState, blocked: set[str] | None = None) -> dict[str, list[AnyMessage]]:
    """Stop the run and ask the user to approve or reject each trade.

    interrupt() saves the state and ends the run. Nothing is waiting in
    memory, so the server can restart in the meantime. When the run is resumed
    with Command(resume={interrupt_id: decisions}), this node starts again from its first
    line and interrupt() returns the decisions instead of stopping.

    Because the node runs twice, nothing with a side effect may come before
    interrupt().
    """
    trades = [call for call in pending_tool_calls(state["messages"]) if call["name"] == TRADE_TOOL]
    eligible = [c for c in trades if str(c["args"].get("ticker", "")).strip().upper() not in (blocked or set())]
    decisions = {}
    if eligible:
        decisions = interrupt(
            {"type": "trade_approval", "trades": [{"id": c["id"], "args": c["args"]} for c in eligible]}
        )
    if not isinstance(decisions, dict):
        decisions = {}

    # A rejected trade is answered here with a tool result, so the tools node
    # never sees it. Anything that is not an explicit approval is a rejection.
    rejected = [
        ToolMessage(
            content=json.dumps(
                {
                    "status": REJECTED_BY_USER,
                    "simulated": True,
                    "reason": "The user declined this trade when asked to approve it. It was not "
                    "placed. Do not place it again unless the user asks for it again.",
                }
            ),
            name=call["name"],
            tool_call_id=call["id"],
        )
        for call in trades
        if call in eligible and decisions.get(call["id"]) != APPROVE
    ]
    rejected.extend(blocked_result(call) for call in trades if call not in eligible)
    return {"messages": rejected}


def blocked_result(call: ToolCall) -> ToolMessage:
    return ToolMessage(
        content="Saved restriction blocks this ticker. No order placed.",
        name=TRADE_TOOL, tool_call_id=call["id"], status="error",
    )


def was_declined(message: ToolMessage) -> bool:
    """Whether this tool result is the stand-in for a trade the user rejected."""
    try:
        return json.loads(message.content).get("status") == REJECTED_BY_USER
    except (TypeError, ValueError, AttributeError):
        return False


def route_after_approval(state: AgentState) -> Literal["tools", "agent"]:
    """Run whatever is still unanswered; if every call was rejected, go back to the model."""
    return TOOLS if pending_tool_calls(state["messages"]) else AGENT


def is_transient(error: Exception) -> bool:
    """Whether a failed model call is worth trying again.

    A timeout, a dropped connection, a rate limit or a server error may pass.
    A bad request or a rejected API key will fail the same way every time.
    """
    if isinstance(error, (NodeTimeoutError, ConnectionError, TimeoutError)):
        return True
    status = getattr(error, "status_code", None)
    if isinstance(status, int):
        return status in (408, 409, 429) or status >= 500
    # Provider SDKs raise their own connection and timeout types.
    return type(error).__name__ in ("APIConnectionError", "APITimeoutError")


def model_facing_schema(tool: BaseTool) -> dict[str, Any]:
    """The tool description sent to the model, without the arguments the graph fills in."""
    schema = convert_to_openai_tool(tool)
    if tool.name == TRADE_TOOL:
        parameters = schema["function"]["parameters"]
        parameters.get("properties", {}).pop(ORDER_ID_ARG, None)
        parameters.get("properties", {}).pop("account_id", None)
        if ORDER_ID_ARG in parameters.get("required", []):
            parameters["required"].remove(ORDER_ID_ARG)
    return schema


def build_graph(
    model: BaseChatModel,
    tools: Sequence[BaseTool],
    checkpointer: BaseCheckpointSaver | None = None,
    *,
    store: BaseStore | None = None,
    model_timeout: float = MODEL_TIMEOUT,
    tool_timeout: float = TOOL_TIMEOUT,
) -> CompiledStateGraph:
    """Wire the model and tools into a compiled, runnable graph."""
    # bind_tools sends each tool's name, description and argument schema to the
    # model, so it can reply with a structured tool call instead of text.
    model_with_tools = model.bind_tools([model_facing_schema(tool) for tool in tools])
    tools_by_name = {tool.name: tool for tool in tools}

    if store is None:
        store = InMemoryStore()

    async def call_model(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        thread = config.get("configurable", {}).get("thread_id", "")
        profile = state.get("profile", "")
        messages = state["messages"]
        extra, recent = await memory.context(store, profile, thread, messages)
        response = await model_with_tools.ainvoke([SystemMessage(SYSTEM_PROMPT + extra), *recent])
        if profile and not response.tool_calls:
            await store.aput(("sessions", profile), thread, {"summary": memory.summary([*messages, response])})
        blocked = await memory.blocked_symbols(store, profile) if profile and response.tool_calls else []
        return {"messages": [response], "blocked": blocked}

    async def approve(state: AgentState):
        # Use the original list when replaying this node on resume. New restrictions
        # are enforced separately at execution time.
        return request_approval(state, set(state.get("blocked", [])))

    async def run_tools(state: AgentState, config: RunnableConfig) -> dict[str, list[AnyMessage]]:
        """Run every unanswered tool call at once and return one result per call.

        A tool that fails becomes an error message the model can read and
        recover from, instead of an exception that ends the run.
        """
        thread_id = config.get("configurable", {}).get("thread_id")

        async def run_one(call: ToolCall) -> ToolMessage:
            def failed(reason: str) -> ToolMessage:
                return ToolMessage(content=reason, name=call["name"], tool_call_id=call["id"], status="error")

            tool = tools_by_name.get(call["name"])
            if tool is None:
                return failed(f"Error: there is no tool named '{call['name']}'. Tools: {sorted(tools_by_name)}.")
            args = dict(call["args"])
            if call["name"] == TRADE_TOOL:
                args.pop("account_id", None)
            if call["name"] == TRADE_TOOL and state.get("profile"):
                if "account_id" in tool.args:
                    args["account_id"] = state["profile"]
                # Recheck at execution time in case another session changed the list.
                blocked = await memory.blocked_symbols(store, state["profile"])
                if str(args.get("ticker", "")).strip().upper() in blocked:
                    return blocked_result(call)
            if call["name"] == TRADE_TOOL and thread_id:
                # The same tool call always gets the same order id. If this
                # node is retried after a timeout, or re-run after a crash, the
                # broker recognises the order and does not fill it twice.
                args[ORDER_ID_ARG] = f"{thread_id}:{call['id']}"
            try:
                return await tool.ainvoke({"type": "tool_call", "id": call["id"], "name": call["name"], "args": args})
            except GraphBubbleUp:
                raise  # LangGraph's own control flow, such as an interrupt
            except Exception as exc:  # noqa: BLE001 - reported to the model
                return failed(f"Error: {exc}\nFix the arguments and try again, or tell the user what went wrong.")

        calls = pending_tool_calls(state["messages"])
        return {"messages": list(await asyncio.gather(*(run_one(call) for call in calls)))}

    builder = StateGraph(AgentState)
    # timeout caps one attempt at a node. retry_policy says which failures earn
    # another attempt. A model call that hangs is cancelled and tried again, up
    # to three attempts in all.
    builder.add_node(
        AGENT,
        call_model,
        timeout=model_timeout,
        retry_policy=RetryPolicy(max_attempts=3, retry_on=is_transient),
    )
    # No timeout here: this node does not wait for the user, it ends the run.
    builder.add_node(APPROVAL, approve)
    # Tool failures are already turned into messages inside the node, so the
    # only thing that reaches this policy is a tool server that stopped
    # answering. One retry is safe because trades carry an order id.
    builder.add_node(
        TOOLS,
        run_tools,
        timeout=tool_timeout,
        retry_policy=RetryPolicy(max_attempts=2, retry_on=NodeTimeoutError),
    )

    builder.add_edge(START, AGENT)
    builder.add_conditional_edges(AGENT, route_after_model, [APPROVAL, TOOLS, END])
    builder.add_conditional_edges(APPROVAL, route_after_approval, [TOOLS, AGENT])
    builder.add_edge(TOOLS, AGENT)

    # The checkpointer saves the state after every step. Without one there is
    # nothing to resume from, so interrupt() cannot work.
    return builder.compile(checkpointer=checkpointer, store=store)

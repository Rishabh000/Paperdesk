"""Turn a graph run into a flat stream of small, JSON-friendly events.

The graph is streamed in two modes at once:

  - "messages": model output token by token, as it is generated.
  - "updates":  one item each time a node finishes, with what it wrote to state.

Tokens come from the first; tool activity and approval requests come from the
second. Keeping this translation out of the web layer means it can be tested
without HTTP.

A run is started in one of three ways, and all three produce the same events:

  - send_message:  a new user message on a thread.
  - send_decisions: the user's answer to an approval request.
  - resume:        carry on a run that stopped part-way (a crash, an error).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphRecursionError
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from paperdesk.agent import monitor
from paperdesk.agent.graph import AGENT, APPROVAL, TOOLS, was_declined
from paperdesk.config import RECURSION_LIMIT

Event = dict[str, Any]


def thread_config(thread_id: str) -> RunnableConfig:
    """The thread id is the key the checkpointer saves and loads state under."""
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": RECURSION_LIMIT}


def tool_text(message: ToolMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(block.get("text", "") for block in content if isinstance(block, dict))


def send_message(graph: CompiledStateGraph, thread_id: str, text: str, *, profile: str = "") -> AsyncIterator[Event]:
    """Add a user message to the thread and run the graph."""
    return _run(graph, thread_id, {"messages": [HumanMessage(text)], "profile": profile})


async def send_decisions(graph: CompiledStateGraph, thread_id: str, decisions: dict[str, str]) -> AsyncIterator[Event]:
    """Answer the pending approval request. decisions maps tool call id to "approve" or "reject"."""
    # Bare dictionaries keyed by hex tool-call IDs can be interpreted as an
    # interrupt map. Always address the specific LangGraph interrupt.
    with monitor.tracing_context(enabled=False):
        state = await graph.aget_state(thread_config(thread_id))
    pending, = state.interrupts
    async for event in _run(graph, thread_id, Command(resume={pending.id: decisions})):
        yield event


def resume(graph: CompiledStateGraph, thread_id: str) -> AsyncIterator[Event]:
    """Continue from the last saved step. Input None means "no new input, carry on"."""
    return _run(graph, thread_id, None)


async def _run(graph: CompiledStateGraph, thread_id: str, graph_input: Any) -> AsyncIterator[Event]:
    """Run the graph and yield events as they happen.

    Event shapes:
      {"type": "token", "text": str}
      {"type": "reset"}                      discard the text of the reply in progress
      {"type": "tool_start", "id": str, "name": str, "args": dict}
      {"type": "tool_end", "id": str, "name": str, "content": str, "is_error": bool, "declined": bool}
      {"type": "approval_required", "trades": [{"id": str, "args": dict}]}
      {"type": "error", "message": str}
      {"type": "done"}
    """
    # The id of the model reply whose tokens are being streamed. If the model
    # node is retried, a second reply starts before the first was finished,
    # and the client is told to drop the partial text.
    trace = monitor.CURRENT.get()
    if trace is None:
        action = "approval" if isinstance(graph_input, Command) else "resume" if graph_input is None else "chat"
        with monitor.recording(monitor.Trace(thread_id, (graph_input or {}).get("profile", "") if isinstance(graph_input, dict) else "", action)):
            async for event in _run(graph, thread_id, graph_input):
                yield event
        return
    streaming_id: str | None = None
    streamed = []
    try:
        async for part in graph.astream(
            graph_input,
            config={**thread_config(thread_id), "run_id": trace.id},
            durability="sync",
            stream_mode=["messages", "updates"],
            version="v2",
        ):
            if part["type"] == "messages":
                chunk, metadata = part["data"]
                if metadata.get("langgraph_node") == AGENT and isinstance(chunk, AIMessage) and chunk.text:
                    if streaming_id is not None and chunk.id != streaming_id:
                        yield {"type": "reset"}
                        streamed.clear()
                    streamed.append(chunk.text)
                    streaming_id = chunk.id
                    yield {"type": "token", "text": chunk.text}

            elif part["type"] == "updates":
                for node, update in part["data"].items():
                    if node == "__interrupt__":
                        # The approval node called interrupt(). The run is over
                        # for now; the state is saved and waits for a decision.
                        for interrupt in update:
                            yield {"type": "approval_required", "trades": interrupt.value["trades"]}
                        continue
                    for message in (update or {}).get("messages", []):
                        if node == AGENT and isinstance(message, AIMessage):
                            # Reconcile a corrected final answer with the tokens
                            # already shown so chat and saved history agree.
                            if streamed and not message.tool_calls and message.text and message.text != "".join(streamed):
                                yield {"type": "reset"}
                                yield {"type": "token", "text": message.text}
                            streamed.clear()
                            streaming_id = None
                            for call in message.tool_calls:
                                yield {
                                    "type": "tool_start",
                                    "id": call["id"],
                                    "name": call["name"],
                                    "args": call["args"],
                                }
                        elif node in (TOOLS, APPROVAL) and isinstance(message, ToolMessage):
                            yield tool_end_event(message)
    except GraphRecursionError:
        trace.meta["failure"] = "recursion_limit"
        yield {
            "type": "error",
            "message": f"Stopped after {RECURSION_LIMIT} steps without reaching an answer.",
        }
    except Exception as exc:  # noqa: BLE001 - surfaced to the client as an event
        trace.meta["failure"] = monitor.category(exc)
        yield {"type": "error", "message": f"{type(exc).__name__}: {exc}"}
    yield {"type": "done"}


def tool_end_event(message: ToolMessage) -> Event:
    return {
        "type": "tool_end",
        "id": message.tool_call_id,
        "name": message.name or "",
        "content": tool_text(message),
        "is_error": message.status == "error",
        "declined": was_declined(message),
    }


async def thread_snapshot(graph: CompiledStateGraph, thread_id: str) -> dict[str, Any]:
    """Read a thread's saved state, in the shape the chat page draws.

    This is what makes a page reload, or a server restart, invisible: the page
    asks for the snapshot and redraws the conversation, including an approval
    request that is still waiting.

    Returns:
      items:            the conversation so far, oldest first. Each item is
                        {"type": "user" | "assistant", "text": str} or
                        {"type": "tool", "id", "name", "args", "content", "is_error", "declined"}
                        where content is None while the call has no result.
      pending_approval: {"trades": [...]} while the run waits for the user, else None.
      unfinished:       True if the run stopped part-way and can be resumed.
    """
    with monitor.tracing_context(enabled=False):
        state = await graph.aget_state(thread_config(thread_id))
    messages: list[AnyMessage] = state.values.get("messages", [])

    items: list[dict[str, Any]] = []
    tool_items: dict[str, dict[str, Any]] = {}
    for message in messages:
        if isinstance(message, HumanMessage):
            items.append({"type": "user", "text": message.text})
        elif isinstance(message, AIMessage):
            if message.text:
                items.append({"type": "assistant", "text": message.text})
            for call in message.tool_calls:
                item = {
                    "type": "tool",
                    "id": call["id"],
                    "name": call["name"],
                    "args": call["args"],
                    "content": None,
                    "is_error": False,
                    "declined": False,
                }
                tool_items[call["id"]] = item
                items.append(item)
        elif isinstance(message, ToolMessage) and message.tool_call_id in tool_items:
            tool_items[message.tool_call_id].update(
                content=tool_text(message),
                is_error=message.status == "error",
                declined=was_declined(message),
            )

    pending = next((i.value for i in state.interrupts if i.value.get("type") == "trade_approval"), None)
    return {
        "profile": state.values.get("profile", ""),
        "items": items,
        "pending_approval": {"trades": pending["trades"]} if pending else None,
        # state.next names the nodes that would run next. It is empty once a
        # run has reached END.
        "unfinished": bool(state.next) and pending is None,
    }

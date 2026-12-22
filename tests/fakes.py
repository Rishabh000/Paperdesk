"""A chat model that replays a fixed script, so tests need no API key.

Each call returns the next message in the script. Putting tool_calls on a
scripted message makes the graph run real tools, which is how the tests drive
the full loop deterministically.

A script step can also be a number (wait that many seconds, then return the
step after it) or an exception (raise it), to test timeouts and retries.
"""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from paperdesk.agent.stream import thread_config


class ScriptedChatModel(BaseChatModel):
    script: list[Any]
    loop: bool = False
    calls: list[list[BaseMessage]] = []
    bound_tool_names: list[str] = []
    bound_tools: list[dict[str, Any]] = []
    position: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedChatModel:
        # The graph binds tool schemas (dicts), which is also what a real model receives.
        self.bound_tools = list(tools)
        self.bound_tool_names = [t["function"]["name"] for t in tools]
        return self

    def _next_step(self) -> Any:
        if self.loop:
            self.position %= len(self.script)
        if self.position >= len(self.script):
            raise AssertionError(f"The model was called more times than the script has steps ({len(self.script)}).")
        step = self.script[self.position]
        self.position += 1
        return step

    def _generate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        raise NotImplementedError("The scripted model is async only.")

    async def _agenerate(self, messages: list[BaseMessage], stop: Any = None, run_manager: Any = None, **kwargs: Any) -> ChatResult:
        self.calls.append(list(messages))
        step = self._next_step()
        if isinstance(step, (int, float)):
            delay, step = step, self._next_step()
            await asyncio.sleep(delay)  # cancellation discards this attempt’s reply
        if isinstance(step, Exception):
            raise step
        # Copy so a looping script hands out a fresh message id each time.
        message = step.model_copy(update={"id": None})
        return ChatResult(generations=[ChatGeneration(message=message)])


def tool_call(name: str, args: dict[str, Any], call_id: str = "call-1") -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def new_thread_id() -> str:
    return uuid.uuid4().hex


async def converse(
    graph: CompiledStateGraph, text: str, thread_id: str | None = None, decision: str = "approve"
) -> dict[str, Any]:
    """Send one user message and run to the end, answering every approval request with `decision`."""
    config = thread_config(thread_id or new_thread_id())
    result = await graph.ainvoke({"messages": [HumanMessage(text)]}, config)
    while result.get("__interrupt__"):
        trades = result["__interrupt__"][0].value["trades"]
        result = await graph.ainvoke(Command(resume={t["id"]: decision for t in trades}), config)
    return result

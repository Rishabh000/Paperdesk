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
import logging
from uuid import uuid4
from dataclasses import replace
from collections.abc import Sequence
from typing import Annotated, Any, Literal

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolCall, ToolMessage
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

from paperdesk.tools import constraints, market
from paperdesk.agent import conversation, memory, monitor, rate
from paperdesk.agent.budget import Budget, LimitReached, SpendLimit
from paperdesk.agent.prompts import SYSTEM_PROMPT, correct_sec_label, turn_sources
from paperdesk.config import MODEL_TIMEOUT, TOOL_TIMEOUT

AGENT = "agent"
APPROVAL = "approval"
TOOLS = "tools"

# The one tool that changes something, so the one that needs a human's yes.
TRADE_TOOL = "place_paper_trade"
# An argument of TRADE_TOOL that the graph fills in and the model never sees.
ORDER_ID_ARG = "order_id"
INTERNAL_TRADE_ARGS = (ORDER_ID_ARG, "account_id", "policy")

APPROVE = "approve"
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

    active_ticker: NotRequired[str | None]
    previous_tickers: NotRequired[list[str]]
    pending_trade: NotRequired[dict | None]
    missing_arguments: NotRequired[list[str]]
    last_intent: NotRequired[str | None]
    conversation_summary: NotRequired[str]
    requested_orders: NotRequired[list[dict]]
    profile: NotRequired[str]
    fallback: NotRequired[bool]
    fallback_reason: NotRequired[str]
    denied: NotRequired[dict[str, str]]
    blocked: NotRequired[list[str]]
    messages: Annotated[list[AnyMessage], add_messages]


FALLBACK_MESSAGES = {
    "budget": "The Gemini spending limit was reached.",
    "request_budget": "This request exceeds the Gemini budget. Try a shorter question in a new chat.",
    "daily_budget": "The shared Gemini daily budget resets at midnight UTC.",
    "monthly_budget": "The shared Gemini monthly budget resets on the first of the month at 00:00 UTC.",
    "workspace_daily": "This workspace used its daily Gemini allowance. It resets at midnight UTC.",
    "minute": "Paperdesk reached its shared Gemini rate limit. Try again in a minute.",
    "shared_daily": "Paperdesk reached its daily Gemini request limit. It resets at midnight Pacific time.",
    "google_quota": "Google reported a rate or quota limit (429). Try again later.",
    "google_service": "The Gemini service returned a server error. Try again shortly.",
}


def fallback_reason(exc):
    """Classify only known limits and service failures, never relay provider text."""
    if isinstance(exc, SpendLimit):
        return exc.reason if exc.reason in FALLBACK_MESSAGES else "budget"
    if isinstance(exc, rate.RateLimited):
        return "minute"
    if isinstance(exc, rate.DailyQuotaReached):
        return "shared_daily"
    return {"rate_limit": "google_quota", "provider_unavailable": "google_service"}.get(monitor.category(exc))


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


def request_approval(state: AgentState) -> dict[str, list[AnyMessage]]:
    """Stop the run and ask the user to approve or reject each trade.

    interrupt() saves the state and ends the run. Nothing is waiting in
    memory, so the server can restart in the meantime. When the run is resumed
    with Command(resume={interrupt_id: decisions}), this node starts again from its first
    line and interrupt() returns the decisions instead of stopping.

    Because the node runs twice, nothing with a side effect may come before
    interrupt().
    """
    trades = [call for call in pending_tool_calls(state["messages"]) if call["name"] == TRADE_TOOL]
    denied = state.get("denied", {})
    blocked = set(state.get("blocked", []))
    eligible = [
        call for call in trades
        if call["id"] not in denied and str(call["args"].get("ticker", "")).strip().upper() not in blocked
    ]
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
        for call in eligible
        if decisions.get(call["id"]) != APPROVE
    ]
    for call in trades:
        if call["id"] in denied:
            rejected.append(ToolMessage(content=denied[call["id"]], name=TRADE_TOOL, tool_call_id=call["id"]))
        elif call not in eligible:
            rejected.append(blocked_result(call))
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
    if status is None:
        status = getattr(error, "code", None)  # Google GenAI HTTP errors
    if isinstance(status, int):
        return status in (408, 409, 429) or status >= 500
    # Provider SDKs raise their own connection and timeout types.
    return type(error).__name__ in ("APIConnectionError", "APITimeoutError")


def model_facing_schema(tool: BaseTool) -> dict[str, Any]:
    """The tool description sent to the model, without the arguments the graph fills in."""
    schema = convert_to_openai_tool(tool)
    if tool.name == TRADE_TOOL:
        parameters = schema["function"]["parameters"]
        for key in INTERNAL_TRADE_ARGS:
            parameters.get("properties", {}).pop(key, None)
            if key in parameters.get("required", []):
                parameters["required"].remove(key)
    return schema


def build_graph(
    model: BaseChatModel,
    tools: Sequence[BaseTool],
    checkpointer: BaseCheckpointSaver | None = None,
    *,
    store: BaseStore | None = None,
    budget: Budget | None = None,
    unbudgeted_rate: tuple[str | None, int] | None = None,
    model_timeout: float = MODEL_TIMEOUT,
    tool_timeout: float = TOOL_TIMEOUT,
) -> CompiledStateGraph:
    """Wire the model and tools into a compiled, runnable graph."""
    # bind_tools sends each tool's name, description and argument schema to the
    # model, so it can reply with a structured tool call instead of text.
    tools_by_name = {tool.name: tool for tool in tools}
    preview = tools_by_name.pop("preview_paper_trade", None)
    schemas = [model_facing_schema(tool) for tool in tools_by_name.values()]
    model_with_tools = model.bind_tools(schemas)
    # Only constrain the first call of a resolved request. A trade tool call
    # is a proposal. The graph still validates it and requires human approval.
    directed = {}
    if getattr(model, "_llm_type", "") == "chat-google-generative-ai":
        for name in ("get_quote", "search_filings", TRADE_TOOL):
            if name in tools_by_name:
                directed[name] = model.bind_tools(schemas, tool_choice=name)

    if store is None:
        store = InMemoryStore()

    async def preflight(call, profile, rules):
        args = dict(call["args"])
        if preview is not None:
            if "account_id" in preview.args:
                args.update(account_id=profile, policy=rules)
            try:
                async with asyncio.timeout(tool_timeout):
                    result = await preview.ainvoke({"type": "tool_call", "id": call["id"],
                                                    "name": preview.name, "args": args})
                data = json.loads(result.text)
                if result.status != "error" and data.get("status") == "eligible":
                    return None
                if data.get("status") == "rejected":
                    return result.text
            except GraphBubbleUp:
                raise
            except Exception:
                pass
        return json.dumps({"status": "rejected", "simulated": True, "reason": "Order validation unavailable."})

    async def call_model(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
        thread = config.get("configurable", {}).get("thread_id", "")
        profile = state.get("profile", "")
        messages = state["messages"]
        update, clarification, keyword = {}, None, None
        filing = None
        if isinstance(messages[-1], HumanMessage):
            text = messages[-1].text
            rule = constraints.parse(text)
            if profile and rule:
                update = {"requested_orders": [], "pending_trade": None, "missing_arguments": [], "last_intent": "constraint"}
                # Rule writes happen before streaming. Confirm only the stored
                # value, never a model's interpretation of a policy change.
                saved = await memory.policy(store, profile)
                key, value = rule
                if key == "blocked_tickers" and value in saved["blocked_tickers"]:
                    clarification = f"{value} blocked."
                elif saved.get(key) == value:
                    clarification = f"Saved trading rule for this profile. {text.strip()}"
                else:
                    clarification = "Could not verify this trading rule. Check the Memory panel."
            else:
                update, clarification = conversation.resolve(state, text)
                # Chart shortcuts explicitly specify the issuer and form. Preserve
                # both even if the prior conversation concerned another company.
                symbol, _, topic = text.strip().partition(" ")
                if (market.research_mode() and symbol in market.PAPER_COMPANIES
                        and topic in {"10-K risks", "10-Q revenue"} and "search_filings" in tools_by_name):
                    filing = {"ticker": symbol, "query": topic}
        # A single preflight refusal already has a definitive broker answer.
        # Keep mixed tool batches on the normal synthesis path.
        elif (isinstance(messages[-1], ToolMessage) and messages[-1].name == TRADE_TOOL
              and messages[-1].tool_call_id in state.get("denied", {})
              and len(messages) >= 2 and isinstance(messages[-2], AIMessage)
              and len(messages[-2].tool_calls) == 1):
            refusal = json.loads(state["denied"][messages[-1].tool_call_id])
            reason = refusal.get("reason")
            clarification = reason if isinstance(reason, str) and reason.strip() else "Paper order rejected."
        current = {**state, **update}
        orders = current.get("requested_orders", [])
        context = {k: current.get(k) for k in ("active_ticker", "previous_tickers", "last_intent", "requested_orders")}
        with monitor.step("Retrieve memory"):
            extra, recent, older = await memory.context(store, profile, thread, messages, context)
        update["conversation_summary"] = older
        sources = turn_sources(recent)
        guidance = "\nSources for this turn\n" + "\n".join(sources.values()) if sources else ""
        prompt = [SystemMessage(SYSTEM_PROMPT + guidance + extra), *recent]
        public = budget is not None and budget.profile_rpd is not None and not monitor.CASE.get()
        fallback = public and isinstance(messages[-1], ToolMessage) and state.get("fallback", False)
        reason = state.get("fallback_reason", "") if fallback else ""

        def local_reply():
            from paperdesk.agent.demo import DemoModel
            with monitor.step("Rules-based fallback") as step:
                step["status"] = "fallback"
                step["fallback_reason"] = reason or "unknown"
                answer = DemoModel.answer(prompt)
                if not answer.tool_calls:
                    detail = FALLBACK_MESSAGES.get(reason, "Gemini was unavailable for this turn.")
                    answer.content = f"Rules-based reply · {detail}\n\n" + answer.text
                return answer

        try:
            if clarification:
                with monitor.step("Generate response") as span:
                    if isinstance(messages[-1], ToolMessage):
                        span["status"] = "broker_rejection"
                    else:
                        span["status"] = "rule_confirmation" if current.get("last_intent") == "constraint" else "clarification_or_cancel"
                    response = AIMessage(clarification)
            elif filing:
                response = AIMessage("", tool_calls=[{"name": "search_filings", "args": filing, "id": uuid4().hex}])
            elif fallback:
                response = local_reply()
            else:
                name = "Generate response" if isinstance(messages[-1], ToolMessage) else "Invoke LLM"
                client = model_with_tools
                if isinstance(messages[-1], HumanMessage):
                    keyword = conversation.filing_keyword(current, messages[-1].text)
                    if keyword:
                        client = directed.get("search_filings", client)
                    elif conversation.needs_quote(current, messages[-1].text):
                        client = directed.get("get_quote", client)
                    elif len(orders) == 1 and current.get("last_intent") == "trade":
                        client = directed.get(TRADE_TOOL, client)
                with monitor.step(name, "llm") as span:
                    monitor.model_info(span, model, budget)
                    if budget is None:
                        if unbudgeted_rate:
                            await rate.admit_unbudgeted(*unbudgeted_rate)
                        response = await client.ainvoke(prompt)
                    else:
                        scoped = budget
                        if public:
                            if not profile:
                                raise LimitReached("Missing workspace for public inference.")
                            scoped = replace(budget, request_prefix=f"public:{monitor.opaque(profile)}:")
                        response = await scoped.invoke(client, prompt, schemas, messages, span=span)
                    monitor.usage(span, response, budget)
                    span["tool_count"] = len(response.tool_calls)
                    if monitor.CASE.get():
                        # Record names before argument validation or the approval gate.
                        # Never log arguments or arbitrary provider-generated names.
                        span["proposed_tools"] = [
                            c["name"] if c["name"] in tools_by_name else "unknown"
                            for c in response.tool_calls
                        ] + ["invalid"] * len(response.invalid_tool_calls)
                        span["tool_choice_required"] = client is not model_with_tools
        except Exception as exc:
            if monitor.CASE.get():
                raise  # Let paid evaluation pause instead of grading a budget error as an answer.
            if public and (cause := fallback_reason(exc)):
                reason = cause
                logging.getLogger(__name__).warning("Gemini fallback reason=%s", reason)
                fallback = True
                response = local_reply()
            elif isinstance(exc, LimitReached):
                response = AIMessage(str(exc))
            else:
                raise

        response = correct_sec_label(response, sources)
        if keyword and len(response.tool_calls) == 1 and response.tool_calls[0]["name"] == "search_filings":
            # Preserve a literal keyword search rather than guessing an issuer.
            response.tool_calls[0]["args"] = {"query": keyword}

        # Check the model's proposed arguments against explicit user instructions
        # before emitting tool_start or entering the approval interrupt.
        trades = [c for c in response.tool_calls if c["name"] == TRADE_TOOL]
        if trades:
            ids = [call["id"] for call in response.tool_calls]
            valid = all(
                set(call["args"]) == {"ticker", "side", "quantity"}
                and isinstance(call["args"]["ticker"], str)
                and conversation.matches(order, call["args"])
                for order, call in zip(orders, trades)
            )
            if not valid or len(trades) > len(orders) or not all(ids) or len(set(ids)) != len(ids):
                response = AIMessage("Please confirm the ticker, buy or sell, and whole share count in one request.")
            else:
                update["requested_orders"] = orders[len(trades):]
        if not response.tool_calls:
            update["requested_orders"] = []
            if profile:
                with monitor.step("Save memory"):
                    await memory.save_session(store, profile, thread, [*messages, response])
        rules = await memory.policy(store, profile) if profile and response.tool_calls else {}
        blocked = rules.get("blocked_tickers", [])
        denied = {}
        for call in response.tool_calls:
            if call["name"] == TRADE_TOOL and call["args"]["ticker"].strip().upper() not in blocked:
                with monitor.step("Validate paper order", "tool") as span:
                    refusal = await preflight(call, profile, rules)
                    if refusal:
                        denied[call["id"]] = refusal
                        span["failure"] = "order_rejected"
        return {**update, "messages": [response], "blocked": blocked, "denied": denied,
                "fallback": fallback, "fallback_reason": reason}

    async def approve(state: AgentState):
        # Use the original list when replaying this node on resume. New restrictions
        # are enforced separately at execution time.
        with monitor.step("Approval interrupt"):
            return request_approval(state)

    async def run_tools(state: AgentState, config: RunnableConfig) -> dict[str, Any]:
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
                for key in INTERNAL_TRADE_ARGS:
                    args.pop(key, None)
            if call["name"] == TRADE_TOOL and state.get("profile"):
                if "account_id" in tool.args:
                    args["account_id"] = state["profile"]
                # Recheck at execution time in case another session changed the list.
                rules = await memory.policy(store, state["profile"])
                if "policy" in tool.args:
                    args["policy"] = rules
                blocked = rules["blocked_tickers"]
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
        async def measured(call):
            with monitor.step("Execute MCP tool", "tool") as span:
                span["tool"] = call["name"] if call["name"] in tools_by_name else "unknown"
                result = await run_one(call)
                if result.status == "error":
                    span["failure"] = "restriction" if "restriction" in result.text else "tool_error"
                else:
                    try:
                        payload = json.loads(result.text)
                    except ValueError:
                        payload = None
                    if isinstance(payload, dict) and "error" in payload:
                        span["failure"] = "tool_result_error"
                    elif isinstance(payload, dict) and payload.get("status") == "rejected":
                        span["failure"] = "order_rejected"
                return result

        results = list(await asyncio.gather(*(measured(call) for call in calls)))
        update = {"messages": results}
        # A company name may resolve to a symbol only through the tool. Do
        # not infer a single referent from multi-company research.
        if len(calls) == 1 and calls[0]["name"] in {"get_quote", "search_filings"}:
            try:
                payload = json.loads(results[0].text)
            except ValueError:
                payload = {}
            if isinstance(payload, dict) and payload.get("error"):
                update["active_ticker"] = None
            elif isinstance(payload, dict) and state.get("last_intent") in {"quote", "filing"}:
                ticker = payload.get("ticker")
                if isinstance(ticker, str) and ticker.isascii() and ticker.isalpha() and len(ticker) <= 5:
                    ticker = ticker.upper()
                    update["active_ticker"] = ticker
                    update["previous_tickers"] = list(dict.fromkeys([*state.get("previous_tickers", []), ticker]))
        return update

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

"""A narrow, zero-provider-cost model for the public demo."""
import json
import re
from uuid import uuid4

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from paperdesk.agent.memory import BLOCK
from paperdesk.agent.stream import tool_text
from paperdesk.tools.market import load_fixtures


def render(message):
    if message.status == "error":
        return "No order placed. Check your saved restrictions." if "restriction" in message.text else "Tool failed."
    data = json.loads(tool_text(message))
    if "error" in data:
        return data["error"]
    if "results" in data:
        return "\n\n".join(f"{f['text']} [{f['id']}]" for f in data["results"]) or "No matching filing."
    if data.get("status") == "rejected_by_user":
        return "You declined the simulated trade. No order placed."
    if data.get("status") == "rejected":
        return data["reason"]
    if "fill_id" in data:
        return (f"Simulated {data['side']} of {data['quantity']} {data['ticker']} at ${data['price']:.2f}. "
                f"Cash ${data['cash_after']:,.2f} · Position {data['position_after']} shares.")
    return (f"{data['name']} ({data['ticker']}) · ${data['price']:.2f} ({data['change_pct']:+.2f}%)\n"
            f"Range ${data['day_low']:.2f}–${data['day_high']:.2f} · Synthetic quote as of {data['as_of']}.")


def reply(message):
    if isinstance(message, ToolMessage):
        return AIMessage(render(message))
    text = message.text.strip()
    block = BLOCK.fullmatch(text)
    if block:
        return AIMessage(f"{block[1].upper()} is blocked in this demo profile.")
    trade = re.fullmatch(r"(buy|sell)\s+([1-9]\d{0,6})\s+(?:shares?\s+(?:of\s+)?)?\$?([A-Za-z]{1,5})[.!]?", text, re.I)
    if trade:
        side, quantity, ticker = trade.groups()
        name = "place_paper_trade"
        args = {"ticker": ticker.upper(), "quantity": int(quantity), "side": side.lower()}
    else:
        if re.search(r"\b(buy|sell)\b", text, re.I):
            return AIMessage("For a simulated order, use a side, whole share count and ticker, e.g. Buy 2 QNTA.")
        symbols = [t for t, c in load_fixtures()["companies"].items()
                   if re.search(rf"\b{t}\b", text, re.I) or c["name"].lower() in text.lower()]
        if len(symbols) != 1:
            return AIMessage("Ask about one synthetic ticker — NVLX, HRBR, QNTA, GRNF or MDWY. Try “NVLX risks”.")
        args = {"ticker": symbols[0]}
        name = "get_quote"
        if re.search("filing|risk|revenue|dividend|margin|10-[kq]|research", text, re.I):
            name = "search_filings"
            args["query"] = text
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": uuid4().hex}])


class DemoModel(BaseChatModel):
    @property
    def _llm_type(self):
        return "paperdesk-demo"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=reply(messages[-1]))])

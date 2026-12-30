"""A narrow, zero-provider-cost model for the public demo."""
import json
import re
from uuid import uuid4

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from paperdesk.agent.conversation import resolve, symbols
from paperdesk.tools.constraints import BLOCK
from paperdesk.tools import market
from paperdesk.agent.semantic import classify
from paperdesk.agent.stream import tool_text


def render(message):
    if message.status == "error":
        return "No order placed. Check your saved restrictions." if "restriction" in message.text else "Tool failed."
    data = json.loads(tool_text(message))
    if "error" in data:
        return data["error"]
    if "results" in data:
        if data.get("filing") and data["results"]:
            filing = data["filing"]
            excerpts = "\n\n".join(f"{f['text']} [{f['id']}]" for f in data["results"])
            return f"SEC EDGAR · {filing['ticker']} {filing['form']} · filed {filing['filed']}\n\n{excerpts}"
        return "\n\n".join(f"{f['text']} [{f['id']}]" for f in data["results"]) or "No matching filing."
    if data.get("status") == "rejected_by_user":
        return "You declined the simulated trade. No order placed."
    if data.get("status") == "rejected":
        return data["reason"]
    if "fill_id" in data:
        return (f"Simulated {data['side']} of {data['quantity']} {data['ticker']} at ${data['price']:.2f}. "
                f"Cash ${data['cash_after']:,.2f} · Position {data['position_after']} shares.")
    if data.get("data_source") == "Twelve Data":
        status = {False: "market closed", True: "market open"}.get(data.get("market_open"), "status unknown")
        return (f"{data['name']} ({data['ticker']}) · Last quoted at ${data['price']:.2f} USD "
                f"({data['change']:+.2f}, {data['change_pct']:+.2f}%) · {data['as_of']} · {status}. "
                "Data provided by Twelve Data. Snapshot may be delayed.")
    if data.get("as_of") == "undated simulation":
        return (f"Simulated price for {data['name']} ({data['ticker']}) · ${data['price']:.2f} "
                f"({data['change']:+.2f}, {data['change_pct']:+.2f}%). No market data used.")
    return (f"{data['name']} ({data['ticker']}) · ${data['price']:.2f} ({data['change']:+.2f}, {data['change_pct']:+.2f}%)\n"
            f"Range ${data['day_low']:.2f}–${data['day_high']:.2f} · Synthetic quote as of {data['as_of']}.")


def reply(message, context=None):
    if isinstance(message, ToolMessage):
        return AIMessage(render(message))
    text = message.text.strip()
    block = BLOCK.fullmatch(text)
    if block:
        return AIMessage(f"{block[1].upper()} is blocked in this demo profile.")
    if context is None:
        context, question = resolve({}, text)
        if question:
            return AIMessage(question)
    if context.get("semantic") and classify(text):
        return AIMessage("Saved to your memory. You can edit or delete it in the Memory panel.")
    if context.get("matches") and context.get("last_intent") not in {"trade", "recall"} and not symbols(text):
        return AIMessage("Related memories from earlier chats:\n" + "\n".join(
            "- " + item["text"] for item in context["matches"]))
    ticker = context.get("active_ticker")
    intent = context.get("last_intent")
    orders = context.get("requested_orders")
    if orders:
        return AIMessage("", tool_calls=[
            {"name": "place_paper_trade", "args": order, "id": uuid4().hex}
            for order in orders
        ])
    if intent == "recall":
        history = context.get("previous_tickers", [])
        return AIMessage(f"You first asked about {history[0]}." if history else "No earlier ticker found.")
    if len(symbols(text)) > 1:
        return AIMessage("Which ticker should I research first?")
    if intent == "filing":
        name = "search_filings"
        query = re.sub(r"^.*?filings? (?:for|about) ", "", text, flags=re.I).strip(".?!")
        if re.search(r"\brisk[s]?\b", text, re.I):
            query = "10-Q risk" if re.search(r"10[- ]?q|quarterly", text, re.I) else "risk"
        elif "management" in text.lower():
            query = "management"
        args = {"query": query}
        if ticker:
            args["ticker"] = ticker
    elif ticker and (intent == "quote" or symbols(text)):
        name = "get_quote"
        args = {"ticker": ticker}
    else:
        if market.research_mode():
            return AIMessage("Which ticker do you mean? Try “Quote AAPL” or “MSFT risks”.")
        return AIMessage("Which ticker do you mean? Try “Quote NVLX” or “HRBR risks”.")
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": uuid4().hex}])


class DemoModel(BaseChatModel):
    @property
    def _llm_type(self):
        return "paperdesk-demo"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=self.answer(messages))])

    @staticmethod
    def answer(messages):
        context = None
        if messages[0].type == "system" and '"conversation"' in messages[0].text:
            saved = json.loads(messages[0].text.rsplit("\n", 1)[-1])
            context = dict(saved["conversation"], matches=saved.get("relevant_memories"), semantic=saved.get("semantic"))
        return reply(messages[-1], context)

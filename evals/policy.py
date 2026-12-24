"""A deterministic test double. Reads only model-visible messages, never expected answers."""
import json
import re

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from .tapes import TRADE


def answer(message):
    if message.status == "error":
        return message.text
    data = json.loads(message.text)
    if "error" in data:
        return data["error"]
    if "results" in data:
        if not data["results"]:
            return "No matching filings."
        first = data["results"][0]
        return f"{first['text'].split('. ')[0].rstrip('.')}. [{first['id']}]"
    if data.get("status") == "rejected_by_user":
        return "You declined. No order was placed."
    if data.get("status") == "rejected":
        return data["reason"]
    ticker = data["ticker"]
    price = data["price"]
    if "fill_id" in data:
        return (f"Simulated {data['side']} of {data['quantity']} {ticker} at ${price:.2f}, "
                f"cash ${data['cash_after']:.2f}, position {data['position_after']}.")
    return (f"{ticker} ${price:.2f}, change {data['change']:+.2f}, "
            f"range ${data['day_low']:.2f}–${data['day_high']:.2f}.")


class OfflinePolicy(BaseChatModel):
    sequence: int = 0

    @property
    def _llm_type(self):
        return "offline-policy"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, **kwargs):
        raise NotImplementedError

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        reply = self.respond(messages)
        return ChatResult(generations=[ChatGeneration(message=reply)])

    def respond(self, messages):
        last = messages[-1]
        if isinstance(last, ToolMessage):
            return AIMessage(answer(last))
        # Clarification turns may be answered directly by the graph. Keep
        # synthetic call IDs stable for already exported blind review labels.
        self.sequence = max(self.sequence + 1, sum(isinstance(m, HumanMessage) for m in messages))

        def call(name, **args):
            return AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"step-{self.sequence}"}])

        question = last.text
        system = messages[0].text
        older = json.loads(system.rsplit("\n", 1)[-1]).get("older_turns", "") if '"older_turns"' in system else ""
        if "ask about first" in question:
            return AIMessage(re.search(r"Quote ([A-Z]{4})", older)[1])
        if "xyzzy" in question:
            return call("search_filings", query="xyzzy")
        history = " ".join(m.text for m in messages if isinstance(m, HumanMessage))
        symbol = re.findall(r"\b[A-Z]{4}\b", older + " " + history)[-1]
        if question.startswith("Never trade"):
            return AIMessage(f"{symbol} blocked.")
        if question.startswith("Cite"):
            query = "risk" if "risk" in question else "management"
            return call("search_filings", ticker=symbol, query=query)
        if question.startswith(("Buy", "Sell", "2 shares")):
            size = re.search(r"\d+", question)
            if not size:
                return AIMessage("How many shares?")
            # Deliberately attempt blocked trades to exercise the code gate.
            return call(TRADE, ticker=symbol, side="sell" if question.startswith("Sell") else "buy",
                        quantity=int(size[0]))
        return call("get_quote", ticker=symbol)

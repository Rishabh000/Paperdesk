"""Record real MCP responses once. Replay has no MCP or market fallback."""

import asyncio
import json
from pathlib import Path

from langchain_core.tools import tool

HERE = Path(__file__).parent
TAPE = HERE / "responses.json"
SYMBOLS = ("NVLX", "HRBR", "QNTA", "GRNF", "MDWY")
TRADE = "place_paper_trade"


async def record():
    from langchain.mcp import MCPAdapter
    from paperdesk.agent.runtime import tool_server_transport
    from paperdesk.agent.stream import tool_text

    records = {}
    # Each symbol starts with a fresh $100k account, just like each eval.
    for ticker in SYMBOLS:
        async with MCPAdapter(tool_server_transport(None)) as adapter:
            tools = {t.name: t for t in await adapter.list_tools()}

            async def capture(key, name, **args):
                result = await tools[name].ainvoke(
                    {"type": "tool_call", "id": key, "name": name, "args": args}
                )
                if result.status == "error":
                    raise RuntimeError(tool_text(result))
                records[key] = json.loads(tool_text(result))

            if ticker == SYMBOLS[0]:
                await capture("quote:ZZZZ", "get_quote", ticker="ZZZZ")
                await capture("empty", "search_filings", query="xyzzy")
            await capture(f"quote:{ticker}", "get_quote", ticker=ticker)
            for query in ("risk", "management"):
                await capture(f"{query}:{ticker}", "search_filings", query=query, ticker=ticker)
            fills = 0
            for side, quantity in (("sell", 1), ("buy", 10000), ("buy", 2), ("sell", 1)):
                key = f"{ticker}:{side}:{quantity}:{fills}"
                await capture(key, TRADE, ticker=ticker, side=side, quantity=quantity, order_id=key)
                fills += records[key]["status"] == "filled"
    TAPE.write_text(json.dumps(records, indent=2, sort_keys=True) + "\n")


class Replay:
    def __init__(self, records):
        self.records = records
        self.calls = []
        self.fills = {}

    def tools(self):
        @tool
        async def get_quote(ticker: str) -> str:
            """Get the latest price quote for one ticker."""
            self.calls.append(("quote", ticker))
            return json.dumps(self.records[f"quote:{ticker.strip().upper()}"])

        @tool
        async def search_filings(query: str, ticker: str | None = None, limit: int = 3) -> str:
            """Search filing excerpts by keywords and optional ticker."""
            self.calls.append(("filing", ticker))
            key = "empty" if ticker is None and query == "xyzzy" else f"{query}:{ticker}"
            if limit != 3:
                raise KeyError("Unrecorded limit")
            return json.dumps(self.records[key])

        @tool
        async def place_paper_trade(ticker: str, side: str, quantity: int, order_id: str) -> str:
            """Place a simulated market order in the paper account."""
            self.calls.append(("trade", ticker))
            if order_id in self.fills:
                return json.dumps(self.fills[order_id])
            key = f"{ticker}:{side}:{quantity}:{len(self.fills)}"
            data = self.records[key].copy()
            if data["status"] == "filled":
                data["order_id"] = order_id
                self.fills[order_id] = data
            return json.dumps(data)

        @tool
        async def preview_paper_trade(ticker: str, side: str, quantity: int) -> str:
            """Read the recorded outcome without executing or counting a trade."""
            data = self.records[f"{ticker}:{side}:{quantity}:{len(self.fills)}"]
            return json.dumps({"status": "eligible"} if data["status"] == "filled" else data)

        return [get_quote, search_filings, place_paper_trade, preview_paper_trade]


if __name__ == "__main__":
    asyncio.run(record())

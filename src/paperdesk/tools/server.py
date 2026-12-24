"""The MCP tool server.

Run it on its own with:  python -m paperdesk.tools.server

The agent never imports these functions. It launches this module as a
subprocess and talks to it over MCP (stdio), the same way it would talk to any
third-party MCP server. That separation is the point: tools can be swapped,
versioned and tested without touching the agent.

The docstring of each tool is what the model reads when deciding whether and
how to call it, so the docstrings are written for the model.
"""

from __future__ import annotations

import os
from typing import Any

from fastmcp import FastMCP

from paperdesk.tools import market
from paperdesk.tools.broker import PaperBroker
from paperdesk.tools.ledger import ledger_from_env, PostgresLedger

mcp = FastMCP(
    "paperdesk-tools",
    instructions="Market snapshots and a simulated brokerage account.",
)
# The account lives in Postgres when DATABASE_URL is set, otherwise in memory.
broker = PaperBroker(ledger_from_env())


@mcp.tool
def get_quote(ticker: str) -> dict[str, Any]:
    """Get the latest price quote for one ticker.

    Returns price, previous close, change, day range and volume. If the ticker
    is unknown, returns an error with the list of known tickers.
    """
    return market.quote(ticker)


@mcp.tool
def search_filings(query: str, ticker: str | None = None, limit: int = 3) -> dict[str, Any]:
    """Search excerpts from company filings (10-K and 10-Q).

    Args:
        query: Keywords describing what to look for, e.g. "customer concentration".
        ticker: Supply one company ticker. Required for SEC EDGAR.
            The latest 10-K is searched by default. Include 10-Q in the query for quarterly results.
        limit: Maximum number of excerpts to return (1 to 5).

    Each result has an id, form type, filing date, section and the excerpt text.
    Quote the id when you cite a result.
    """
    return market.search_filings(query, ticker, limit)


@mcp.tool
def place_paper_trade(ticker: str, side: str, quantity: int, order_id: str | None = None,
                      account_id: str | None = None, policy: dict | None = None) -> dict[str, Any]:
    """Place a SIMULATED market order in the paper-trading account.

    Args:
        ticker: The ticker to trade.
        side: "buy" or "sell".
        quantity: Whole number of shares, greater than zero.

    Fills immediately at the current quote. Returns the fill, the cash balance
    and the resulting position, or a rejection with the reason. No real order
    is placed.
    """
    # order_id is filled in by the agent, not the model: the graph hides it
    # from the schema the model sees and sets it to a value that is unique to
    # the tool call. Repeating a call with the same id returns the first fill.
    return account(account_id).place(ticker, side, quantity, order_id, policy=policy)


_memory_accounts = {}


def account(account_id):
    if not account_id:
        return broker
    if os.getenv("DATABASE_URL"):
        return PaperBroker(PostgresLedger(os.environ["DATABASE_URL"], account_id, initialize=False))
    return _memory_accounts.setdefault(account_id, PaperBroker())


@mcp.tool
def preview_paper_trade(ticker: str, side: str, quantity: int, account_id: str | None = None,
                        policy: dict | None = None) -> dict[str, Any]:
    """Validate a proposed order without placing it."""
    return account(account_id).place(ticker, side, quantity, preview=True, policy=policy)


def main() -> None:
    # stdio is the default transport. Nothing but MCP messages may be written
    # to stdout, so the startup banner is switched off.
    mcp.run(show_banner=False)


if __name__ == "__main__":
    main()

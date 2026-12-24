"""A simulated brokerage account. No real orders are ever placed.

This module holds the trading rules. Where the account is stored (memory or
Postgres) is the ledger's business; see ledger.py.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from paperdesk.tools import market
from paperdesk.tools.constraints import violation
from paperdesk.tools.ledger import STARTING_CASH, Account, Ledger, MemoryLedger

__all__ = ["STARTING_CASH", "PaperBroker"]

SIDES = ("buy", "sell")


@dataclass
class PaperBroker:
    ledger: Ledger = field(default_factory=MemoryLedger)

    def place(self, ticker: str, side: str, quantity: int, order_id: str | None = None, *,
              preview: bool = False, policy: dict | None = None) -> dict[str, Any]:
        """Fill a market order at the latest available snapshot price, or return why it was rejected.

        order_id makes the call safe to repeat. If an order with the same id
        has already filled, that fill is returned again and nothing is traded.
        The agent sets it, so a tool call that is retried after a timeout or a
        crash cannot buy twice.
        """
        with self.ledger.open() as account:
            earlier = account.fill_for(order_id)
            if earlier is not None:
                return earlier
            rules = policy if isinstance(self.ledger, MemoryLedger) and policy is not None else account.policy
            return self._place(account, ticker, side, quantity, order_id, rules, preview)

    def account(self) -> Account:
        """A copy of the account as it stands now."""
        with self.ledger.open() as account:
            return copy.deepcopy(account)

    def _place(
        self, account: Account, ticker: str, side: str, quantity: int, order_id: str | None, rules: dict, preview: bool
    ) -> dict[str, Any]:
        symbol = market.normalize_ticker(ticker)
        side = side.strip().lower()

        if not symbol.isascii() or not symbol.isalpha() or len(symbol) > 5:
            return self._rejected(account, "Invalid ticker.")
        if side not in SIDES:
            return self._rejected(account, f"Side must be one of {list(SIDES)}, got '{side}'.")
        if not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
            return self._rejected(account, "Quantity must be a positive whole number of shares.")

        if quantity > 2_147_483_647:
            return self._rejected(account, "Share count exceeds the paper ledger capacity.")
        if symbol in rules.get("blocked_tickers", []):
            return self._rejected(account, f"Saved restriction blocks {symbol}.")
        quote = market.quote(symbol)
        if "error" in quote:
            extra = {"known_tickers": quote["known_tickers"]} if "known_tickers" in quote else {}
            return self._rejected(account, quote["error"], **extra)
        price = quote["price"]
        value = Decimal(str(price)) * quantity
        if not value.is_finite() or value < Decimal("0.01"):
            return self._rejected(account, "Invalid order value.")
        reason = violation(rules, symbol, side, quantity, account.cash, account.today, quote, value)
        if reason:
            return self._rejected(account, reason)
        notional = float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
        held = account.positions.get(symbol, 0)

        if side == "buy" and notional > account.cash:
            return self._rejected(
                account, f"Insufficient cash: order costs {notional:.2f} but only {account.cash:.2f} is available.",
            )
        if side == "buy" and held + quantity > 2_147_483_647:
            return self._rejected(account, "Position exceeds the paper ledger capacity.")
        if side == "sell" and quantity > held:
            return self._rejected(account, f"Cannot sell {quantity} shares of {symbol}: only {held} held.")
        if preview:
            return {"status": "eligible"}

        if side == "buy":
            account.cash = round(account.cash - notional, 2)
            account.positions[symbol] = held + quantity
        else:
            account.cash = round(account.cash + notional, 2)
            remaining = held - quantity
            if remaining:
                account.positions[symbol] = remaining
            else:
                account.positions.pop(symbol, None)

        result = {
            "status": "filled",
            "simulated": True,
            "fill_id": f"paper-{len(account.fills) + 1:04d}",
            "ticker": symbol,
            "side": side,
            "quantity": quantity,
            "price": price,
            "notional": notional,
            "cash_after": account.cash,
            "position_after": account.positions.get(symbol, 0),
            "data_source": market.DATA_SOURCE,
        }
        if market.public_quotes():
            result.update(data_source=quote["data_source"], as_of=quote["as_of"],
                          retrieved_at=quote["retrieved_at"])
        if order_id is not None:
            result["order_id"] = order_id
        account.fills.append(result)
        account.today += 1
        return result

    def _rejected(self, account: Account, reason: str, **extra: Any) -> dict[str, Any]:
        return {
            "status": "rejected",
            "simulated": True,
            "reason": reason,
            **extra,
            "cash_after": account.cash,
            "data_source": "Twelve Data" if market.public_quotes() else market.DATA_SOURCE,
        }

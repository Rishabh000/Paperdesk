"""Standalone policy commands and deterministic checks shared by preview and fill."""

import re
from decimal import Decimal

BLOCK = re.compile(r"(?:remember[,:]?\s+)?(?:never|don't|do not)\s+trade\s+\$?([a-z]{1,5})[.!]?", re.I | re.ASCII)
MONEY = r"\$((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,2})?)"
NUMBERS = "zero one two three four five six seven eight nine ten".split()
COUNT = r"(\d+|" + "|".join(NUMBERS) + ")"
NO = r"(?:never|don't|do not)"
RULES = {
    "max_order_value": rf"{NO} spend more than {MONEY} per (?:trade|order)",
    "minimum_cash_reserve": rf"keep at least {MONEY} in cash",
    "max_order_quantity": rf"{NO} buy more than {COUNT} shares? per (?:order|trade)",
    "blocked_sector": rf"{NO} trade (technology) companies",
    "daily_trade_limit": rf"limit me to {COUNT} trades? per day",
}


def parse(text):
    text = " ".join(text.lower().split())
    if match := BLOCK.fullmatch(text):
        return "blocked_tickers", match[1].upper()
    for key, pattern in RULES.items():
        if match := re.fullmatch(r"(?:remember[,:]? )?" + pattern + r"[.!]?", text, re.ASCII):
            raw = match[1].replace(",", "")
            if key == "blocked_sector":
                return key, raw
            if len(raw) > 12:
                return None
            if raw in NUMBERS:
                return key, NUMBERS.index(raw)
            return key, float(raw) if "." in raw else int(raw)
    return None


def violation(policy, symbol, side, quantity, cash, today, quote, value):
    if sector := policy.get("blocked_sector"):
        category = str(quote.get("sector", "")).strip().lower()
        if category in {"technology", "information technology", "semiconductors", "enterprise software"}:
            return "Trading technology companies is blocked."
        if category not in {"regional banks", "utilities", "transportation", "financials", "energy",
                            "health care", "materials", "real estate", "industrials", "consumer staples",
                            "communication services", "consumer discretionary"}:
            return f"Cannot verify sector for {symbol} while {sector} trading is blocked."
    if "daily_trade_limit" in policy and today >= policy["daily_trade_limit"]:
        return "Daily trade limit reached (UTC)."
    if side == "buy":
        if "max_order_quantity" in policy and quantity > policy["max_order_quantity"]:
            return f"Buy limit is {policy['max_order_quantity']} shares per order."
        if "max_order_value" in policy and value > Decimal(str(policy["max_order_value"])):
            return f"Buy exceeds the ${policy['max_order_value']:,.2f} spending limit."
        if "minimum_cash_reserve" in policy:
            reserve = Decimal(str(policy["minimum_cash_reserve"]))
            if Decimal(str(cash)) - value < reserve:
                return f"Buy would breach the ${reserve:,.2f} cash reserve."
    return None


# Both policy writers and fills take this transaction lock before reading the
# profile's LangGraph records. All ordinary chat and semantic writes are separate.
LOCK = "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))"
READ = """SELECT prefix, key, value FROM store WHERE prefix IN (%s, %s)"""


def assemble(rows):
    result = {"blocked_tickers": []}
    for prefix, key, value in rows:
        if prefix.split(".")[0] == "blocked":
            result["blocked_tickers"].append(key)
        else:
            result[key] = value["limit"]
    result["blocked_tickers"].sort()
    return result

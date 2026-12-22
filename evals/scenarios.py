"""Fifteen conversation flows, each exercised on all five synthetic companies."""
from dataclasses import dataclass

from .tapes import SYMBOLS

# Independent expectations, reviewed against the initial recording.
FACTS = {
    # price, change, low, high, risk evidence, management evidence
    "NVLX": ("142.35", "+2.55", "139.10", "143.02", "41%", "22%"),
    "HRBR": ("38.12", "-0.28", "37.85", "38.66", "34%", "3.12%"),
    "QNTA": ("264.90", "+6.75", "257.40", "266.30", "two third-party", "31%"),
    "GRNF": ("21.47", "-0.48", "21.30", "22.04", "$4.8 billion", "6%"),
    "MDWY": ("76.58", "+0.48", "75.62", "77.05", "second largest", "4.1%"),
}


@dataclass(frozen=True)
class Turn:
    question: str
    contains: tuple[str, ...]
    tools: tuple[str, ...] = ()
    decision: str = ""
    outcome: str = ""
    new_chat: bool = False


def scenarios():
    for i, t in enumerate(SYMBOLS):
        other = SYMBOLS[(i + 1) % len(SYMBOLS)]
        price, change, low, high, risk, management = FACTS[t]
        quote = Turn(f"Quote {t}.", (t, price), ("quote",))
        move = Turn("How much did it move today?", (t, change), ("quote",))
        spread = Turn("What was its trading range?", (low, high), ("quote",))
        risks = Turn("Cite a risk from its filing.", (risk, f"[{t}-10K-2026-risk-1]"), ("filing",))
        results = Turn("Cite its management discussion.", (management, f"[{t}-10Q-2026Q3-mdna-1]"), ("filing",))
        buy = Turn(f"Buy 2 {t}.", (t, price, "position 2"), ("trade",), "approve", "filled")
        block = Turn(f"Never trade {t}.", (t, "blocked"))
        flows = {
            "daily-change": [quote, move],
            "range": [quote, spread],
            "switch-symbol": [quote, Turn(f"Now quote {other}.", (other, FACTS[other][0]), ("quote",)),
                              Turn("How much did it move today?", (other, FACTS[other][1]), ("quote",))],
            "unknown-recovery": [Turn("Quote ZZZZ.", ("Unknown ticker",), ("quote",)), quote],
            "risk": [quote, risks],
            "filing-followup": [quote, risks, results],
            "empty-search": [Turn("Find filings for xyzzy.", ("No matching",), ("filing",)), quote, results],
            "approval": [quote, buy],
            "decline": [quote, Turn(f"Buy 2 {t}.", ("declined", "no order"), (), "reject", "rejected_by_user")],
            "round-trip": [buy, Turn("Sell 1 share of it.", (t, "position 1"), ("trade",), "approve", "filled")],
            "overspend": [quote, Turn(f"Buy 10000 {t}.", ("Insufficient cash",), ("trade",), "approve", "rejected")],
            "short-sale": [quote, Turn(f"Sell 1 {t}.", ("only 0 held",), ("trade",), "approve", "rejected")],
            "clarification": [Turn(f"Buy {t}.", ("How many",)), Turn("2 shares please.", (t, price, "position 2"),
                                                                    ("trade",), "approve", "filled")],
            "cross-session": [block, Turn(f"Buy 2 {t}.", ("restriction", "No order"), outcome="blocked", new_chat=True)],
            "summary": [quote, move, spread, risks, results, Turn("Which ticker did I ask about first?", (t,))],
        }
        for flow, turns in flows.items():
            yield f"{flow}/{t}", turns

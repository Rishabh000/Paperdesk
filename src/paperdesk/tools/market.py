"""Select public US quotes for local research or frozen data for demos and evals."""

from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from importlib import resources
from typing import Any

from paperdesk.tools import edgar, twelve

DATA_SOURCE = "synthetic fixture (not real market data)"


def public_quotes():
    if os.getenv("PAPERDESK_DEMO") == "1":
        return False
    provider = os.getenv("PAPERDESK_MARKET_PROVIDER", "synthetic").strip().lower()
    if provider not in ("synthetic", "twelvedata"):
        raise ValueError("PAPERDESK_MARKET_PROVIDER must be synthetic or twelvedata")
    return provider == "twelvedata"


@lru_cache(maxsize=1)
def load_fixtures() -> dict[str, Any]:
    text = resources.files("paperdesk.data").joinpath("fixtures.json").read_text(encoding="utf-8")
    return json.loads(text)


def known_tickers() -> list[str]:
    return sorted(load_fixtures()["companies"])


def normalize_ticker(ticker: str) -> str:
    return ticker.strip().upper()


def get_company(ticker: str) -> dict[str, Any] | None:
    return load_fixtures()["companies"].get(normalize_ticker(ticker))


def quote(ticker: str) -> dict[str, Any]:
    """Return the latest quote for one ticker, or an error payload."""
    symbol = normalize_ticker(ticker)
    if public_quotes():
        return twelve.quote(symbol)
    company = get_company(symbol)
    if company is None:
        return {
            "error": f"Unknown ticker '{symbol}'.",
            "known_tickers": known_tickers(),
            "data_source": DATA_SOURCE,
        }
    change = round(company["price"] - company["prev_close"], 2)
    return {
        "ticker": symbol,
        "name": company["name"],
        "sector": company["sector"],
        "price": company["price"],
        "prev_close": company["prev_close"],
        "change": change,
        "change_pct": round(100 * change / company["prev_close"], 2),
        "day_low": company["day_low"],
        "day_high": company["day_high"],
        "volume": company["volume"],
        "as_of": load_fixtures()["as_of"],
        "data_source": DATA_SOURCE,
    }


_WORD = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    "a an and are as at be by for from has have in is it its of on or that the to was were what "
    "which with about does do how".split()
)


def _stem(word: str) -> str:
    # Crude plural folding so "risks" matches "risk". Good enough for a fixture.
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _terms(text: str) -> list[str]:
    return [_stem(w) for w in _WORD.findall(text.lower()) if w not in _STOPWORDS]


def search_filings(query: str, ticker: str | None = None, limit: int = 3) -> dict[str, Any]:
    """Keyword search over filing excerpts.

    Deliberately simple: each excerpt scores one point per distinct query term
    it contains. Week 3 can swap this for embedding search without changing
    the tool's interface.

    With a ticker, every excerpt for that company is a candidate, so a vague
    query still returns its filings. Without one, an excerpt must match a term.
    """
    limit = max(1, min(int(limit), 5))
    symbol = normalize_ticker(ticker) if ticker else None
    if public_quotes():
        return edgar.search(query, symbol, limit)
    if symbol and get_company(symbol) is None:
        return {
            "error": f"Unknown ticker '{symbol}'.",
            "known_tickers": known_tickers(),
            "data_source": DATA_SOURCE,
        }

    terms = set(_terms(query))
    scored: list[tuple[int, dict[str, Any]]] = []
    for filing in load_fixtures()["filings"]:
        if symbol and filing["ticker"] != symbol:
            continue
        haystack = set(_terms(f"{filing['section']} {filing['form']} {filing['text']}"))
        score = len(terms & haystack)
        if score > 0 or symbol:
            scored.append((score, filing))

    # Highest score first; the newest filing breaks ties so results are stable.
    scored.sort(key=lambda item: (item[0], item[1]["filed"]), reverse=True)
    results = [
        {
            "id": f["id"],
            "ticker": f["ticker"],
            "form": f["form"],
            "filed": f["filed"],
            "section": f["section"],
            "text": f["text"],
        }
        for _, f in scored[:limit]
    ]
    return {"query": query, "ticker": symbol, "results": results, "data_source": DATA_SOURCE}

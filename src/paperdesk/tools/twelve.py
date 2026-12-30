"""On-demand US stock snapshots. Only the MCP process needs the key."""
import math
import os
import re
import time
from collections import OrderedDict, deque
from datetime import date
from threading import Lock

import httpx

SOURCE = "Twelve Data"
_cache = OrderedDict()
_lock = Lock()
_attempts = deque()


def _reserve(now):
    """Called under the cache lock. Failed requests also consume quota."""
    minute = int(os.getenv("PAPERDESK_TWELVE_RPM", "8"))
    day = int(os.getenv("PAPERDESK_TWELVE_RPD", "800"))
    while _attempts and _attempts[0] <= now - 86400:
        _attempts.popleft()
    if len(_attempts) >= day:
        return "Twelve Data daily limit reached. Try later."
    if minute <= 0 or (len(_attempts) >= minute and _attempts[-minute] > now - 60):
        return "Twelve Data minute limit reached. Try later."
    _attempts.append(now)
    return None


def _price(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError
    return number


def _fetch(symbol, key):
    response = httpx.get("https://api.twelvedata.com/quote", params={"symbol": symbol, "country": "United States"},
                         headers={"Authorization": "apikey " + key}, timeout=7)
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError
    if response.is_error or data.get("status") == "error":
        reason = {429: "Twelve Data quota reached. Retry later.",
                  401: "Twelve Data authentication failed.",
                  403: "Quote unavailable on this Twelve Data plan.",
                  404: "Unknown US ticker."}.get(data.get("code", response.status_code),
                                                 "Twelve Data could not return the quote.")
        return {"error": reason}
    if data["symbol"] != symbol or data["currency"] != "USD":
        raise ValueError
    price, previous = _price(data["close"]), _price(data["previous_close"])
    low, high = _price(data["low"]), _price(data["high"])
    if not low <= price <= high:
        raise ValueError
    return {
        **({"sector": data["sector"]} if data.get("sector") else {}),
        "ticker": symbol, "name": data["name"], "exchange": data["exchange"], "currency": "USD",
        "price": price, "prev_close": previous, "change": round(price - previous, 4),
        "change_pct": round(100 * (price - previous) / previous, 2),
        "day_low": low, "day_high": high,
        "volume": int(data["volume"]) if data.get("volume") is not None else None,
        "as_of": date.fromisoformat(data["datetime"]).isoformat(),
        "market_open": data.get("is_market_open"),
        "retrieved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def quote(symbol):
    result = {"ticker": symbol, "data_source": SOURCE}
    if not re.fullmatch(r"[A-Z]{1,5}", symbol):
        return {**result, "error": "Enter one US stock ticker (1–5 letters)."}
    key = os.getenv("TWELVE_DATA_API_KEY", "").strip()
    if not key:
        return {**result, "error": "Missing TWELVE_DATA_API_KEY."}
    # Serialize cache misses so simultaneous requests for a symbol share a quote.
    with _lock:
        expires, cached = _cache.get(symbol, (0, None))
        if time.monotonic() < expires:
            return cached.copy()
        try:
            ttl = int(os.getenv("PAPERDESK_QUOTE_CACHE_SECONDS", "60"))
            if error := _reserve(time.monotonic()):
                return {**result, "error": error}
            result.update(_fetch(symbol, key))
        except (httpx.HTTPError, ValueError, KeyError, TypeError, OverflowError):
            result["error"] = "Twelve Data quote unavailable or invalid. Try again later."
        if "error" not in result and ttl > 0:
            _cache[symbol] = (time.monotonic() + ttl, result.copy())
            _cache.move_to_end(symbol)
            if len(_cache) > 256:
                _cache.popitem(last=False)
        return result

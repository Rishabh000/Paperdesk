"""Read public 10-K and 10-Q excerpts from SEC EDGAR for local research."""
import os
import re
import time
from collections import OrderedDict
from html.parser import HTMLParser
from threading import Lock

import httpx

_lock = Lock()
_last = 0.0
_cache = OrderedDict()


def contact():
    value = os.getenv("SEC_USER_AGENT", "").strip()
    if not value.isascii() or not re.fullmatch(r"[ -~]+ [^ @]+@[^ @]+\.[a-zA-Z]{2,}", value):
        return ""
    if re.search(r"@example\.(com|net|org)$|your-real-email|your-email@", value, re.I):
        return ""
    return value


def _read(url, parse, ttl):
    global _last
    with _lock:
        expiry, value = _cache.get(url, (0, None))
        if expiry > time.monotonic():
            _cache.move_to_end(url)
            return value
        # Stay below SEC's aggregate 10 requests/second in this single-worker app.
        time.sleep(max(0, _last + 0.25 - time.monotonic()))
        _last = time.monotonic()
        response = httpx.get(url, headers={"User-Agent": contact()}, timeout=5)
        response.raise_for_status()
        value = parse(response)
        _cache[url] = (time.monotonic() + ttl, value)
        if len(_cache) > 16:
            _cache.popitem(last=False)
        return value


class _Text(HTMLParser):
    """Preserve inline XBRL values but omit hidden metadata, styles and scripts."""
    def __init__(self):
        super().__init__()
        self.skip = None
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if self.skip:
            return
        if tag in {"head", "script", "style", "ix:header", "ix:hidden"}:
            self.skip = tag
        elif tag in {"p", "br", "div", "tr", "li", "h1", "h2", "h3"}:
            self.parts.append("\n")
        elif tag in {"td", "th"}:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag == self.skip:
            self.skip = None

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data.replace("\n", " ").replace("\r", " "))


def _paragraphs(response):
    parser = _Text()
    parser.feed(response.text)
    parser.close()
    return [" ".join(line.split()) for line in "".join(parser.parts).splitlines() if line.strip()]


def _tickers(response):
    return {item["ticker"]: int(item["cik_str"]) for item in response.json().values()}


def _recent(response):
    return response.json()["filings"]["recent"]


def _excerpts(lines, words, limit):
    section = "Filing"
    matches = []
    for index, line in enumerate(lines):
        if len(line) < 150 and re.match(r"item\s+\d|risk factors", line, re.I):
            section = line
        if len(line) < 55:
            continue
        for offset in range(0, len(line), 700):
            chunk = line[offset:offset + 700]
            tokens = {w.rstrip("s") for w in re.findall("[a-z0-9]+", chunk.lower())}
            score = len(words & tokens)
            if "risk" in words and "risk factor" in section.lower():
                score += 3
            elif "risk" in words and "risk factors" in chunk.lower() and "item 1a" in chunk.lower():
                continue
            if score:
                matches.append((score, index, offset, section, chunk))
    return sorted(matches, key=lambda m: -m[0])[:limit]


def search(query, symbol, limit):
    result = {"query": query, "ticker": symbol, "data_source": "SEC EDGAR", "results": []}
    if not contact():
        return {**result, "error": "Set SEC_USER_AGENT with an application name and real contact email."}
    if not symbol or not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,9}", symbol):
        return {**result, "error": "Provide one US company ticker for EDGAR research."}
    form = "10-Q" if re.search(r"10[- ]?q\b|quarterly", query, re.I) else "10-K"
    words = {w.rstrip("s") for w in re.findall("[a-z0-9]+", query.lower())}
    words -= {symbol.lower().rstrip("s"), "10", "k", "q", "10k", "10q", "the", "a", "of",
              "in", "for", "and", "annual", "quarterly", "latest", "filing", "report", "what", "are"}
    try:
        tickers = _read("https://www.sec.gov/files/company_tickers.json", _tickers, 86400)
        cik = tickers.get(symbol)
        if not cik:
            return {**result, "error": "Ticker absent from the SEC directory."}
        recent = _read(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", _recent, 900)
        if form not in recent["form"]:
            return {**result, "error": f"No recent {form} found for {symbol}."}
        i = recent["form"].index(form)
        accession = recent["accessionNumber"][i]
        doc = recent["primaryDocument"][i]
        if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession) or not re.fullmatch(r"[\w.-]+\.html?", doc, re.I):
            raise ValueError
        url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{doc}"
        filing = {"ticker": symbol, "form": form, "filed": recent["filingDate"][i], "url": url}
        result["filing"] = filing
        lines = _read(url, _paragraphs, 86400)
        for _, index, offset, section, text in _excerpts(lines, words or {"business", "operation"}, limit):
            result["results"].append({**filing, "id": f"{accession}-{index}-{offset}",
                                      "section": section, "text": text})
    except (httpx.HTTPError, KeyError, IndexError, ValueError, TypeError, AttributeError):
        return {**result, "error": "EDGAR filing unavailable or unreadable. Retry later."}
    return result

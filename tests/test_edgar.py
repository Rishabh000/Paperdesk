import httpx
import pytest

from paperdesk.tools import edgar, market
from paperdesk.agent.runtime import tool_server_transport


@pytest.fixture
def sec(monkeypatch):
    monkeypatch.setenv("PAPERDESK_MARKET_PROVIDER", "twelvedata")
    monkeypatch.setenv("SEC_USER_AGENT", "Paperdesk Analyst analyst@local.test")
    monkeypatch.delenv("PAPERDESK_DEMO", raising=False)
    edgar._cache.clear()
    monkeypatch.setattr(edgar, "_last", 0)
    requests = []

    def get(url, headers, timeout):
        assert headers == {"User-Agent": "Paperdesk Analyst analyst@local.test"}
        requests.append(url)
        request = httpx.Request("GET", url)
        if url.endswith("company_tickers.json"):
            return httpx.Response(200, request=request, json={"0": {"ticker": "AAPL", "cik_str": 320193}})
        if url.endswith("CIK0000320193.json"):
            return httpx.Response(200, request=request, json={"filings": {"recent": {
                "form": ["8-K", "10-Q", "10-K"], "filingDate": ["", "2026-04-01", "2025-10-31"],
                "accessionNumber": ["", "0000320193-26-000001", "0000320193-25-000002"],
                "primaryDocument": ["", "quarter.htm", "annual.htm"]}}})
        return httpx.Response(200, request=request, text="""
            <ix:header>Risk confidential hidden content must be omitted completely from results.</ix:header>
            <div>Item 1A. Risk Factors</div><p>Revenue from <ix:nonNumeric>international</ix:nonNumeric>
            operations is subject to material currency exchange risks.</p>
            <p>Item 2. Properties</p>
            <p>See Item 1A under Risk Factors for more information about the company's activities.</p>""")

    monkeypatch.setattr(httpx, "get", get)
    yield requests
    edgar._cache.clear()


def test_search_and_cache(sec):
    result = market.search_filings("risks", "aapl")
    excerpt, = result["results"]
    assert excerpt["url"] == "https://www.sec.gov/Archives/edgar/data/320193/000032019325000002/annual.htm"
    assert excerpt["section"] == "Item 1A. Risk Factors" and "international" in excerpt["text"]
    assert "analyst@" not in str(result) and "confidential" not in str(result)
    assert market.search_filings("unrelated", "AAPL")["results"] == []
    assert len(sec) == 3
    assert market.search_filings("10-Q revenue", "AAPL")["results"][0]["form"] == "10-Q"
    assert len(sec) == 4


def test_no_contact_or_demo_never_calls_sec(sec, monkeypatch):
    assert tool_server_transport(None).env["SEC_USER_AGENT"] == edgar.contact()
    monkeypatch.setenv("SEC_USER_AGENT", "Paperdesk your-email@example.com")
    assert "SEC_USER_AGENT" in market.search_filings("risk", "AAPL")["error"]
    monkeypatch.setenv("PAPERDESK_DEMO", "1")
    assert "SEC_USER_AGENT" not in tool_server_transport(None).env
    assert market.search_filings("risk", "NVLX")["results"]
    assert not sec


def test_unavailable_sec(sec, monkeypatch):
    assert "error" in market.search_filings("risk")
    assert "error" in market.search_filings("risk", "NVLX")
    assert len(sec) == 1

    def fail(*args, **kwargs):
        raise httpx.TimeoutException("private request details")

    monkeypatch.setattr(httpx, "get", fail)
    result = market.search_filings("risk", "AAPL")
    assert result["error"] and "private" not in str(result) and not result["results"]

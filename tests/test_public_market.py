import httpx
import pytest

from paperdesk.tools import market, twelve
from paperdesk.tools.broker import PaperBroker
from paperdesk.agent.runtime import tool_server_transport


@pytest.fixture
def public(monkeypatch):
    monkeypatch.setenv("PAPERDESK_MARKET_PROVIDER", "twelvedata")
    monkeypatch.setenv("TWELVE_DATA_API_KEY", "test-key")
    monkeypatch.setenv("PAPERDESK_QUOTE_CACHE_SECONDS", "60")
    monkeypatch.delenv("PAPERDESK_DEMO", raising=False)
    twelve._cache.clear()
    calls = []
    data = dict(symbol="AAPL", name="Apple", exchange="NASDAQ", currency="USD", previous_close="100",
                close="102", low="99", high="103", volume="1200", datetime="2026-12-22", is_market_open=False)

    def get(url, params, headers, timeout):
        assert headers["Authorization"] == "apikey test-key"
        calls.append(params["symbol"])
        return httpx.Response(200, json=data)

    monkeypatch.setattr(httpx, "get", get)
    yield data, calls
    twelve._cache.clear()


def test_cached_quote_and_idempotent_paper_fill(public):
    data, calls = public
    broker = PaperBroker()
    quote = market.quote(" aapl ")
    assert quote["change_pct"] == 2 and not quote["market_open"]
    fill = broker.place("AAPL", "buy", 2, "one")
    assert fill["price"] == quote["price"] and fill["data_source"] == "Twelve Data"
    assert fill["simulated"] and fill["notional"] == 204
    twelve._cache.clear()
    assert broker.place("AAPL", "buy", 2, "one") == fill
    assert calls == ["AAPL"]


@pytest.mark.parametrize("invalid", [{"symbol": "MSFT"}, {"close": "NaN"}, {"currency": "GBP"},
                                     {"status": "error", "code": 429, "message": "test-key"}])
def test_bad_quote_cannot_fill(public, invalid):
    data, calls = public
    data.update(invalid)
    broker = PaperBroker()
    result = broker.place("AAPL", "buy", 1)
    assert result["status"] == "rejected" and not broker.account().positions
    assert "test-key" not in str(result)
    assert "error" in market.quote("AAPL,MSFT")
    assert calls == ["AAPL"]


def test_no_synthetic_fallback_or_key_in_demo(public, monkeypatch):
    _, calls = public
    assert "error" in market.quote("NVLX")
    assert not market.search_filings("risks", "NVLX")["results"]
    transport = tool_server_transport(None)
    assert transport.env["TWELVE_DATA_API_KEY"] == "test-key"
    assert "GOOGLE_API_KEY" not in transport.env
    monkeypatch.setenv("PAPERDESK_DEMO", "1")
    assert "TWELVE_DATA_API_KEY" not in tool_server_transport(None).env
    assert market.quote("NVLX")["price"] == 142.35
    assert calls == ["NVLX"]

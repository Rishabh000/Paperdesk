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
    twelve._attempts.clear()
    twelve._cache.clear()
    monkeypatch.setenv("PAPERDESK_TWELVE_RPM", "8")
    monkeypatch.setenv("PAPERDESK_TWELVE_RPD", "800")
    calls = []
    data = dict(symbol="AAPL", name="Apple", exchange="NASDAQ", currency="USD", previous_close="100",
                close="102", low="99", high="103", volume="1200", datetime="2026-12-22", is_market_open=False)

    def get(url, params, headers, timeout):
        assert headers["Authorization"] == "apikey test-key"
        calls.append(params["symbol"])
        return httpx.Response(200, json=data)

    monkeypatch.setattr(httpx, "get", get)
    yield data, calls
    twelve._attempts.clear()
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


def test_render_license_gate_and_mcp(public, monkeypatch):
    from docker.render_start import market_settings
    monkeypatch.delenv("PAPERDESK_TWELVE_PUBLIC_LICENSE", raising=False)
    monkeypatch.setenv("PAPERDESK_DEMO", "1")
    with pytest.raises(SystemExit, match="external display"):
        market_settings()
    monkeypatch.setenv("PAPERDESK_TWELVE_PUBLIC_LICENSE", "1")
    settings = market_settings()
    assert settings["PAPERDESK_MARKET_PROVIDER"] == "twelvedata"
    assert tool_server_transport(None).env["TWELVE_DATA_API_KEY"] == "test-key"
    assert market.quote("AAPL")["data_source"] == "Twelve Data"
    monkeypatch.delenv("TWELVE_DATA_API_KEY")
    with pytest.raises(SystemExit, match="TWELVE_DATA_API_KEY"):
        market_settings()


def test_quote_limits_cover_failures_and_expired_cache(public, monkeypatch):
    from types import SimpleNamespace
    data, calls = public
    monkeypatch.setenv("PAPERDESK_TWELVE_RPM", "1")
    monkeypatch.setenv("PAPERDESK_TWELVE_RPD", "2")
    clock = [100.]
    monkeypatch.setattr(twelve, "time", SimpleNamespace(monotonic=lambda: clock[0],
                                                       strftime=twelve.time.strftime, gmtime=twelve.time.gmtime))
    assert market.quote("AAPL")["price"] == 102
    assert market.quote("AAPL")["price"] == 102
    assert "minute limit" in market.quote("MSFT")["error"]
    clock[0] += 60
    data["close"] = "NaN"
    assert "error" in market.quote("AAPL")
    clock[0] += 60
    assert "daily limit" in market.quote("AAPL")["error"]
    assert calls == ["AAPL", "AAPL"]
    clock[0] += 86400
    data["close"] = "101"
    assert market.quote("AAPL")["price"] == 101


async def test_free_render_watchlist_and_approval(monkeypatch):
    from docker.render_start import market_settings
    from paperdesk.agent.demo import DemoModel
    from paperdesk.agent.runtime import open_agent
    from tests.test_api import client_for, parse_sse, new_thread_id
    monkeypatch.delenv("PAPERDESK_MARKET_PROVIDER")
    monkeypatch.setenv("TWELVE_DATA_API_KEY", "private-test")
    monkeypatch.setenv("SEC_USER_AGENT", "Paperdesk Analyst analyst@local.test")
    settings = market_settings()
    assert "TWELVE_DATA_API_KEY" not in settings
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    assert "TWELVE_DATA_API_KEY" not in tool_server_transport(None).env
    async with open_agent(DemoModel()) as graph, client_for(graph) as client:
        info = (await client.get("/api/demo")).json()
        assert info["edgar"] and not info["public_quotes"]
        assert [q["ticker"] for q in info["watchlist"]] == ["AAPL", "MSFT", "NVDA", "AMZN", "GOOGL"]
        assert "analyst@" not in str(info) and "private-test" not in str(info)
        thread = new_thread_id()
        response = await client.post("/api/chat", json={"thread_id": thread, "message": "Quote AAPL"})
        assert "Simulated price" in "".join(e.get("text", "") for e in parse_sse(response.text))
        response = await client.post("/api/chat", json={"thread_id": thread, "message": "Buy 2 aapl"})
        approval, = [e for e in parse_sse(response.text) if e["type"] == "approval_required"]
        trade, = approval["trades"]
        result = await client.post(f"/api/threads/{thread}/approval", json={"decisions": {trade["id"]: "approve"}})
        assert "Simulated buy" in "".join(e.get("text", "") for e in parse_sse(result.text))

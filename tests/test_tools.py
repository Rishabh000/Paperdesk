"""The tool logic, tested directly (no MCP, no model)."""

from paperdesk.tools import market
from paperdesk.tools.broker import STARTING_CASH, PaperBroker


def test_quote_for_known_ticker_is_case_insensitive():
    q = market.quote(" nvlx ")
    assert q["ticker"] == "NVLX"
    assert q["price"] == 142.35
    assert q["change"] == 2.55
    assert q["change_pct"] == 1.82
    assert "synthetic" in q["data_source"]


def test_quote_for_unknown_ticker_lists_known_ones():
    q = market.quote("AAPL")
    assert "Unknown ticker" in q["error"]
    assert q["known_tickers"] == ["GRNF", "HRBR", "MDWY", "NVLX", "QNTA"]


def test_search_ranks_the_best_match_first():
    out = market.search_filings("customer concentration revenue")
    assert out["results"][0]["id"] == "NVLX-10K-2026-risk-1"


def test_search_folds_plurals_and_respects_ticker_filter():
    out = market.search_filings("risks", ticker="hrbr")
    assert [r["id"] for r in out["results"]][0] == "HRBR-10K-2026-risk-1"
    assert {r["ticker"] for r in out["results"]} == {"HRBR"}


def test_search_without_a_match_returns_nothing_rather_than_noise():
    assert market.search_filings("zeppelin")["results"] == []


def test_search_limit_is_clamped():
    assert len(market.search_filings("revenue", limit=99)["results"]) <= 5
    assert len(market.search_filings("revenue", limit=0)["results"]) == 1


def test_search_with_unknown_ticker_is_an_error():
    assert "Unknown ticker" in market.search_filings("risk", ticker="ZZZZ")["error"]


def test_buy_then_sell_updates_cash_and_position():
    broker = PaperBroker()
    buy = broker.place("QNTA", "buy", 10)
    assert buy["status"] == "filled"
    assert buy["notional"] == 2649.00
    assert buy["cash_after"] == round(STARTING_CASH - 2649.00, 2)
    assert buy["position_after"] == 10

    sell = broker.place("qnta", "SELL", 4)
    assert sell["status"] == "filled"
    assert sell["position_after"] == 6
    assert sell["cash_after"] == round(STARTING_CASH - 2649.00 + 1059.60, 2)
    assert [f["fill_id"] for f in broker.account().fills] == ["paper-0001", "paper-0002"]


def test_selling_everything_removes_the_position():
    broker = PaperBroker()
    broker.place("HRBR", "buy", 5)
    broker.place("HRBR", "sell", 5)
    assert broker.account().positions == {}
    assert broker.account().cash == STARTING_CASH


def test_rejections_leave_the_account_untouched():
    broker = PaperBroker()
    cases = [
        ("QNTA", "buy", 1000, "Insufficient cash"),
        ("QNTA", "sell", 1, "only 0 held"),
        ("QNTA", "short", 1, "Side must be"),
        ("QNTA", "buy", 0, "positive whole number"),
        ("QNTA", "buy", -3, "positive whole number"),
        ("ZZZZ", "buy", 1, "Unknown ticker"),
    ]
    for ticker, side, quantity, reason in cases:
        out = broker.place(ticker, side, quantity)
        assert out["status"] == "rejected", (ticker, side, quantity)
        assert reason in out["reason"]
    account = broker.account()
    assert account.cash == STARTING_CASH
    assert account.positions == {}
    assert account.fills == []


def test_repeating_an_order_id_returns_the_first_fill_and_trades_nothing():
    broker = PaperBroker()
    first = broker.place("QNTA", "buy", 10, order_id="thread-1:call-1")
    again = broker.place("QNTA", "buy", 10, order_id="thread-1:call-1")
    other = broker.place("QNTA", "buy", 10, order_id="thread-1:call-2")

    assert again == first
    assert other["fill_id"] == "paper-0002"
    assert broker.account().positions == {"QNTA": 20}


def test_a_rejected_order_does_not_use_up_its_order_id():
    broker = PaperBroker()
    assert broker.place("QNTA", "sell", 1, order_id="o1")["status"] == "rejected"
    broker.place("QNTA", "buy", 1)
    assert broker.place("QNTA", "sell", 1, order_id="o1")["status"] == "filled"

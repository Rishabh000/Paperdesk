import React, { useEffect, useRef, useState } from "react";
import { ChartLine, FileText, X } from "lucide-react";

// Only static symbols and display settings go into the isolated widget document.
// No account information, chat content or callbacks for reading prices.
const companies = {
  AAPL: "Apple", MSFT: "Microsoft", NVDA: "NVIDIA", AMZN: "Amazon", GOOGL: "Alphabet",
};
const symbols = Object.keys(companies);
function widgetUrl(ticker) {
  const widget = ticker ? "advanced-chart" : "ticker-tape";
  const settings = ticker ? {
    autosize: true, symbol: "NASDAQ:" + ticker, interval: "D", timezone: "America/New_York",
    theme: "dark", style: "1", locale: "en", allow_symbol_change: false,
    hide_side_toolbar: false, withdateranges: true, save_image: false,
  } : {
    symbols: symbols.map(s => ({ proName: "NASDAQ:" + s, title: s })),
    showSymbolLogo: true, colorTheme: "dark", isTransparent: false,
    displayMode: "regular", locale: "en",
  };
  return `https://www.tradingview-widget.com/embed-widget/${widget}/?locale=en#${encodeURIComponent(JSON.stringify(settings))}`;
}

function Widget({ ticker }) {
  const [slow, setSlow] = useState(false);
  const loaded = useRef(false);
  useEffect(() => {
    const timer = setTimeout(() => { if (!loaded.current) setSlow(true); }, 15000);
    return () => clearTimeout(timer);
  }, []);
  return <>
    <iframe className="market-widget" title={ticker ? ticker + " interactive chart" : "Market ticker tape"}
      referrerPolicy="strict-origin" allowFullScreen src={widgetUrl(ticker)}
      onLoad={() => { loaded.current = true; setSlow(false); }} />
    {slow && <span className="market-delay">TradingView is slow to load</span>}
  </>;
}

export function Markets({ edgar, ask, locked }) {
  const dialog = useRef(null);
  const [open, setOpen] = useState(false);
  const [ticker, select] = useState("AAPL");
  useEffect(() => {
    if (open) dialog.current.showModal();
  }, [open]);
  function research(topic) {
    dialog.current.close();
    ask(ticker + " " + topic);
  }
  return (
    <>
      <div className="market-strip">
        <Widget />
        <button aria-haspopup="dialog" onClick={() => setOpen(true)}><ChartLine />Charts</button>
      </div>
      {open && <dialog ref={dialog} className="market-dialog" aria-labelledby="chart-title"
        onClose={() => setOpen(false)}
        onClick={event => { if (event.target === dialog.current) dialog.current.close(); }}>
        <div className="market-body">
          <div className="panel-title">
            <ChartLine /><span id="chart-title">{companies[ticker]} · {ticker}</span>
            <button aria-label="Close chart" onClick={() => dialog.current.close()}><X /></button>
          </div>
          <div className="market-symbols" role="group" aria-label="Chart symbol">
            {symbols.map(s => <button key={s} aria-pressed={s === ticker} onClick={() => select(s)}>{s}</button>)}
          </div>
          <Widget key={ticker} ticker={ticker} />
          <div className="market-credit">
            <a href={"https://www.tradingview.com/symbols/NASDAQ-" + ticker + "/"} target="_blank" rel="noopener noreferrer">
              {ticker} chart by TradingView ↗
            </a>
            <span>Prices may be delayed. Paper orders use separate prices.</span>
          </div>
          {edgar && <div className="market-sec">
            <span><FileText /> SEC EDGAR</span>
            <button disabled={locked} onClick={() => research("10-K risks")}>Ask about 10-K risks</button>
            <button disabled={locked} onClick={() => research("10-Q revenue")}>Ask about 10-Q revenue</button>
          </div>}
        </div>
      </dialog>}
    </>
  );
}

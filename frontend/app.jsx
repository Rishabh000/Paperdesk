import React, { useState, useRef, useEffect } from "react";
import { createRoot } from "react-dom/client";
import { Markets } from "./markets";
import { Reply } from "./reply.mjs";
import { Panel, request, apiFetch, setWorkspace } from "./memory";
import {
  Plus,
  History,
  NotebookPen,
  Brain,
  PlayCircle,
  PanelLeft,
  ArrowUp,
  ArrowUpRight,
  ChartNoAxesCombined,
  FileText,
  ArrowRightLeft,
  ChevronDown,
  Wallet,
  ShieldCheck,
  ChevronRight,
  ChartLine,
  Landmark,
  Cpu,
  Cloud,
  Leaf,
  Truck,
  Menu,
  X,
  BookmarkPlus,
  Check,
  Hash,
  TriangleAlert,
  LogOut,
  LogIn,
} from "lucide-react";
import "./app.css";

const money = (value) => value.toLocaleString("en-US", { style: "currency", currency: "USD" });
let threadKey, thread, path;
function openThread(id = crypto.randomUUID()) {
  localStorage.setItem(threadKey, id);
  location.reload();
}
const prompts = [
  [ChartLine, "Market quote", "What’s NVLX trading at?"],
  [FileText, "Filing analysis", "What are HRBR’s main risks?"],
  [ArrowRightLeft, "Paper trade", "Buy 10 shares of QNTA"],
];
const researchPrompts = (account) => [
  [ChartLine, account.public_quotes ? "Market quote" : "Simulated quote", "Quote AAPL"],
  account.edgar ? [FileText, "SEC filing", "MSFT 10-K risks"] : [ChartNoAxesCombined, "Daily change", "Quote NVDA"],
  [ArrowRightLeft, "Paper trade", "Buy 1 share of GOOGL"],
];
const sectors = { AAPL: ChartLine, MSFT: Cloud, NVDA: Cpu, AMZN: Truck, GOOGL: ChartLine, NVLX: Cpu, HRBR: Landmark, QNTA: Cloud, GRNF: Leaf, MDWY: Truck };
function Watchlist({ stocks, ask, busy, simulated }) {
  return (
    <div className="watch">
      <div className="label">Watchlist{simulated && " · Simulated"}</div>
      {stocks.map((q) => {
        const Icon = sectors[q.ticker] || ChartLine;
        return (
          <button
            key={q.ticker}
            disabled={busy}
            title={q.as_of ? q.name + " · " + q.as_of : "Request a quote for " + q.name}
            onClick={() => ask("Quote " + q.ticker)}
          >
            <i className={q.ticker}>
              <Icon />
            </i>
            <b>{q.ticker}</b>
            {q.price == null ? <span>Quote ↗</span> : <span>
              {money(q.price)}
              <small className={q.change >= 0 ? "gain" : "loss"}>
                {q.change >= 0 ? "+" : ""}
                {q.change_pct.toFixed(2)}%
              </small>
            </span>}
          </button>
        );
      })}
    </div>
  );
}
function Side({ account, ask, busy, panel, hide }) {
  return (
    <aside>
      <div className="brand">
        <img src="/assets/plane.svg" alt="" />
        Paperdesk
        <button className="mobile" aria-label="Close navigation" onClick={hide}>
          <X />
        </button>
      </div>
      <button className="primary" id="new-chat" onClick={() => openThread()}>
        <Plus />
        New chat
      </button>
      <nav>
        <button onClick={() => panel("history")}>
          <History />
          Chat history
        </button>
        {account.notes && (
          <button id="notes" onClick={() => panel("notes")}>
            <NotebookPen />
            Research notes
          </button>
        )}
        <button id="memory" onClick={() => panel("memory")}>
          <Brain />
          Memory
        </button>
      </nav>
      {account.watchlist?.length > 0 && <Watchlist simulated={account.research_mode && !account.public_quotes} stocks={account.watchlist} busy={busy} ask={ask} />}
      <nav className="bottom">
        <a href="/results">
          <ChartNoAxesCombined />
          Results
          <ArrowUpRight />
        </a>
        <a href="/results#demo">
          <PlayCircle />
          Watch demo
          <ArrowUpRight />
        </a>
      </nav>
      <div className="profile">
        <i>{account.email ? account.email[0].toUpperCase() : account.demo ? "DA" : "PD"}</i>
        <div>
          <span title={account.email}>{account.email || (account.google ? "Guest" : account.name || "Paperdesk")}</span>
          <small>{account.gemini || (account.demo ? "Rules-based demo" : "Research workspace")}</small>
        </div>
      </div>
    </aside>
  );
}

function ProfileMenu({ email }) {
  const [open, setOpen] = useState(false);
  const container = useRef(null);
  const trigger = useRef(null);

  useEffect(() => {
    if (!open) return;
    function dismiss(event) {
      if (!container.current?.contains(event.target)) setOpen(false);
    }
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("focusin", dismiss);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("focusin", dismiss);
    };
  }, [open]);

  return (
    <div className="profile-menu" ref={container} onKeyDown={(event) => {
      if (open && event.key === "Escape") {
        setOpen(false);
        trigger.current.focus();
      }
    }}>
      <button ref={trigger} aria-expanded={open} aria-controls="profile-actions"
              aria-label="Profile" onClick={() => setOpen(!open)}>
        <i aria-hidden="true">{email[0].toUpperCase()}</i>
        <span>Profile</span>
        <ChevronDown aria-hidden="true" />
      </button>
      <div id="profile-actions" hidden={!open}>
        <small>Google account</small>
        <div title={email}>{email}</div>
        <form action="/api/auth/logout" method="post">
          <button type="submit"><LogOut aria-hidden="true" />Sign out</button>
        </form>
      </div>
    </div>
  );
}

function Artwork() {
  return (
    <div className="art" aria-hidden="true">
      <svg className="waves" viewBox="0 0 1200 300" preserveAspectRatio="none" fill="none">
        <defs>
          <linearGradient id="wave">
            <stop stopColor="#366eff" />
            <stop offset=".32" stopColor="#6187ff" />
            <stop offset=".5" stopColor="#797bfc" stopOpacity=".2" />
            <stop offset=".7" stopColor="#906bff" />
            <stop offset="1" stopColor="#693aff" />
          </linearGradient>
        </defs>
        {Array.from({ length: 36 }, (_, i) => (
          <path
            key={i}
            stroke="url(#wave)"
            strokeOpacity={0.36 - i * 0.007}
            strokeWidth=".9"
            d={`M -20 ${112 + i * 4} C 140 ${-35 + i * 8}, 230 ${250 - i * 3}, 405 ${156 + i * 1.6} S 660 ${200 + i * 1.5}, 825 ${156 - i * 1.4} S 1050 ${12 + i * 8}, 1220 ${130 + i * 2}`}
          />
        ))}
      </svg>
      <svg viewBox="0 0 440 160" className="trail" fill="none">
        <path
          d="M7 80 Q54 127 105 105 C166 81 128 44 112 76 C95 108 160 151 209 105"
          stroke="#9cadff"
          opacity=".72"
          strokeWidth="1.5"
          strokeDasharray="4 6"
        />
        {[
          [48, 53, 3],
          [161, 36, 5],
          [291, 104, 5],
          [334, 58, 3],
          [378, 94, 2],
        ].map(([x, y, r]) => (
          <path
            key={x}
            transform={`translate(${x},${y}) scale(${r / 5})`}
            fill="#b5bcff"
            d="M0 -7 Q1 -1 6 0 Q1 1 0 7 Q-1 1 -6 0 Q-1 -1 0 -7"
          />
        ))}
      </svg>
      <img alt="" src="/assets/plane.svg" />
    </div>
  );
}

function Composer({ busy, ask, stocks }) {
  const [draft, setDraft] = useState("");
  const [menu, setMenu] = useState(false);
  const input = useRef();
  const box = useRef();
  useEffect(() => {
    const dismiss = (e) => {
      if (!box.current?.contains(e.target) || e.key === "Escape") setMenu(false);
    };
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", dismiss);
    return () => {
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("keydown", dismiss);
    };
  }, []);
  useEffect(() => {
    input.current.style.height = "auto";
    input.current.style.height = input.current.scrollHeight + "px";
  }, [draft]);
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        if (!draft.trim() || busy) return;
        ask(draft.trim());
        setDraft("");
        setMenu(false);
      }}
    >
      <textarea
        id="input"
        ref={input}
        rows={1}
        placeholder="Ask about a company or ticker…"
        aria-label="Message"
        value={draft}
        maxLength={4000}
        onChange={(e) => setDraft(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            e.target.form.requestSubmit();
          }
        }}
      />
      <div className="controls">
        {stocks?.length > 0 && (
          <div ref={box}>
            <button
              type="button"
              className="tickers"
              aria-expanded={menu}
              onClick={() => setMenu(!menu)}
            >
              <Hash />
              Tickers
              <ChevronDown />
            </button>
            {menu && (
              <div className="picker">
                {stocks.map((q) => (
                  <button
                    key={q.ticker}
                    type="button"
                    onClick={() => {
                      setDraft((d) => (d.trimEnd() + " " + q.ticker + " ").trimStart().slice(0, 4000));
                      setMenu(false);
                      input.current.focus();
                    }}
                  >
                    <b>{q.ticker}</b>
                    <span>{q.name}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
        <button type="submit" id="send" aria-label="Send" disabled={busy || !draft.trim()}>
          <ArrowUp />
        </button>
      </div>
    </form>
  );
}

const toolNames = {
  get_quote: "Market quote",
  search_filings: "Filing search",
  place_paper_trade: "Paper order",
};
function Message({ item }) {
  if (item.type === "tool") {
    let content = item.content;
    let failed = item.is_error;
    let filing;
    try {
      if (content) {
        const result = JSON.parse(content);
        if (item.name === "search_filings" && result.data_source === "SEC EDGAR" &&
            /^https:\/\/www\.sec\.gov\/Archives\/edgar\/data\/\d+\/\d+\/[\w.-]+\.html?$/i.test(result.filing?.url))
          filing = result.filing;
        failed ||= result.error || result.status === "rejected";
        content = JSON.stringify(result, null, 2);
      }
    } catch {}
    const status = item.declined
      ? "Declined"
      : failed
        ? "Not completed"
        : content
          ? "Completed"
          : "Pending";
    return (
      <>
        <details className="tool">
          <summary>
            <ChevronRight />
            {toolNames[item.name] || item.name}
            <small>{item.args.ticker}</small> · {status}
          </summary>
          <pre>
            {JSON.stringify(item.args, null, 2)}
            {"\n"}
            {content}
          </pre>
        </details>
        {filing && (
          <a className="sec-source" href={filing.url} target="_blank" rel="noopener noreferrer">
            <FileText />{filing.ticker} · SEC {filing.form} · Filed {filing.filed} ↗
          </a>
        )}
      </>
    );
  }
  return (
    <div className={"msg " + item.type}>
      {item.type === "assistant" && <img src="/assets/plane.svg" alt="Paperdesk" />}
      {item.type === "error" && <TriangleAlert />}
      <div>{item.type === "assistant" ? <Reply text={item.text} /> : item.text}</div>
    </div>
  );
}

function Approval({ trades, submit, busy }) {
  const [choices, setChoices] = useState({});
  return (
    <div className="approval">
      <h2>
        <ShieldCheck />
        Review {trades.length > 1 ? "orders" : "order"}
      </h2>
      <p>Simulated market order. Nothing is placed until you approve.</p>
      {trades.map(({ id, args }) => (
        <div className="trade" key={id}>
          <strong>
            {String(args.side).toUpperCase()} {args.quantity} {String(args.ticker).toUpperCase()}
          </strong>
          {["reject", "approve"].map((choice) => (
            <button
              key={choice}
              disabled={busy}
              aria-pressed={choices[id] === choice}
              className={choice}
              onClick={() => {
                const decisions = { ...choices, [id]: choice };
                setChoices(decisions);
                if (Object.keys(decisions).length === trades.length) submit(decisions);
              }}
            >
              {choice === "approve" ? (
                <>
                  <Check />
                  Approve
                </>
              ) : (
                <>
                  <X />
                  Reject
                </>
              )}
            </button>
          ))}
        </div>
      ))}
    </div>
  );
}

async function stream(url, body, receive) {
  const res = await apiFetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const data = await res.json();
    throw Error(typeof data.detail === "string" ? data.detail : "Request failed. Try again.");
  }
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) throw Error("Connection closed before the turn finished.");
    buffer += value;
    const blocks = buffer.split("\n\n");
    buffer = blocks.pop();
    for (const block of blocks) {
      if (!block.startsWith("data: ")) continue;
      const event = JSON.parse(block.slice(6));
      if (event.type === "done") return;
      if (event.type === "error") throw Error(event.message);
      receive(event);
    }
  }
}

function App({ initial, authFailed }) {
  const [account, setAccount] = useState(initial);
  const [items, setItems] = useState([]);
  const [panel, setPanel] = useState(null);
  const [collapsed, setCollapsed] = useState(false);
  const [mobile, setMobile] = useState(false);
  const [busy, setBusy] = useState(true);
  const [approval, setApproval] = useState(null);
  const [resume, setResume] = useState(false);
  const [error, setError] = useState(authFailed ? "Google sign-in failed. Your current workspace is unchanged." : "");
  const end = useRef();
  const locked = busy || !!approval || resume;
  const empty = !items.length && !error;
  function show(name) {
    setMobile(false);
    setPanel(name);
  }
  async function refresh() {
    try {
      setAccount(await request("/api/demo"));
    } catch {
      setError("Account information unavailable. Reload to retry.");
    }
  }
  async function restore() {
    const state = await request(path);
    setItems(state.items);
    setApproval(state.pending_approval?.trades);
    setResume(state.unfinished && !state.running);
    if (state.running) throw Error("This chat is running in another tab. Reload when it finishes.");
  }
  useEffect(() => {
    restore()
      .catch((e) => setError(e.message))
      .finally(() => setBusy(false));
    const close = (e) => {
      if (e.key === "Escape") setMobile(false);
    };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, []);
  useEffect(() => {
    end.current?.scrollIntoView({ block: "end" });
  }, [items, approval, resume, error]);
  async function run(url, body) {
    setBusy(true);
    setApproval(null);
    setResume(false);
    setError("");
    let writing = false;
    try {
      await stream(url, body, (e) => {
        if (e.type === "token") {
          if (!writing) setItems((list) => [...list, { type: "assistant", text: e.text }]);
          else
            setItems((list) => [
              ...list.slice(0, -1),
              { type: "assistant", text: list.at(-1).text + e.text },
            ]);
          writing = true;
        } else if (e.type === "reset" && writing) {
          setItems((list) => list.slice(0, -1));
          writing = false;
        } else if (e.type === "tool_start") {
          writing = false;
          setItems((list) => [...list, { ...e, type: "tool", content: null }]);
        } else if (e.type === "tool_end") {
          setItems((list) =>
            list.map((m) =>
              m.type === "tool" && m.id === e.id && m.content === null
                ? { ...m, ...e, type: "tool" }
                : m,
            ),
          );
        } else if (e.type === "approval_required") setApproval(e.trades);
      });
    } catch (e) {
      setError(e.message);
      try {
        await restore();
      } catch {
        /* Preserve the original request error. */
      }
    } finally {
      setBusy(false);
      refresh();
    }
  }
  function ask(message) {
    if (locked) return;
    setMobile(false);
    setItems((list) => [...list, { type: "user", text: message }]);
    run("/api/chat", { message, thread_id: thread });
  }
  const lastTurn = items.slice(items.findLastIndex((m) => m.type === "user"));
  const canSave =
    account.notes &&
    !locked &&
    items.at(-1)?.type === "assistant" &&
    lastTurn.some((m) => m.type === "tool" && !m.is_error && m.name !== "place_paper_trade");
  const displayAccount = React.useMemo(() => {
    if (!account.research_mode) return account;
    const latest = new Map();
    for (const item of items) {
      if (item.name !== "get_quote" || !item.content) continue;
      try {
        const quote = JSON.parse(item.content);
        if ((account.public_quotes ? quote.data_source === "Twelve Data" : quote.as_of === "undated simulation") && Number.isFinite(quote.change_pct))
          latest.set(quote.ticker, quote);
      } catch {}
    }
    return { ...account, watchlist: account.watchlist.map((q) => latest.get(q.ticker) || q) };
  }, [account, items]);
  const composer = <Composer busy={locked} ask={ask} stocks={account.watchlist} />;
  return (
    <div className={"layout" + (collapsed ? " collapsed" : "") + (mobile ? " expanded" : "")}>
      {mobile && (
        <button className="scrim" aria-label="Dismiss navigation" onClick={() => setMobile(false)} />
      )}
      <Side account={displayAccount} ask={ask} busy={locked} panel={show} hide={() => setMobile(false)} />
      <main>
        <header className={account.google ? "account-header" : ""}>
          <button
            className="desktop"
            aria-label="Toggle sidebar"
            onClick={() => setCollapsed(!collapsed)}
          >
            <PanelLeft />
          </button>
          <button className="mobile" aria-label="Open navigation" onClick={() => setMobile(true)}>
            <Menu />
          </button>
          <strong>Research desk</strong>
          <div id="account" className="balance">
            {account.demo && (
              <>
                <Wallet />
                <span>Cash</span>
                <b>{money(account.cash)}</b>
              </>
            )}
          </div>
          <div className="mode">
            <i />
            Paper trading
          </div>
          {account.google && account.email && <ProfileMenu email={account.email} />}
          {account.google && !account.email && (
            <a className="google-login" href="/api/auth/google" aria-label="Sign in with Google"
               title="Sign in with Google. Guest chats and balances stay separate.">
              <LogIn aria-hidden="true" />
              <span>Sign in<span className="provider"> with Google</span></span>
            </a>
          )}
        </header>
        {account.research_mode && <Markets edgar={account.edgar} ask={ask} locked={locked} />}
        {empty ? (
          <div className="start">
            <div className="home">
              <Artwork />
              <h1>
                What should we <em>research?</em>
              </h1>
              <p>{account.public_quotes ? "Check US stock quotes, compare prices, and practice trading." : account.research_mode ? (account.edgar ? "Explore SEC filings and practice trading with simulated prices." : "Practice trading real companies with simulated prices.") : "Explore companies, read filings, and practice trading."}</p>
              {composer}
              <div id="empty">
                {(account.research_mode ? researchPrompts(account) : prompts).map(([Icon, title, text]) => (
                  <button key={title} disabled={locked} onClick={() => ask(text)}>
                    <i>
                      <Icon />
                    </i>
                    <ArrowUpRight />
                    <b>{title}</b>
                    <span>{text}</span>
                  </button>
                ))}
              </div>
            </div>
          </div>
        ) : (
          <>
            <div className="conversation">
              <div id="log" role="log">
                {items.map((m, i) => (
                  <Message key={i} item={m} />
                ))}
                {busy && (
                  <div className="working" role="status">
                    Working…
                  </div>
                )}
                {error && <Message item={{ type: "error", text: error }} />}
                {canSave && (
                  <button className="save" onClick={() => show("notes")}>
                    <BookmarkPlus />
                    Save research
                  </button>
                )}
                {approval && (
                  <Approval
                    trades={approval}
                    busy={busy}
                    submit={(decisions) => run(path + "/approval", { decisions })}
                  />
                )}
                {resume && (
                  <button className="primary" onClick={() => run(path + "/resume", {})}>
                    Resume interrupted turn
                  </button>
                )}
                <div ref={end} />
              </div>
            </div>
            <div className="dock">{composer}</div>
          </>
        )}
        <footer className={account.gemini ? "gemini" : ""}>
          {account.gemini && <div>Gemini · Chat and relevant memory are sent to Google. Avoid private information.</div>}
          <ShieldCheck />
          {account.public_quotes ? "Data provided by Twelve Data" : account.research_mode ? "Simulated prices" : "Synthetic data"} · Simulated trades · Not investment advice
        </footer>
      </main>
      {panel && (
        <Panel name={panel} close={() => setPanel(null)} thread={thread} onThread={openThread} />
      )}
    </div>
  );
}
const root = createRoot(document.getElementById("root"));
async function start() {
  root.render(<p className="loading" role="status">Opening Paperdesk…</p>);
  const account = await request("/api/demo");
  setWorkspace(account.workspace);
  const legacy = "paperdesk.thread";
  threadKey = account.workspace ? legacy + "." + account.workspace : legacy;
  if (account.workspace && !account.email && localStorage.getItem(legacy)) {
    if (!localStorage.getItem(threadKey)) localStorage.setItem(threadKey, localStorage.getItem(legacy));
    localStorage.removeItem(legacy);
  }
  thread = localStorage.getItem(threadKey) || crypto.randomUUID();
  localStorage.setItem(threadKey, thread);
  path = "/api/threads/" + thread;
  const result = new URLSearchParams(location.search).get("auth");
  if (result) history.replaceState(null, "", "/");
  if (result === "signed-in" || result === "signed-out")
    localStorage.setItem("paperdesk.identity", crypto.randomUUID());
  window.addEventListener("storage", (e) => {
    if (e.key === "paperdesk.identity") location.reload();
  });
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) location.reload();
  });
  root.render(<App initial={account} authFailed={result === "failed"} />);
}
start().catch(() => root.render(<div className="loading">Couldn’t open Paperdesk. <a href="/">Retry</a></div>));

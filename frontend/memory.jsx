import React, { useEffect, useState } from "react";
import {
  X,
  MessageSquareText,
  ChevronRight,
  ShieldCheck,
  NotebookPen,
  BookmarkPlus,
  History,
  Pencil,
  Trash2,
  Plus,
} from "lucide-react";

let workspace;
export function setWorkspace(value) {
  workspace = value;
}

export async function apiFetch(path, options = {}) {
  const headers = new Headers(options.headers);
  if (workspace) headers.set("X-Paperdesk-Workspace", workspace);
  const res = await fetch(path, { ...options, headers });
  if (res.status === 409 && workspace && (await res.clone().json()).detail === "Workspace changed. Reload to continue.")
    location.reload();
  return res;
}

export async function request(path, options) {
  const res = await apiFetch(path, options);
  const data = await res.json();
  if (!res.ok)
    throw Error(typeof data.detail === "string" ? data.detail : "Request failed. Please try again.");
  return data;
}

const categories = {
  preference: "Preference",
  risk: "Risk preference",
  research: "Research history",
  summary: "Conversation summary",
};

function SavedMemories({ items, pending, perform, refresh }) {
  const [draft, setDraft] = useState(null);
  const [deleting, setDeleting] = useState(null);
  const save = () => perform(async () => {
    await request("/api/memory/items" + (draft.id ? "/" + draft.id : ""), {
      method: draft.id ? "PUT" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ category: draft.category, text: draft.text.trim() }),
    });
    setDraft(null);
    await refresh();
  });
  return (
    <section className="saved-memories">
      <h3>Saved memories
        <button disabled={pending || !!draft} onClick={() => {
          setDeleting(null);
          setDraft({ category: "preference", text: "" });
        }}><Plus size={15} /> Add</button>
      </h3>
      <p>Related memories can inform new chats. Trading rules are enforced separately.
        Editing or deleting a memory leaves the original chat in History.</p>
      {draft && (
        <article className="memory-editor">
          <select aria-label="Memory type" disabled={pending || draft.category === "summary"}
            value={draft.category} onChange={e => setDraft({ ...draft, category: e.target.value })}>
            {Object.entries(categories).map(([key, label]) =>
              <option key={key} value={key} disabled={key === "summary"}>{label}</option>)}
          </select>
          <textarea aria-label="Memory text" autoFocus disabled={pending} maxLength={1000}
            placeholder="I prefer renewable energy companies."
            value={draft.text} onChange={e => setDraft({ ...draft, text: e.target.value })} />
          <div>
            <button disabled={pending} onClick={() => setDraft(null)}>Cancel</button>
            <button className="primary" disabled={pending || !draft.text.trim()} onClick={save}>Save</button>
          </div>
        </article>
      )}
      {!items.length && !draft && <article>No saved memories yet.</article>}
      {items.map(item => (
        <article key={item.id}>
          <small>{categories[item.category]}</small>
          <div className="memory-body">{item.text}</div>
          {deleting === item.id ? (
            <div>
              <button disabled={pending} onClick={() => setDeleting(null)}>Keep</button>
              <button className="forget" disabled={pending} onClick={() => perform(async () => {
                await request("/api/memory/items/" + item.id, { method: "DELETE" });
                setDeleting(null);
                await refresh();
              })}>Confirm deletion</button>
            </div>
          ) : (
            <div>
              <button disabled={pending || !!draft} onClick={() => {
                setDeleting(null);
                setDraft(item);
              }}><Pencil size={14} /> Edit</button>
              <button disabled={pending || !!draft} onClick={() => setDeleting(item.id)}>
                <Trash2 size={14} /> Delete
              </button>
            </div>
          )}
        </article>
      ))}
    </section>
  );
}

export function Panel({ name, close, thread, onThread }) {
  const [data, setData] = useState(null);
  const [status, setStatus] = useState("");
  const [pending, setPending] = useState(false);
  const [title, Icon] = {
    notes: ["Research notes", NotebookPen],
    memory: ["Memory", ShieldCheck],
    history: ["Chat history", History],
  }[name];
  async function refresh() {
    setData(await request(name === "notes" ? "/api/notes" : "/api/memory"));
  }
  async function perform(task) {
    setStatus("");
    setPending(true);
    try {
      await task();
    } catch (e) {
      setStatus(e.message);
    } finally {
      setPending(false);
    }
  }
  useEffect(() => {
    perform(refresh);
  }, []);
  const dialog = React.useRef();
  useEffect(() => {
    dialog.current.showModal();
  }, []);
  return (
    <dialog
      ref={dialog}
      onCancel={close}
      aria-label={title}
      onClick={(e) => {
        if (e.target === dialog.current) close();
      }}
    >
      <div className="drawer">
        <div className="panel-title">
          <Icon />
          {title}
          <button aria-label="Close" onClick={close}>
            <X />
          </button>
        </div>
        {name === "notes" && (
          <>
            <p>
              Save the latest quote or filing answer from this chat. Your notes follow you across chats
              in this browser.
            </p>
            <button
              id="file"
              className="primary"
              disabled={pending}
              onClick={() =>
                perform(async () => {
                  await request("/api/threads/" + thread + "/notes", { method: "POST" });
                  await refresh();
                  setStatus("Saved.");
                })
              }
            >
              <BookmarkPlus />
              File latest research with ADK
            </button>
            <div id="entries">
              {data?.notes.map((note) => (
                <article key={note.filed}>
                  <time>{new Date(note.filed).toLocaleString()}</time>
                  {note.body}
                </article>
              ))}
              {data?.notes.length === 0 && <p>No research saved yet.</p>}
            </div>
          </>
        )}
        {name === "memory" && (
          <>
            <h3>Blocked tickers</h3>
            <p>
              Send “Never trade QNTA” to block buys and sells across chats, including pending trades.
            </p>
            {data?.blocked.length === 0 && <article>No tickers blocked</article>}
            {data?.blocked.map((t) => (
              <div className="restriction" key={t}>
                {t}
                <button
                  disabled={pending}
                  onClick={() =>
                    perform(async () => {
                      await request("/api/memory/blocked/" + t, { method: "DELETE" });
                      await refresh();
                    })
                  }
                >
                  Unblock {t}
                </button>
              </div>
            ))}
            <h3>Trading rules</h3>
            <p>Send a rule in chat to set or replace it. Try “Never spend more than $500 per trade”
              or “Limit me to five trades per day”.</p>
            {data && !data.constraints && <article>No additional limits</article>}
            {Object.entries(data?.constraints || {}).filter(([key]) => key !== "blocked_tickers").map(([key, value]) => (
              <div className="restriction" key={key}>
                {{
                  max_order_value: `Maximum per buy · $${value}`,
                  minimum_cash_reserve: `Cash reserve · $${value}`,
                  max_order_quantity: `Shares per buy · ${value}`,
                  daily_trade_limit: `Trades per UTC day · ${value}`,
                  blocked_sector: `Blocked sector · ${value}`,
                }[key]}
                <button disabled={pending} aria-label={`Remove ${key.replaceAll("_", " ")}`}
                  onClick={() => perform(async () => {
                    await request("/api/memory/constraints/" + key, { method: "DELETE" });
                    await refresh();
                  })}>Remove</button>
              </div>
            ))}
            {data?.memories ? (
              <SavedMemories items={data.memories} pending={pending} perform={perform} refresh={refresh} />
            ) : data && <>
            <h3>Recent context</h3>
            <p>Up to three recent chat summaries are included in your assistant’s context.</p>
            {data?.sessions
              .filter((s) => s.thread_id !== thread)
              .slice(0, 3)
              .map((s) => (
                <article key={s.thread_id}>{s.summary}</article>
              ))}
            </>}
          </>
        )}
        {name === "history" && (
          <>
            <p>Reopen one of your ten most recent completed chats.</p>
            {data?.sessions.length === 0 && <p>No completed chats yet.</p>}
            {data?.sessions.map((s) => (
              <button
                className="session"
                key={s.thread_id}
                disabled={thread === s.thread_id}
                onClick={() => onThread(s.thread_id)}
              >
                <MessageSquareText />
                <span>
                  {thread === s.thread_id && <b>Current chat · </b>}
                  {s.summary.split("\n")[0].replace(/^human: /, "")}
                </span>
                <ChevronRight />
              </button>
            ))}
          </>
        )}
        <div role="status">{status || (pending ? "Working…" : "")}</div>
        {!data && !pending && (
          <button className="primary" onClick={() => perform(refresh)}>
            Retry
          </button>
        )}
      </div>
    </dialog>
  );
}

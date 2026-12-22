import React, { useEffect, useState } from "react";
import {
  X,
  MessageSquareText,
  ChevronRight,
  ShieldCheck,
  NotebookPen,
  BookmarkPlus,
  History,
} from "lucide-react";

export async function request(path, options) {
  const res = await fetch(path, options);
  const data = await res.json();
  if (!res.ok)
    throw Error(typeof data.detail === "string" ? data.detail : "Request failed. Please try again.");
  return data;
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
            <h3>Recent context</h3>
            <p>Up to three recent chat summaries are included in your assistant’s context.</p>
            {data?.sessions
              .filter((s) => s.thread_id !== thread)
              .slice(0, 3)
              .map((s) => (
                <article key={s.thread_id}>{s.summary}</article>
              ))}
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

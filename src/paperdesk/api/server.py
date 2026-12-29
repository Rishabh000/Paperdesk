"""The web server: streaming endpoints for a conversation, and one static page.

Run it with:  uvicorn paperdesk.api.server:app --reload

The server keeps no conversation in memory. Every conversation is a thread,
named by an id the browser makes up, and its state lives in the checkpointer.
The browser sends the thread id and whatever is new:

  POST /api/chat                          a new user message
  POST /api/threads/{thread_id}/approval  the user's decision on pending trades
  POST /api/threads/{thread_id}/resume    carry on a run that stopped part-way
  GET  /api/threads/{thread_id}           the saved conversation, to redraw the page

The three POSTs answer with the same stream of server-sent events.

Guest cookies and optional Google sessions select separate workspaces.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import os
import time
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request
from fastapi import Path as PathParam
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse, JSONResponse
from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel, Field

from paperdesk import config
from paperdesk.tools import market
from paperdesk.tools import constraints
from paperdesk.agent import memory, stream, notes, monitor, semantic
from paperdesk.agent.runtime import open_agent
from paperdesk.api import auth

STATIC_DIR = Path(__file__).parent / "static"

MAX_MESSAGE_CHARS = 4000
THREAD_ID_PATTERN = r"^[A-Za-z0-9_-]{16,64}$"

ThreadId = Annotated[str, Field(pattern=THREAD_ID_PATTERN)]


class ChatRequest(BaseModel):
    thread_id: ThreadId
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)


class MemoryRequest(BaseModel):
    category: Literal["preference", "research", "risk", "summary"]
    text: str = Field(min_length=1, max_length=1000)


MemoryKey = Annotated[str, PathParam(pattern=r"^[a-f0-9]{64}$")]


class ApprovalRequest(BaseModel):
    # Tool call id -> the user's decision on that trade.
    decisions: dict[str, Literal["approve", "reject"]] = Field(min_length=1)


def sse(event: dict) -> str:
    """Format one server-sent event: a 'data:' line followed by a blank line."""
    return f"data: {json.dumps(event)}\n\n"


def create_app(graph: CompiledStateGraph | None = None) -> FastAPI:
    """Build the app. Pass a graph to skip starting the tool server (tests do)."""

    login = auth.configured()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if login:
            await login.setup()
        if graph is not None:
            app.state.graph = graph
            yield
            return
        # Opened once at startup, so the tool-server process and the database
        # pool are shared by all requests and shut down cleanly with the server.
        async with open_agent() as live_graph:
            app.state.graph = live_graph
            yield

    app = FastAPI(title="Paperdesk", lifespan=lifespan)
    if login:
        app.add_api_route("/api/auth/google", login.start, methods=["GET"])
        app.add_api_route(auth.CALLBACK, login.callback, methods=["GET"])
        app.add_api_route("/api/auth/logout", login.logout, methods=["POST"])
    if graph is not None:
        app.state.graph = graph

    demo = os.getenv("PAPERDESK_DEMO") == "1"
    gemini = config.public_gemini()
    counts = Counter()
    minute = 0

    @app.middleware("http")
    async def browser_profile(request: Request, call_next):
        nonlocal minute
        if demo and request.url.path.startswith("/api/") and request.url.path != "/api/health":
            now = int(time.monotonic() // 60)
            if now != minute:
                counts.clear()
                minute = now
            host = request.client.host if request.client else "local"
            if counts[host] >= 60 or counts.total() >= 600:
                return JSONResponse({"detail": "Demo request limit reached. Retry in a minute."},
                                    status_code=429, headers={"Retry-After": "60"})
            counts[host] += 1
        cookie = request.cookies.get("paperdesk_profile")
        token = cookie or secrets.token_urlsafe(32)
        request.state.profile = hashlib.sha256(token.encode()).hexdigest()
        request.state.email = None
        if login and request.url.path.startswith("/api/") and not request.url.path.startswith(("/api/auth/", "/api/health")):
            session = await login.session(request.cookies.get(auth.SESSION))
            if session:
                request.state.profile, request.state.email = session
            expected = request.headers.get("X-Paperdesk-Workspace")
            if expected and expected != auth.digest(request.state.profile):
                return JSONResponse({"detail": "Workspace changed. Reload to continue."}, status_code=409)
        response = await call_next(request)
        # Upgrade an existing Strict guest cookie before the round trip to
        # Google. Never overwrite a missing guest cookie on the callback.
        if (not cookie and request.url.path != auth.CALLBACK) or (login and request.url.path == "/api/auth/google"):
            response.set_cookie("paperdesk_profile", token, httponly=True, samesite="lax" if login else "strict",
                                secure=request.url.scheme == "https" or os.getenv("PAPERDESK_HTTPS") == "1" or bool(login and login.secure),
                                max_age=31536000)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer" if request.url.path == auth.CALLBACK else "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.get("/api/demo")
    async def demo_info(request: Request):
        info = {"demo": demo, "notes": bool(os.getenv("PAPERDESK_NOTES_URL"))}
        if gemini:
            info["gemini"] = os.environ["PAPERDESK_MODEL"].split(":", 1)[-1]
        if login:
            info.update(google=True, email=request.state.email, workspace=auth.digest(request.state.profile))
        info["public_quotes"] = market.public_quotes()
        if info["public_quotes"]:
            # Sidebar rendering should never consume data credits.
            info["watchlist"] = [{"ticker": ticker, "name": name} for ticker, name in
                                 [("AAPL", "Apple"), ("MSFT", "Microsoft"), ("NVDA", "NVIDIA"),
                                  ("AMZN", "Amazon"), ("GOOGL", "Alphabet")]]
        else:
            info["watchlist"] = [market.quote(t) for t in market.load_fixtures()["companies"]]
        if demo:
            import psycopg
            from paperdesk.tools.ledger import STARTING_CASH
            owner = request.state.profile
            async with await psycopg.AsyncConnection.connect(os.environ["DATABASE_URL"]) as conn:
                await conn.execute(
                    "INSERT INTO paper_accounts(account_id,cash) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                    (owner, STARTING_CASH),
                )
                cursor = await conn.execute("SELECT cash FROM paper_accounts WHERE account_id=%s", (owner,))
                info.update(name="Demo analyst", cash=float((await cursor.fetchone())[0]))
        return info

    @app.get("/api/notes")
    async def list_notes(request: Request):
        return await notes.send(request.state.profile)

    @app.post("/api/threads/{thread_id}/notes")
    async def file_note(thread_id: Annotated[str, PathParam(pattern=THREAD_ID_PATTERN)], request: Request):
        snapshot = await snapshot_of_idle_thread(request, thread_id)
        return await notes.send(request.state.profile, notes.research(snapshot))

    @app.get("/api/memory")
    async def read_memory(request: Request):
        store, profile = request.app.state.graph.store, request.state.profile
        rules = await memory.policy(store, profile)
        result = {"blocked": rules["blocked_tickers"], "sessions": await memory.sessions(store, profile)}
        if len(rules) > 1:
            result["constraints"] = rules
        if semantic.enabled(store):
            await memory.backfill(store, profile)
            items = await store.asearch(("semantic", profile), limit=100)
            result["memories"] = [semantic.public(item) for item in items]
        return result

    def vector_store(request):
        store = request.app.state.graph.store
        if not semantic.enabled(store):
            raise HTTPException(409, "Semantic memory requires Postgres and MiniLM.")
        return store

    async def write_memory(request, body, key=None):
        if constraints.parse(body.text):
            raise HTTPException(422, "Send the restriction in chat to enforce it.")
        try:
            return await semantic.save(vector_store(request), request.state.profile, body.category, body.text, key)
        except LookupError as exc:
            raise HTTPException(404, "Memory not found.") from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/api/memory/items")
    async def create_item(request: Request, body: MemoryRequest):
        return await write_memory(request, body)

    @app.put("/api/memory/items/{key}")
    async def update_item(request: Request, key: MemoryKey, body: MemoryRequest):
        return await write_memory(request, body, key)

    @app.delete("/api/memory/items/{key}")
    async def delete_item(request: Request, key: MemoryKey):
        try:
            await semantic.remove(vector_store(request), request.state.profile, key)
        except LookupError as exc:
            raise HTTPException(404, "Memory not found.") from exc
        return {"removed": key}

    @app.delete("/api/memory/blocked/{ticker}")
    async def unblock(request: Request, ticker: Annotated[str, PathParam(pattern=r"^[A-Z]{1,5}$")]):
        await memory.change(request.app.state.graph.store, request.state.profile, "blocked_tickers", ticker, remove=True)
        return {"removed": ticker}

    @app.delete("/api/memory/constraints/{key}")
    async def clear_rule(request: Request, key: str):
        if key not in constraints.RULES:
            raise HTTPException(404, "Unknown trading rule.")
        await memory.change(request.app.state.graph.store, request.state.profile, key, remove=True)
        return {"removed": key}

    async def owned_snapshot(request: Request, thread_id: str):
        snapshot = await stream.thread_snapshot(request.app.state.graph, thread_id)
        owner = snapshot.pop("profile")
        if owner and owner != request.state.profile:
            raise HTTPException(404, "Conversation not found.")
        return snapshot

    # Threads with a run in progress in this process. Two runs on one thread
    # would write over each other's checkpoints.
    running: set[str] = set()

    async def snapshot_of_idle_thread(request: Request, thread_id: str) -> dict[str, Any]:
        if thread_id in running:
            raise HTTPException(409, "This conversation already has a run in progress.")
        trace = monitor.Trace(thread_id, request.state.profile, request.url.path.rsplit("/", 1)[-1])
        request.state.trace = trace
        token = monitor.CURRENT.set(trace)
        try:
            with monitor.step("Load conversation"):
                return await owned_snapshot(request, thread_id)
        finally:
            monitor.CURRENT.reset(token)

    def streaming_response(request: Request, thread_id: str, events: AsyncIterator[stream.Event]) -> StreamingResponse:
        async def event_stream() -> AsyncIterator[str]:
            if thread_id in running:
                yield sse({"type": "error", "message": "This conversation already has a run in progress."})
                yield sse({"type": "done"})
                return
            running.add(thread_id)
            try:
                async with monitor.persisted(
                    request.state.trace, request.app.state.graph.store, request.state.profile
                ) as trace:
                    if trace.action in {"approval", "resume"}:
                        with monitor.step("Resume execution"):
                            first = await anext(events)
                        yield sse(first)
                    async for event in events:
                        if event["type"] == "done":
                            continue
                        # The deterministic demo produces a whole reply at once.
                        # Stream it in small pieces without changing the saved turn.
                        if gemini and event["type"] == "error":
                            yield sse({"type": "error", "message": "The request failed. Check the saved chat before retrying."})
                        elif demo and not gemini and event["type"] == "token" and len(event["text"]) > 32:
                            text = event["text"]
                            for start in range(0, len(text), 32):
                                if start:
                                    await asyncio.sleep(0.025)
                                yield sse({**event, "text": text[start:start + 32]})
                        else:
                            yield sse(event)
                # Readers can fetch the final trace as soon as they see done.
                yield sse({"type": "done"})
            finally:
                # Also reached when the browser disconnects mid-stream. The run
                # is cancelled, and its last checkpoint can be resumed later.
                running.discard(thread_id)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            # Stop proxies from buffering the stream into one lump.
            headers={"X-Run-ID": str(request.state.trace.id), "Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/traces/{run_id}")
    async def get_trace(run_id: UUID, request: Request):
        item = await request.app.state.graph.store.aget(("run_traces", request.state.profile), str(run_id))
        if item is None:
            raise HTTPException(404, "Trace not found.")
        return item.value

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/threads/{thread_id}")
    async def get_thread(thread_id: Annotated[str, PathParam(pattern=THREAD_ID_PATTERN)], request: Request) -> dict:
        snapshot = await owned_snapshot(request, thread_id)
        return {**snapshot, "running": thread_id in running}

    @app.post("/api/chat")
    async def chat(body: ChatRequest, request: Request) -> StreamingResponse:
        snapshot = await snapshot_of_idle_thread(request, body.thread_id)
        # A new message cannot be added while the last turn is unfinished: the
        # model would see tool calls with no results.
        if snapshot["pending_approval"]:
            raise HTTPException(409, "A trade is waiting for approval. Approve or reject it first.")
        if snapshot["unfinished"]:
            raise HTTPException(409, "The last turn did not finish. Resume it first.")
        try:
            await memory.remember(request.app.state.graph.store, request.state.profile, body.message)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return streaming_response(
            request, body.thread_id, stream.send_message(request.app.state.graph, body.thread_id, body.message,
                                                profile=request.state.profile)
        )

    @app.post("/api/threads/{thread_id}/approval")
    async def approval(
        thread_id: Annotated[str, PathParam(pattern=THREAD_ID_PATTERN)], body: ApprovalRequest, request: Request
    ) -> StreamingResponse:
        snapshot = await snapshot_of_idle_thread(request, thread_id)
        if not snapshot["pending_approval"]:
            raise HTTPException(409, "No trade is waiting for approval on this conversation.")
        # The decisions must cover exactly the trades that were asked about, so
        # a stale or partial answer can never approve something by accident.
        asked = {trade["id"] for trade in snapshot["pending_approval"]["trades"]}
        if set(body.decisions) != asked:
            raise HTTPException(422, "Decisions must name exactly the trades that are waiting for approval.")
        return streaming_response(
            request, thread_id, stream.send_decisions(request.app.state.graph, thread_id, dict(body.decisions))
        )

    @app.post("/api/threads/{thread_id}/resume")
    async def resume(
        thread_id: Annotated[str, PathParam(pattern=THREAD_ID_PATTERN)], request: Request
    ) -> StreamingResponse:
        snapshot = await snapshot_of_idle_thread(request, thread_id)
        if not snapshot["unfinished"]:
            raise HTTPException(409, "This conversation has nothing to resume.")
        return streaming_response(request, thread_id, stream.resume(request.app.state.graph, thread_id))

    @app.get("/results")
    async def results() -> FileResponse:
        return FileResponse(STATIC_DIR / "results.html")

    @app.get("/demo.mp4")
    async def demo_video() -> FileResponse:
        return FileResponse(STATIC_DIR / "demo.mp4", media_type="video/mp4")

    @app.get("/demo.jpg")
    async def demo_poster() -> FileResponse:
        return FileResponse(STATIC_DIR / "demo.jpg")

    @app.get("/demo.vtt")
    async def demo_captions() -> FileResponse:
        return FileResponse(STATIC_DIR / "demo.vtt", media_type="text/vtt")

    app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app


app = create_app()

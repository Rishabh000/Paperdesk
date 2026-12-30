"""Start the tool server, load its tools over MCP, open the checkpointer, and build the graph."""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastmcp.client.transports import StdioTransport
from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore

from paperdesk import config
from paperdesk.agent.budget import Budget
from paperdesk.agent.graph import build_graph
from paperdesk.agent.rate import gemini_rpm
from paperdesk.tools import edgar, market

log = logging.getLogger(__name__)


def tool_server_transport(database_url: str | None) -> StdioTransport:
    """Launch the tool server as a child process and speak MCP over its stdio.

    sys.executable is used so the child runs in the same virtual environment
    as the agent. A stdio server does not inherit the parent's environment
    (only basics such as PATH). Forward only storage and market configuration.
    """
    env = {"DATABASE_URL": database_url or "", "PAPERDESK_MARKET_PROVIDER": market.provider()}
    if market.research_mode():
        env["SEC_USER_AGENT"] = edgar.contact()
    if market.public_quotes():
        env.update(PAPERDESK_TWELVE_RPM=os.getenv("PAPERDESK_TWELVE_RPM", "8"),
                   PAPERDESK_TWELVE_RPD=os.getenv("PAPERDESK_TWELVE_RPD", "800"),
                   TWELVE_DATA_API_KEY=os.getenv("TWELVE_DATA_API_KEY", ""),
                   PAPERDESK_QUOTE_CACHE_SECONDS=os.getenv("PAPERDESK_QUOTE_CACHE_SECONDS", "60"))
    return StdioTransport(
        command=sys.executable,
        args=["-m", "paperdesk.tools.server"],
        env=env,
    )


@asynccontextmanager
async def open_storage(database_url: str | None) -> AsyncIterator[tuple[BaseCheckpointSaver, BaseStore]]:
    """Yield the place graph state is saved: Postgres if a URL is given, else memory."""
    if not database_url:
        log.warning("DATABASE_URL is not set: conversations are kept in memory and lost on restart.")
        yield InMemorySaver(), InMemoryStore()
        return

    # Imported here so the in-memory path works without a Postgres driver.
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from langgraph.store.postgres import AsyncPostgresStore
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    # A pool lets several requests save checkpoints at the same time. The
    # three connection settings are the ones AsyncPostgresSaver requires.
    compact = os.getenv("PAPERDESK_COMPACT") == "1"
    async with AsyncConnectionPool(
        database_url,
        min_size=0 if compact else 4,
        max_size=4 if compact else 10,
        max_idle=60 if compact else 600,
        check=AsyncConnectionPool.check_connection if compact else None,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row,
                "options": "-c hnsw.iterative_scan=strict_order"},
    ) as pool:
        saver = AsyncPostgresSaver(pool)
        await saver.setup()  # creates the checkpoint tables on first use
        from paperdesk.agent.embeddings import index_config
        store = AsyncPostgresStore(pool, index=index_config())
        await store.setup()
        yield saver, store


@asynccontextmanager
async def open_agent(
    model: BaseChatModel | None = None,
    *,
    database_url: str | None = None,
    model_timeout: float = config.MODEL_TIMEOUT,
    tool_timeout: float = config.TOOL_TIMEOUT,
) -> AsyncIterator[CompiledStateGraph]:
    """Yield a ready-to-run graph. The tool server and the database pool live as long as the block.

    Pass a model to override the one named in the environment (the tests pass
    a scripted fake). database_url defaults to DATABASE_URL; the checkpoints
    and the paper account both go there.
    """
    from langchain.mcp import MCPAdapter

    database_url = database_url or config.database_url()
    budget = await Budget.configured(database_url) if model is None and config.budget_enabled() else None
    rpm = None
    if model is None and not budget and os.getenv("PAPERDESK_DEMO") != "1":
        rpm = gemini_rpm(os.getenv("PAPERDESK_MODEL", "").strip())
    async with (
        MCPAdapter(tool_server_transport(database_url)) as adapter,
        open_storage(database_url) as (checkpointer, store),
    ):
        # list_tools asks the server what it offers and converts each MCP tool
        # into a LangChain tool the model can call.
        tools = await adapter.list_tools()
        yield build_graph(
            model or config.load_model(output_limit=budget.output if budget else None),
            tools,
            checkpointer,
            store=store,
            budget=budget,
            unbudgeted_rate=(database_url, rpm) if rpm else None,
            model_timeout=model_timeout,
            tool_timeout=tool_timeout,
        )


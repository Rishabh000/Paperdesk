"""Start the tool server, load its tools over MCP, open the checkpointer, and build the graph."""

from __future__ import annotations

import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastmcp.client.transports import StdioTransport
from langchain.mcp import MCPAdapter
from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore

from paperdesk import config
from paperdesk.agent.graph import build_graph

log = logging.getLogger(__name__)


def tool_server_transport(database_url: str | None) -> StdioTransport:
    """Launch the tool server as a child process and speak MCP over its stdio.

    sys.executable is used so the child runs in the same virtual environment
    as the agent. A stdio server does not inherit the parent's environment
    (only basics such as PATH), so the database URL is passed explicitly and
    the API keys never reach the tool process.
    """
    return StdioTransport(
        command=sys.executable,
        args=["-m", "paperdesk.tools.server"],
        env={"DATABASE_URL": database_url or ""},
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
    async with AsyncConnectionPool(
        database_url,
        max_size=10,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    ) as pool:
        saver = AsyncPostgresSaver(pool)
        await saver.setup()  # creates the checkpoint tables on first use
        store = AsyncPostgresStore(pool)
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
    database_url = database_url or config.database_url()
    async with (
        MCPAdapter(tool_server_transport(database_url)) as adapter,
        open_storage(database_url) as (checkpointer, store),
    ):
        # list_tools asks the server what it offers and converts each MCP tool
        # into a LangChain tool the model can call.
        tools = await adapter.list_tools()
        yield build_graph(
            model or config.load_model(),
            tools,
            checkpointer,
            store=store,
            model_timeout=model_timeout,
            tool_timeout=tool_timeout,
        )


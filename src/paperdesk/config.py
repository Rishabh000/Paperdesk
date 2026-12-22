"""Settings read from the environment (and from a local .env file, if present)."""

from __future__ import annotations

import os

from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from langchain_core.language_models.chat_models import BaseChatModel

load_dotenv()

# Upper bound on graph steps per request. One model call or one round of tool
# calls is one step, so 12 allows about five tool rounds before the run stops.
RECURSION_LIMIT = int(os.getenv("PAPERDESK_RECURSION_LIMIT", "12"))

# Seconds one attempt at a node may take. When a node runs over, LangGraph
# cancels it and the node's retry policy decides whether to try again.
MODEL_TIMEOUT = float(os.getenv("PAPERDESK_MODEL_TIMEOUT", "60"))
TOOL_TIMEOUT = float(os.getenv("PAPERDESK_TOOL_TIMEOUT", "20"))


def database_url() -> str | None:
    """The Postgres connection string, or None to keep everything in memory."""
    return os.getenv("DATABASE_URL", "").strip() or None


def load_model() -> BaseChatModel:
    """Build the chat model named by PAPERDESK_MODEL.

    The value is a "provider:model" string understood by LangChain's
    init_chat_model, so switching providers is a one-line change in .env and
    needs no code change. The matching provider package must be installed
    (see the optional dependencies in pyproject.toml).
    """
    if os.getenv("PAPERDESK_DEMO") == "1":
        from paperdesk.agent.demo import DemoModel
        return DemoModel()
    name = os.getenv("PAPERDESK_MODEL", "").strip()
    if not name:
        raise RuntimeError(
            "PAPERDESK_MODEL is not set. Copy .env.example to .env and set it to a "
            "'provider:model' string, for example 'anthropic:claude-haiku-5-5'."
        )
    return init_chat_model(name)

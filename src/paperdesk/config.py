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


def public_gemini() -> bool:
    return os.getenv("PAPERDESK_DEMO") == "1" and os.getenv("PAPERDESK_PUBLIC_GEMINI") == "1"


def budget_enabled() -> bool:
    if public_gemini():
        return True
    return os.getenv("PAPERDESK_DEMO") != "1" and any(
        k in os.environ for k in ("PAPERDESK_DAILY_BUDGET_USD", "PAPERDESK_REQUEST_BUDGET_USD")
    )


def load_model(*, output_limit: int | None = None) -> BaseChatModel:
    """Build the chat model named by PAPERDESK_MODEL.

    The value is a "provider:model" string understood by LangChain's
    init_chat_model, so switching providers is a one-line change in .env and
    needs no code change. The matching provider package must be installed
    (see the optional dependencies in pyproject.toml).
    """
    if os.getenv("PAPERDESK_DEMO") == "1" and not public_gemini():
        from paperdesk.agent.demo import DemoModel
        return DemoModel()
    name = os.getenv("PAPERDESK_MODEL", "").strip()
    if public_gemini() and (not name.startswith("google_genai:gemini-") or not os.getenv("GOOGLE_API_KEY")):
        raise RuntimeError("Public Gemini needs a Gemini model and a server-side key.")
    if not name:
        raise RuntimeError(
            "PAPERDESK_MODEL is not set. Copy .env.example to .env and set it to a "
            "'provider:model' string, for example 'anthropic:claude-haiku-5-5'."
        )
    if budget_enabled():
        if not output_limit:
            raise ValueError("Use open_agent to initialize the spending ledger.")
        if not name.startswith("google_genai:"):
            return init_chat_model(name, max_tokens=output_limit, max_retries=0)
        # Google SDK counts attempts including the initial request. LangGraph
        # retries separately, with a fresh reservation for each attempt.
        return init_chat_model(name, max_output_tokens=output_limit, max_retries=1,
                               use_interactions_api=False, vertexai=False)
    if name.startswith("google_genai:gemini-"):
        return init_chat_model(name, max_retries=1)
    return init_chat_model(name)

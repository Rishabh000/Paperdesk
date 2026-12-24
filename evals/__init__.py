"""Repository-local evaluation tools. Disable remote tracing even if .env enables it."""
import os

os.environ["LANGSMITH_TRACING"] = os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ["DATABASE_URL"] = ""

os.environ["PAPERDESK_MARKET_PROVIDER"] = "synthetic"

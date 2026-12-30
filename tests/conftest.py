"""Shared test setup."""

import os

# Set before paperdesk is imported, so a DATABASE_URL in a local .env is not
# picked up: the default tests keep everything in memory. The Postgres tests
# pass PAPERDESK_TEST_DATABASE_URL explicitly.
os.environ["DATABASE_URL"] = ""

# Never send test transcripts to a configured LangSmith account.
os.environ["LANGSMITH_TRACING"] = os.environ["LANGCHAIN_TRACING_V2"] = "false"

os.environ["PAPERDESK_MARKET_PROVIDER"] = "synthetic"
os.environ["SEC_USER_AGENT"] = ""
os.environ["PAPERDESK_LANGSMITH_TRACING"] = "false"
os.environ["PAPERDESK_EVAL_TRACING"] = "false"

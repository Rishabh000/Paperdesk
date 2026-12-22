"""Shared test setup."""

import os

# Set before paperdesk is imported, so a DATABASE_URL in a local .env is not
# picked up: the default tests keep everything in memory. The Postgres tests
# pass PAPERDESK_TEST_DATABASE_URL explicitly.
os.environ["DATABASE_URL"] = ""

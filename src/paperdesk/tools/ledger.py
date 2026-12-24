"""Where the paper account is stored: in memory, or in Postgres.

A ledger hands out the account inside a transaction:

    with ledger.open() as account:
        account.cash -= 100      # saved when the block exits without an error

The broker's rules live in broker.py and never touch SQL. The Postgres ledger
locks the account row for the length of the block, so two orders can never
both spend the same cash.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from paperdesk.tools import constraints

STARTING_CASH = 100_000.00
DEFAULT_ACCOUNT = "demo"

SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_accounts (
    account_id TEXT PRIMARY KEY,
    cash       NUMERIC(14, 2) NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_positions (
    account_id TEXT NOT NULL REFERENCES paper_accounts ON DELETE CASCADE,
    ticker     TEXT NOT NULL,
    quantity   INTEGER NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (account_id, ticker)
);
CREATE TABLE IF NOT EXISTS paper_fills (
    account_id TEXT NOT NULL REFERENCES paper_accounts ON DELETE CASCADE,
    seq        INTEGER NOT NULL,
    order_id   TEXT,
    result     JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (account_id, seq),
    UNIQUE (account_id, order_id)
);
"""


@dataclass
class Account:
    cash: float = STARTING_CASH
    positions: dict[str, int] = field(default_factory=dict)
    # One entry per filled order, oldest first: the result the tool returned.
    fills: list[dict[str, Any]] = field(default_factory=list)

    policy: dict = field(default_factory=dict)
    today: int = 0

    def fill_for(self, order_id: str | None) -> dict[str, Any] | None:
        """The earlier fill placed under this order id, if there is one."""
        if order_id is None:
            return None
        return next((f for f in self.fills if f.get("order_id") == order_id), None)


class Ledger(Protocol):
    def open(self) -> Iterator[Account]: ...


class MemoryLedger:
    """Keeps the account in this process. It resets when the process exits."""

    def __init__(self) -> None:
        self.account = Account()
        self.lock = threading.RLock()
        self.day = None

    @contextmanager
    def open(self) -> Iterator[Account]:
        with self.lock:
            day = datetime.now(timezone.utc).date()
            if day != self.day:
                self.day, self.account.today = day, 0
            yield self.account


class PostgresLedger:
    """Keeps the account in Postgres, so it survives a restart."""

    def __init__(self, database_url: str, account_id: str = DEFAULT_ACCOUNT, *, initialize: bool = True) -> None:
        import psycopg  # imported here so the in-memory path needs no driver

        self._psycopg = psycopg
        self.database_url = database_url
        self.account_id = account_id
        if initialize:
            with psycopg.connect(database_url) as conn:
                conn.execute(SCHEMA)

    @contextmanager
    def open(self) -> Iterator[Account]:
        # The connection block is one transaction: it commits when the block
        # exits normally and rolls back if anything inside raises.
        with self._psycopg.connect(self.database_url) as conn:
            conn.execute(
                "INSERT INTO paper_accounts (account_id, cash) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (self.account_id, STARTING_CASH),
            )
            # FOR UPDATE makes a second order on this account wait here until
            # the first one has committed.
            (cash,) = conn.execute(
                "SELECT cash FROM paper_accounts WHERE account_id = %s FOR UPDATE", (self.account_id,)
            ).fetchone()
            conn.execute(constraints.LOCK, (self.account_id,))
            policy = constraints.assemble(conn.execute(
                constraints.READ, ("blocked." + self.account_id, "constraints." + self.account_id)
            ).fetchall())
            positions = dict(
                conn.execute(
                    "SELECT ticker, quantity FROM paper_positions WHERE account_id = %s", (self.account_id,)
                ).fetchall()
            )
            rows = conn.execute(
                "SELECT result, created_at FROM paper_fills WHERE account_id = %s ORDER BY seq", (self.account_id,)
            ).fetchall()
            fills = [row[0] for row in rows]
            now = conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)
            today = sum(ts.astimezone(timezone.utc).date() == now.date() for _, ts in rows)
            already_saved = len(fills)
            account = Account(cash=float(cash), positions=positions, fills=fills, policy=policy, today=today)

            original = account.cash, account.positions.copy()
            yield account
            if len(account.fills) == already_saved and (account.cash, account.positions) == original:
                return

            conn.execute(
                "UPDATE paper_accounts SET cash = %s WHERE account_id = %s", (account.cash, self.account_id)
            )
            conn.execute("DELETE FROM paper_positions WHERE account_id = %s", (self.account_id,))
            for ticker, quantity in account.positions.items():
                conn.execute(
                    "INSERT INTO paper_positions (account_id, ticker, quantity) VALUES (%s, %s, %s)",
                    (self.account_id, ticker, quantity),
                )
            for seq, fill in enumerate(account.fills[already_saved:], start=already_saved + 1):
                conn.execute(
                    "INSERT INTO paper_fills (account_id, seq, order_id, result, created_at) VALUES (%s, %s, %s, %s, %s)",
                    (self.account_id, seq, fill.get("order_id"), json.dumps(fill), now),
                )


def ledger_from_env() -> Ledger:
    """Postgres when DATABASE_URL is set, otherwise memory."""
    database_url = os.getenv("DATABASE_URL", "").strip()
    if not database_url:
        return MemoryLedger()
    return PostgresLedger(database_url, os.getenv("PAPERDESK_ACCOUNT", DEFAULT_ACCOUNT))

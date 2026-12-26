"""Rolling minute and Pacific calendar day limits for Gemini attempts."""
import asyncio
import math
import os
import time
from collections import deque
from datetime import datetime, timezone
from threading import Lock
from zoneinfo import ZoneInfo

import psycopg


class LimitReached(Exception):
    pass


class DailyQuotaReached(LimitReached):
    status_code = 429


def daily_window(now):
    """A provider snapshot already includes every request through its timestamp."""
    limit = int(os.getenv("PAPERDESK_GEMINI_RPD", "499"))
    if limit < 1:
        raise ValueError("PAPERDESK_GEMINI_RPD must be a positive integer")
    midnight = now.astimezone(ZoneInfo("America/Los_Angeles")).replace(
        hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    snapshot = os.getenv("PAPERDESK_GEMINI_USAGE_SNAPSHOT", "").strip()
    if snapshot:
        stamp, count = snapshot.split(",")
        cutoff = datetime.fromisoformat(stamp)
        if cutoff.tzinfo is None or int(count) < 0 or cutoff > now:
            raise ValueError("Expected a past timestamp with timezone and a nonnegative Gemini count")
        if cutoff >= midnight:
            return limit, cutoff, int(count)
    return limit, midnight, 0


def check_daily(limit, used):
    if used >= limit:
        raise DailyQuotaReached(f"Gemini daily request limit reached ({limit}). Resets at midnight Pacific time.")


class RateLimited(LimitReached):
    status_code = 429

    def __init__(self, limit, delay):
        self.delay = max(1, math.ceil(delay))
        super().__init__(f"Gemini limit reached ({limit} requests per minute). Retry after {self.delay}s.")


SCHEMA = """
CREATE TABLE IF NOT EXISTS paperdesk_gemini_requests (
    started timestamptz NOT NULL DEFAULT clock_timestamp()
);
"""
_local = deque()
_local_day = deque()
_lock = Lock()


def gemini_rpm(model):
    if not model.startswith("google_genai:gemini-"):
        return None
    limit = int(os.getenv("PAPERDESK_GEMINI_RPM", "10"))
    if limit < 1:
        raise ValueError("PAPERDESK_GEMINI_RPM must be a positive integer")
    daily_window(datetime.now(timezone.utc))  # Validate at startup.
    return limit


async def reserve_slot(conn, limit):
    """Serialize admission. The caller commits this alongside any cost reservation."""
    await conn.execute("LOCK TABLE paperdesk_gemini_requests IN SHARE ROW EXCLUSIVE MODE")
    now = (await (await conn.execute("SELECT clock_timestamp()")).fetchone())[0]
    daily, cutoff, prior = daily_window(now)
    # Keep the previous minute even across midnight. Never add the snapshot
    # to rows already included in the provider's count.
    await conn.execute("""DELETE FROM paperdesk_gemini_requests
                          WHERE started < %s AND started <= %s - interval '60 seconds'""", (cutoff, now))
    cursor = await conn.execute("SELECT count(*) FROM paperdesk_gemini_requests WHERE started >= %s", (cutoff,))
    check_daily(daily, prior + (await cursor.fetchone())[0])
    cursor = await conn.execute(
        """SELECT started FROM paperdesk_gemini_requests WHERE started > %s - interval '60 seconds'
           ORDER BY started DESC OFFSET %s LIMIT 1""", (now, limit - 1))
    if row := await cursor.fetchone():
        raise RateLimited(limit, 60 - (now - row[0]).total_seconds())
    await conn.execute("INSERT INTO paperdesk_gemini_requests(started) VALUES (%s)", (now,))


async def admit_unbudgeted(url, limit, *, wait=False):
    """Provider chat without USD limits and the standalone review CLI."""
    while True:
        try:
            if url:
                async with await psycopg.AsyncConnection.connect(url) as conn:
                    await conn.execute(SCHEMA)
                    await reserve_slot(conn, limit)
            else:
                with _lock:
                    wall = datetime.now(timezone.utc)
                    daily, cutoff, prior = daily_window(wall)
                    while _local_day and _local_day[0] < cutoff:
                        _local_day.popleft()
                    check_daily(daily, prior + len(_local_day))
                    now = time.monotonic()
                    while _local and _local[0] <= now - 60:
                        _local.popleft()
                    if len(_local) >= limit:
                        raise RateLimited(limit, 60 - (now - _local[-limit]))
                    _local.append(now)
                    _local_day.append(wall)
            return
        except RateLimited as exc:
            if not wait:
                raise
            await asyncio.sleep(exc.delay)

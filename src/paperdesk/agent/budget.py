"""Reserve estimated text model cost in Postgres before each attempt."""
import asyncio
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from uuid import uuid4

import psycopg
from langchain_core.messages import AIMessage, HumanMessage

from paperdesk.agent.pricing import Pricing, pricing_for
from paperdesk.agent import rate
from paperdesk.agent.rate import LimitReached as LimitReached

NANOS = 1_000_000_000
SCHEMA = """
CREATE TABLE IF NOT EXISTS paperdesk_usage (
    attempt uuid PRIMARY KEY,
    started timestamptz NOT NULL DEFAULT now(),
    request_id text NOT NULL,
    model text NOT NULL,
    charge_nano bigint NOT NULL,
    input_tokens integer,
    output_tokens integer,
    latency_ms integer
);
CREATE INDEX IF NOT EXISTS paperdesk_usage_started ON paperdesk_usage(started);
CREATE INDEX IF NOT EXISTS paperdesk_usage_request ON paperdesk_usage(request_id);
"""


def dollars(key):
    try:
        value = Decimal(os.environ[key])
    except (KeyError, InvalidOperation) as exc:
        raise ValueError(f"Set {key} to a nonnegative USD amount") from exc
    if not value.is_finite() or value < 0:
        raise ValueError(f"Invalid {key}")
    return int(value * NANOS)


@dataclass(frozen=True)
class Budget:
    url: str
    daily: int
    request: int
    output: int
    tools: int
    turns: int
    inputs: int
    pricing: Pricing
    wait_for_slot: bool = False
    request_prefix: str = ""

    @classmethod
    async def configured(cls, url, *, wait_for_slot=False):
        if not url:
            raise ValueError("Set DATABASE_URL to enable persistent spending limits.")
        pricing = pricing_for(os.getenv("PAPERDESK_MODEL", "").strip())
        rpm = rate.gemini_rpm(pricing.model)
        limits = cls(url, dollars("PAPERDESK_DAILY_BUDGET_USD"), dollars("PAPERDESK_REQUEST_BUDGET_USD"),
                     int(os.getenv("PAPERDESK_MAX_OUTPUT_TOKENS", "1000")),
                     int(os.getenv("PAPERDESK_MAX_TOOL_CALLS", "5")),
                     int(os.getenv("PAPERDESK_MAX_TURNS", "20")),
                     int(os.getenv("PAPERDESK_MAX_INPUT_TOKENS", "20000")), pricing, wait_for_slot)
        if min(limits.output, limits.turns, limits.inputs) < 1 or limits.tools < 0:
            raise ValueError("Invalid Paperdesk token, tool or turn limit")
        async with await psycopg.AsyncConnection.connect(url) as conn:
            await conn.execute(SCHEMA + (rate.SCHEMA if rpm else ""))
        return limits

    async def reserve(self, request_id, estimate):
        while True:
            try:
                return await self._reserve_once(request_id, estimate)
            except rate.RateLimited as exc:
                if not self.wait_for_slot:
                    raise
                # Release both locks and the connection before waiting.
                await asyncio.sleep(exc.delay)

    async def _reserve_once(self, request_id, estimate):
        attempt = uuid4()
        async with await psycopg.AsyncConnection.connect(self.url) as conn:
            # Serialize the check and insert across workers. Release before inference.
            await conn.execute("LOCK TABLE paperdesk_usage IN SHARE ROW EXCLUSIVE MODE")
            cursor = await conn.execute("""
                SELECT coalesce(sum(charge_nano) FILTER (WHERE started >=
                     (date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC')),0),
                       coalesce(sum(charge_nano) FILTER (WHERE request_id = %s),0)
                FROM paperdesk_usage
            """, (request_id,))
            daily, current = await cursor.fetchone()
            if current + estimate > self.request:
                raise LimitReached("Request budget reached. Try a shorter question in a new chat.")
            if daily + estimate > self.daily:
                raise LimitReached("Daily model budget reached. It resets at midnight UTC.")
            if rpm := rate.gemini_rpm(self.pricing.model):
                await rate.reserve_slot(conn, rpm)
            await conn.execute("""INSERT INTO paperdesk_usage(attempt, request_id, model, charge_nano)
                                  VALUES (%s,%s,%s,%s)""", (attempt, request_id, self.pricing.model, estimate))
        return attempt

    async def invoke(self, model, prompt, schemas, messages, *, span=None):
        turns = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
        if len(turns) > self.turns:
            raise LimitReached("Turn limit reached. Start a new chat.")
        latest = turns[-1]
        used = sum(len(m.tool_calls) for m in messages[latest:] if isinstance(m, AIMessage))
        # Text only. Count serialized bytes plus framing overhead, including tools.
        size = len(json.dumps([schemas, [m.model_dump(mode="json") for m in prompt]],
                              ensure_ascii=False).encode()) + 1024 + 64 * len(prompt)
        if size > self.inputs:
            raise LimitReached("Input limit reached. Start a new chat with a shorter question.")
        day = datetime.now(timezone.utc).date()
        estimate = self.pricing.cost(size, self.output, day)
        attempt = await self.reserve(self.request_prefix + messages[latest].id, estimate)
        if span is not None:
            span["reserved_usd"] = estimate / NANOS
        start = time.monotonic()
        try:
            response = await model.ainvoke(prompt)
        finally:
            latency = round((time.monotonic() - start) * 1000)
            if span is not None:
                span["model_latency_ms"] = latency
        usage = response.usage_metadata
        # Missing usage, crashes and timeouts keep the entire reservation.
        if usage and usage.get("input_tokens", 0) > 0 and usage.get("output_tokens", 0) > 0:
            inputs = usage["input_tokens"]
            outputs = max(usage["output_tokens"], usage.get("total_tokens", 0) - inputs)
            async with await psycopg.AsyncConnection.connect(self.url) as conn:
                await conn.execute("""UPDATE paperdesk_usage SET charge_nano=%s, input_tokens=%s,
                                      output_tokens=%s, latency_ms=%s WHERE attempt=%s""",
                                   (self.pricing.cost(inputs, outputs, day), inputs, outputs, latency, attempt))
        if used + len(response.tool_calls) > self.tools:
            raise LimitReached("Tool limit reached. The additional calls were not executed.")
        return response

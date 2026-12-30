"""Metadata-only request traces. Never send free-form inputs, outputs or errors."""
import asyncio
import hashlib
import logging
import os
import re
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from uuid import uuid4

from anyio import move_on_after
from langsmith import tracing_context
from langsmith.run_trees import RunTree

from paperdesk.agent.prompts import SYSTEM_PROMPT

CURRENT = ContextVar("paperdesk_run", default=None)
CASE = ContextVar("paperdesk_case", default=None)
CAPTURE = ContextVar("paperdesk_eval", default=None)
PROMPT = hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()[:16]
log = logging.getLogger(__name__)


def now():
    return datetime.now(timezone.utc)


def category(exc):
    if isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
        return "cancelled"
    if isinstance(exc, TimeoutError) or "timeout" in type(exc).__name__.lower():
        return "timeout"
    if type(exc).__name__ in ("LimitReached", "SpendLimit"):
        return "budget_or_policy_limit"
    code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if code == 429:
        return "rate_limit"
    if code in (401, 403):
        return "authentication"
    if isinstance(code, int) and code >= 500:
        return "provider_unavailable"
    if isinstance(exc, ConnectionError):
        return "connection"
    return "execution_error"


def opaque(value):
    return hashlib.sha256(value.encode()).hexdigest()[:24]


class Trace:
    def __init__(self, thread, session="", action="chat"):
        self.id = uuid4()
        self.started = now()
        self.action = action
        self.meta = dict(thread_id=opaque(thread), session_id=opaque(session or thread),
                         prompt_version=PROMPT, action=action)
        self.steps = []
        if CASE.get():
            self.meta["eval_case"] = CASE.get()
            self.meta["thread_id"] = opaque(session + thread)

    def snapshot(self):
        return dict(id=str(self.id), started=self.started.isoformat(), **self.meta,
                    steps=[dict(step) for step in self.steps])

    def finish(self):
        ended = now()
        totals = {key: sum(s.get(key, 0) for s in self.steps)
                  for key in ("input_tokens", "output_tokens", "estimated_cost_usd")}
        self.meta.update(totals, duration_ms=round((ended-self.started).total_seconds()*1000, 2))
        capture = CAPTURE.get()
        if capture is not None:
            record = self.snapshot()
            capture.append(record)
        log.info("Paperdesk run %s action=%s duration_ms=%s failure=%s", self.id, self.action,
                 self.meta["duration_ms"], self.meta.get("failure"))
        if CASE.get():
            enabled = os.getenv("PAPERDESK_EVAL_TRACING", "")
        else:
            enabled = os.getenv("PAPERDESK_LANGSMITH_TRACING", os.getenv("LANGSMITH_TRACING", ""))
        if enabled.lower() not in ("true", "1"):
            return
        try:
            root = RunTree(id=self.id, name="User request", start_time=self.started,
                           project_name=os.getenv("LANGSMITH_PROJECT") or "default",
                           extra={"metadata": self.meta}, inputs={})
            for item in self.steps:
                start = datetime.fromisoformat(item["started"])
                stop = datetime.fromisoformat(item["ended"])
                metrics = {k: v for k, v in item.items() if k not in {"started", "ended", "name", "kind"}}
                outputs = {}
                if "input_tokens" in metrics:
                    outputs["usage_metadata"] = {k: metrics[k] for k in ("input_tokens", "output_tokens")}
                    outputs["usage_metadata"]["total_tokens"] = sum(outputs["usage_metadata"].values())
                    if "estimated_cost_usd" in metrics:
                        outputs["usage_metadata"]["total_cost"] = metrics["estimated_cost_usd"]
                root.create_child(item["name"], run_type=item["kind"], start_time=start, end_time=stop,
                                  inputs={}, outputs=outputs, extra={"metadata": metrics},
                                  error=item.get("failure"))
            root.end(end_time=ended, outputs=totals, error=self.meta.get("failure"))
            root.post(exclude_child_runs=False)
            if capture is not None and CASE.get():
                record["langsmith_url"] = root.get_url()
        except Exception:
            log.warning("Trace upload failed for %s", self.id)


@contextmanager
def recording(trace):
    # Disable implicit LangChain callbacks: those would include model messages,
    # tool payloads and exception text. Only explicit safe fields are uploaded.
    token = CURRENT.set(trace)
    try:
        with tracing_context(enabled=False):
            yield trace
    except BaseException as exc:
        trace.meta["failure"] = category(exc)
        raise
    finally:
        CURRENT.reset(token)
        trace.finish()


@asynccontextmanager
async def persisted(trace, store, profile):
    """Write before graph execution so a killed worker leaves an incomplete trace."""
    namespace = ("run_traces", profile)

    async def save(status):
        record = dict(trace.snapshot(), status=status)
        try:
            # Bound cleanup on disconnect. A trace failure must never replay a trade.
            with move_on_after(5, shield=True) as scope:
                await store.aput(namespace, record["id"], record, index=False)
            if not scope.cancel_called:
                return
        except Exception:
            pass
        log.error("Could not persist trace %s (%s)", trace.id, status)

    await save("incomplete")
    try:
        with recording(trace):
            yield trace
    finally:
        if trace.meta.get("failure"):
            status = "cancelled" if trace.meta["failure"] == "cancelled" else "failed"
        elif any(step.get("status") == "interrupted" for step in trace.steps):
            status = "awaiting_approval"
        else:
            status = "completed"
        await save(status)


@contextmanager
def step(name, kind="chain"):
    run = CURRENT.get()
    item = {"name": name, "kind": kind, "started": now().isoformat()}
    if run:
        run.steps.append(item)
    start = time.perf_counter()
    try:
        yield item
    except BaseException as exc:
        if type(exc).__name__ == "GraphInterrupt":
            item["status"] = "interrupted"
        else:
            item["failure"] = category(exc)
        raise
    finally:
        item.update(ended=now().isoformat(), duration_ms=round((time.perf_counter()-start)*1000, 3))


def model_info(item, model, budget):
    run = CURRENT.get()
    name = budget.pricing.model if budget else getattr(model, "model_name", None) or getattr(model, "model", None)
    if not isinstance(name, str) or not re.fullmatch(r"[\w.:/-]{1,96}", name):
        name = type(model).__name__
    item["ls_model_name"] = name
    if run:
        run.meta["model"] = name
        run.meta["model_version"] = name


def usage(item, response, budget):
    if response.response_metadata:
        version = response.response_metadata.get("model_version") or response.response_metadata.get("model_name")
        if isinstance(version, str) and re.fullmatch(r"[\w.:/-]{1,96}", version):
            item["model_version"] = version
            if CURRENT.get():
                CURRENT.get().meta["model_version"] = version
    data = response.usage_metadata
    if not data:
        item["usage_available"] = False
        return
    inputs = data["input_tokens"]
    outputs = max(data["output_tokens"], data.get("total_tokens", 0) - inputs)
    item.update(input_tokens=inputs, output_tokens=outputs)
    if budget:
        item["estimated_cost_usd"] = budget.pricing.cost(inputs, outputs, now().date()) / 1e9

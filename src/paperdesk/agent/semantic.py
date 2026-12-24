"""Advisory profile memories. Never used to authorize, restrict or submit orders."""
import hashlib
import os
import re
import unicodedata

from langgraph.store.base import PutOp

from paperdesk.agent import monitor

PATTERNS = {
    "risk": r"(?:avoid |i avoid |i(?:'m| am) risk |my risk (?:tolerance|preference) )",
    "research": r"(?:i (?:researched|studied|analyzed|looked into) |i(?:'ve| have) researched )",
    "preference": r"(?:i (?:prefer|like|favor|favour|focus on) |my preference is )",
}


def enabled(store):
    return bool(getattr(store, "index_config", None))


def threshold():
    value = float(os.getenv("PAPERDESK_MEMORY_THRESHOLD", "0.30"))
    if not 0 <= value <= 1:
        raise ValueError("PAPERDESK_MEMORY_THRESHOLD must be between 0 and 1")
    return value


def classify(text):
    text = re.sub(r"^remember(?: that)?[,:]?\s+", "", text.strip(), flags=re.I)
    if not text.endswith("?") and len(text) <= 600:
        for kind, pattern in PATTERNS.items():
            if re.match(pattern, text, re.I):
                return kind, text
    return None


def fingerprint(text):
    normalized = " ".join(unicodedata.normalize("NFKC", text).casefold().split()).rstrip(".!")
    return hashlib.sha256(normalized.encode()).hexdigest()


def summary_id(thread):
    return hashlib.sha256(("thread:" + thread).encode()).hexdigest()


def public(item):
    return {"id": item.key, "category": item.value["category"], "text": item.value["text"]}


async def save(store, profile, category, text, key=None):
    """Content-addressed facts merge repeated saves. Edits replace the old vector."""
    ns = ("semantic", profile)
    text = " ".join(text.split())
    if not text or len(text) > 1000:
        raise ValueError("Enter 1 to 1000 characters.")
    old = await store.aget(ns, key) if key else None
    if key and not old:
        raise LookupError
    if old and old.value["category"] == "summary":
        category = "summary"
        value = {**old.value, "text": text, "edited": True}
        target = key
    else:
        if category not in PATTERNS:
            raise ValueError("Invalid memory category.")
        target = fingerprint(text)
        value = {"category": category, "text": text}
    ops = [PutOp(ns, target, value)]
    if key and key != target:
        ops.append(PutOp(ns, key, None))
    await store.abatch(ops)
    return {"id": target, "category": category, "text": text}


async def remove(store, profile, key):
    ns = ("semantic", profile)
    old = await store.aget(ns, key)
    if not old:
        raise LookupError
    ops = [PutOp(ns, key, None)]
    if old.value["category"] == "summary":
        # Suppress re-indexing this transcript if the chat is resumed.
        ops.append(PutOp(("forgotten", profile), key, {"deleted": True}, index=False))
    await store.abatch(ops)


async def save_summary(store, profile, thread, text):
    if not text:
        return
    key = summary_id(thread)
    ns = ("semantic", profile)
    if await store.aget(("forgotten", profile), key):
        return
    previous = await store.aget(ns, key)
    if previous and (previous.value.get("edited") or previous.value["text"] == text):
        return
    await store.aput(ns, key, {"category": "summary", "text": text[:1000]})


async def relevant(store, profile, thread, query):
    if not profile or not enabled(store) or not query.strip():
        return []
    cutoff = threshold()
    with monitor.step("Search semantic memory") as span:
        items = await store.asearch(("semantic", profile), query=query, limit=12)
        seen, matches = set(), []
        for item in items:
            if item.key == summary_id(thread) or item.score is None or item.score < cutoff:
                continue
            signature = fingerprint(item.value["text"])
            if signature not in seen:
                seen.add(signature)
                matches.append({**public(item), "score": round(item.score, 4)})
                if len(matches) == 3:
                    break
        span.update(match_count=len(matches), threshold=cutoff)
        return matches

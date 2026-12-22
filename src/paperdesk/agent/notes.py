"""A2A JSON-RPC client for the private filing agent."""
import hashlib
import json
import os
from uuid import uuid4

import httpx
from fastapi import HTTPException


def research(snapshot):
    """Use the latest complete research turn, never arbitrary client-supplied text."""
    items = snapshot["items"]
    start = max((i for i, item in enumerate(items) if item["type"] == "user"), default=len(items))
    turn = items[start:]
    tools = [item for item in turn if item["type"] == "tool"]
    if (snapshot["unfinished"] or snapshot["pending_approval"] or not tools
            or turn[-1]["type"] != "assistant" or any(
                t["is_error"] or t["name"] not in ("get_quote", "search_filings") for t in tools)):
        raise HTTPException(409, "Finish a quote or filing search before saving a note.")
    body = turn[-1]["text"].strip()
    if not body or len(body) > 8000:
        raise HTTPException(422, "The research answer must contain 1–8000 characters.")
    return body


async def send(profile, body=None):
    url = os.getenv("PAPERDESK_NOTES_URL")
    if not url:
        raise HTTPException(503, "Notes agent is not configured.")
    payload = {"owner": profile, "action": "list" if body is None else "file"}
    if body is not None:
        payload.update(body=body, note_id=hashlib.sha256(body.encode()).hexdigest())
    uid = uuid4().hex
    rpc = {"jsonrpc": "2.0", "method": "message/send", "id": uid,
           "params": {"message": {"role": "user", "kind": "message", "messageId": uid,
                                  "parts": [{"kind": "text", "text": json.dumps(payload)}]},
                      "configuration": {"blocking": True}}}
    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            response = await client.post(url, json=rpc)
            response.raise_for_status()
        packet = response.json()
        task = packet["result"]
        if packet["id"] != uid or task["status"]["state"] != "completed":
            raise ValueError("Task incomplete")
        result = json.loads(task["artifacts"][-1]["parts"][0]["text"])
        if body is not None and result["filed"] == payload["note_id"]:
            return {"filed": True}
        if body is None and isinstance(result["notes"], list):
            return result
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        pass
    raise HTTPException(502, "Notes agent unavailable. Retry shortly.")

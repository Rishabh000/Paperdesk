"""Exercise streaming and a simulated approval on a fresh demo profile."""
import json
import sys
from time import monotonic
from uuid import uuid4

import httpx


def check(url):
    local = url == "http://127.0.0.1:18080"
    if not local and not url.startswith("https://"):
        raise ValueError("Use an HTTPS Render origin")
    with httpx.Client(base_url=url, timeout=120) as client:
        client.get("/api/health").raise_for_status()
        cookie, = [c for c in client.cookies.jar if c.name == "paperdesk_profile"]
        assert cookie.secure
        if local:
            # Render terminates TLS. Only the disposable loopback test uses HTTP.
            cookie.secure = False
        info = client.get("/api/demo").raise_for_status().json()
        assert info["demo"] and not info["public_quotes"] and info["cash"] == 100000
        thread = uuid4().hex
        path = "/api/threads/" + thread
        events, times = [], []
        with client.stream("POST", "/api/chat", json={"message": "NVLX risks", "thread_id": thread}) as res:
            res.raise_for_status()
            assert res.headers["content-type"].startswith("text/event-stream")
            for line in res.iter_lines():
                if line.startswith("data: "):
                    event = json.loads(line[6:])
                    events.append(event)
                    if event["type"] == "token":
                        times.append(monotonic())
        assert events[-1]["type"] == "done" and not any(e["type"] == "error" for e in events)
        assert len(times) > 1 and times[-1] - times[0] > 0.01, "Reply may be buffered"
        assert "NVLX-10K" in "".join(e.get("text", "") for e in events)
        print(f"Received {len(times)} reply chunks over {times[-1]-times[0]:.3f}s")
        assert client.post(path + "/notes").raise_for_status().json()["filed"]
        assert len(client.get("/api/notes").raise_for_status().json()["notes"]) == 1
        result = client.post("/api/chat", json={"message": "Buy 2 NVLX", "thread_id": thread})
        approval, = [e for line in result.text.splitlines() if line.startswith("data: ")
                     and (e := json.loads(line[6:]))["type"] == "approval_required"]
        assert client.get("/api/demo").json()["cash"] == 100000
        trade, = approval["trades"]
        client.post(path + "/approval", json={"decisions": {trade["id"]: "approve"}}).raise_for_status()
        assert client.get("/api/demo").json()["cash"] == 99715.30
        for message in ("I prefer renewable energy companies.", "Which clean power firms do I like?"):
            result = client.post("/api/chat", json={"thread_id": uuid4().hex, "message": message})
            result.raise_for_status()
        assert "renewable energy" in result.text
        assert client.get("/api/memory").raise_for_status().json()["memories"]
        print("Synthetic data, secure cookie, notes, approval, balance and memory passed.")


if __name__ == "__main__":
    check(sys.argv[1].rstrip("/"))

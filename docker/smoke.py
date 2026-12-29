"""Run against a local Compose demo. Creates two disposable browser profiles."""
import json
import uuid

import httpx


def check():
    url = "http://127.0.0.1:8000"
    thread = uuid.uuid4().hex
    path = f"/api/threads/{thread}"
    with httpx.Client(base_url=url, timeout=20) as user, httpx.Client(base_url=url) as other:
        assert user.get("/api/demo").json()["cash"] == 100000
        assert other.get("/api/demo").json()["cash"] == 100000
        response = user.post("/api/chat", json={"thread_id": thread, "message": "NVLX risks"})
        assert "NVLX-10K" in response.text, response.text
        trace_path = "/api/traces/" + response.headers["x-run-id"]
        trace = user.get(trace_path).raise_for_status().json()
        assert trace["status"] == "completed"
        assert any(step.get("tool") == "search_filings" for step in trace["steps"])
        assert other.get(trace_path).status_code == 404
        print("Postgres trace lookup and profile isolation passed.")
        for _ in range(2):
            response = user.post(path + "/notes")
            assert response.json() == {"filed": True}, response.text
        notes = user.get("/api/notes").json()["notes"]
        assert len(notes) == 1 and "NVLX-10K" in notes[0]["body"]
        assert other.get("/api/notes").json()["notes"] == []
        assert other.post(path + "/notes").status_code == 404
        response = user.post("/api/chat", json={"thread_id": thread, "message": "Buy 2 NVLX"})
        events = [json.loads(s[6:]) for s in response.text.splitlines() if s]
        assert events[1]["type"] == "approval_required", events
        assert user.get("/api/demo").json()["cash"] == 100000
        trade = events[1]["trades"][0]
        response = user.post(path + "/approval", json={"decisions": {trade["id"]: "approve"}})
        assert "position 2" in response.text.lower(), response.text
        assert user.get("/api/demo").json()["cash"] == 99715.30
        assert other.get("/api/demo").json()["cash"] == 100000
        print("A2A filing, duplicate handling, isolation, approval and seeded balances passed.")

        def ask(client, text):
            response = client.post("/api/chat", json={"thread_id": uuid.uuid4().hex, "message": text})
            response.raise_for_status()
            events = [json.loads(line[6:]) for line in response.text.splitlines() if line]
            assert all(e["type"] != "error" for e in events)
            return "".join(e["text"] for e in events if e["type"] == "token")

        ask(user, "Limit me to one trade per day.")
        assert "Daily trade limit" in ask(user, "Buy 1 QNTA")
        assert user.get("/api/demo").json()["cash"] == 99715.30
        print("Daily limit enforced across chats.")
        ask(user, "I prefer renewable energy companies.")
        query = "Which clean power firms do I like?"
        assert "renewable energy" in ask(user, query)
        assert "renewable energy" not in ask(other, query)
        items = user.get("/api/memory").json()["memories"]
        item, = [m for m in items if m["category"] == "preference"]
        path = "/api/memory/items/" + item["id"]
        assert other.delete(path).status_code == 404
        edited = user.put(path, json={"category": "risk", "text": "Avoid highly leveraged companies."})
        edited.raise_for_status()
        assert "leveraged" in ask(user, "Companies with excessive debt")
        user.delete("/api/memory/items/" + edited.json()["id"]).raise_for_status()
        assert "leveraged" not in ask(user, "Companies with excessive debt")
        print("Semantic cross-chat recall, isolation, editing and deletion passed.")


if __name__ == "__main__":
    check()

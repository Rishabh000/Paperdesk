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


if __name__ == "__main__":
    check()

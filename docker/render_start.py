"""Run a synthetic Render demo with optional budgeted Gemini and private ADK."""
import os
import signal
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlsplit

NOTES = "http://127.0.0.1:8080"


def gemini_settings():
    if os.getenv("PAPERDESK_PUBLIC_GEMINI") != "1":
        return {}
    model = os.getenv("PAPERDESK_MODEL", "").strip()
    key = os.getenv("GOOGLE_API_KEY", "").strip()
    if not key or not model.startswith("google_genai:gemini-"):
        sys.exit("Public Gemini requires GOOGLE_API_KEY and a Google Gemini PAPERDESK_MODEL.")
    defaults = {
        "PAPERDESK_REQUEST_BUDGET_USD": "0.05",
        "PAPERDESK_DAILY_BUDGET_USD": "2",
        "PAPERDESK_MONTHLY_BUDGET_USD": "10",
        "PAPERDESK_PROFILE_RPD": "20",
        "PAPERDESK_GEMINI_RPM": "10",
        "PAPERDESK_GEMINI_RPD": "499",
        "PAPERDESK_PRICES_USD_PER_MILLION": "{}",
        "PAPERDESK_MODEL_TIMEOUT": "90",
    }
    return dict({k: os.getenv(k, v) for k, v in defaults.items()},
                PAPERDESK_PUBLIC_GEMINI="1", GOOGLE_API_KEY=key, PAPERDESK_MODEL=model)


def langsmith_settings():
    # Explicit RunTree exports only. Leave SDK auto-tracing off in both processes.
    key = os.getenv("LANGSMITH_API_KEY", "").strip()
    if not key or os.getenv("LANGSMITH_TRACING", "true").strip().lower() not in ("true", "1"):
        return {}
    settings = {
        "LANGSMITH_API_KEY": key,
        "LANGSMITH_PROJECT": os.getenv("LANGSMITH_PROJECT", "").strip() or "paperdesk-render",
        "PAPERDESK_LANGSMITH_TRACING": "true",
    }
    for name in ("LANGSMITH_ENDPOINT", "LANGSMITH_WORKSPACE_ID"):
        if value := os.getenv(name, "").strip():
            settings[name] = value
    return settings


def main():
    gemini = gemini_settings()
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url or "-pooler." in (urlsplit(url).hostname or ""):
        sys.exit("Set DATABASE_URL to a direct PostgreSQL connection string.")
    port = str(int(os.environ.get("PORT", "10000")))
    # The notes agent receives no OAuth or inference credentials.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "PYTHONUNBUFFERED", "PYTHONDONTWRITEBYTECODE",
                                     "MALLOC_ARENA_MAX", "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS",
                                     "RAYON_NUM_THREADS") if k in os.environ}
    env.update(DATABASE_URL=url, LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false")
    children = []

    def stop(*_):
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        children.append(subprocess.Popen(
            ["/opt/notes/bin/uvicorn", "app.fast_api_app:app", "--host", "127.0.0.1", "--port", "8080"],
            cwd="/service", env=dict(env, APP_URL=NOTES)))
        for _ in range(180):
            if children[0].poll() is not None:
                sys.exit("Notes agent exited during startup.")
            try:
                with urllib.request.urlopen(NOTES + "/a2a/notes/.well-known/agent-card.json", timeout=2):
                    break
            except OSError:
                time.sleep(0.5)
        else:
            sys.exit("Notes agent failed its readiness check.")
        env.update(PAPERDESK_DEMO="1", PAPERDESK_MARKET_PROVIDER="synthetic", PAPERDESK_HTTPS="1",
                   PAPERDESK_REQUEST_BUDGET_USD="0", PAPERDESK_DAILY_BUDGET_USD="0",
                   PAPERDESK_NOTES_URL=NOTES + "/a2a/notes", PAPERDESK_SEMANTIC_MEMORY="1",
                   PAPERDESK_COMPACT="1")
        env.update(gemini)
        tracing = langsmith_settings()
        env.update(tracing)
        print("LangSmith metadata export:", "configured" if tracing else "off", flush=True)
        # Only the web process needs OAuth credentials. Keep callback codes out of logs.
        for key in ("PAPERDESK_GOOGLE_CLIENT_ID", "PAPERDESK_GOOGLE_CLIENT_SECRET"):
            if os.getenv(key):
                env[key] = os.environ[key]
        env["PAPERDESK_PUBLIC_URL"] = os.getenv("PAPERDESK_PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL", "")
        children.append(subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "paperdesk.api.server:app", "--host", "0.0.0.0",
             "--port", port, "--no-proxy-headers", "--no-access-log", "--workers", "1"], env=env))
        while all(child.poll() is None for child in children):
            time.sleep(1)
        sys.exit("A required service exited. Restart the container.")
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    main()

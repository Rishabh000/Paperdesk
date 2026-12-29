"""No external requests. A disposable signing key stands in for Google's keys."""
import base64
import hashlib
import os
import time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from langgraph.checkpoint.memory import InMemorySaver

from paperdesk.api import auth
from paperdesk.api.server import create_app
from paperdesk.agent.graph import build_graph
from paperdesk.agent.demo import DemoModel

DB = os.getenv("PAPERDESK_TEST_DATABASE_URL")
ORIGIN = "https://paperdesk.example"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
JWK = dict(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True), kid="test", use="sig")


def mock_google(monkeypatch, claims):
    def respond(request):
        if request.url.host == "oauth2.googleapis.com":
            form = parse_qs(request.content.decode())
            assert form["redirect_uri"] == [ORIGIN + auth.CALLBACK]
            assert form["code_verifier"] == [claims["verifier"]]
            token = jwt.encode({k: v for k, v in claims.items() if k != "verifier"}, KEY,
                               algorithm="RS256", headers={"kid": "test"})
            return httpx.Response(200, json={"id_token": token})
        assert str(request.url) == "https://www.googleapis.com/oauth2/v3/certs"
        return httpx.Response(200, json={"keys": [JWK]})

    client = httpx.AsyncClient
    monkeypatch.setattr(auth, "httpx", type("MockHTTP", (), {
        "AsyncClient": staticmethod(lambda **kw: client(transport=httpx.MockTransport(respond), **kw)),
        "HTTPError": httpx.HTTPError,
    }))


def identity():
    return dict(iss="https://accounts.google.com", aud="client", sub=uuid4().hex,
                iat=int(time.time()), exp=int(time.time()) + 600, nonce="sample", verifier="test",
                email="demo@example.com", email_verified=True)


@pytest.mark.parametrize("change", [
    {"nonce": "wrong"}, {"iss": "https://example.com"}, {"email_verified": False},
    {"aud": "other"}, {"azp": "other"}, {"exp": 1},
])
async def test_token_rejection(change, monkeypatch):
    mock_google(monkeypatch, identity() | change)
    with pytest.raises((ValueError, jwt.PyJWTError)):
        await auth.GoogleLogin("client", "secret", ORIGIN, None).verify("code", "test", "sample")


async def test_guest_without_oauth(monkeypatch):
    monkeypatch.delenv("PAPERDESK_GOOGLE_CLIENT_SECRET", raising=False)
    app = create_app(build_graph(DemoModel(), [], InMemorySaver()))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as user:
        assert (await user.get("/api/auth/google")).status_code == 404
        assert "google" not in (await user.get("/api/demo")).json()


@pytest.mark.skipif(not DB, reason="Needs the dedicated test database")
async def test_guest_google_isolation_and_logout(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", DB)
    monkeypatch.setenv("PAPERDESK_PUBLIC_URL", ORIGIN)
    monkeypatch.setenv("PAPERDESK_GOOGLE_CLIENT_ID", "client")
    monkeypatch.setenv("PAPERDESK_GOOGLE_CLIENT_SECRET", "secret")
    claims = identity()
    mock_google(monkeypatch, claims)
    app = create_app(build_graph(DemoModel(), [], InMemorySaver()))
    transport = httpx.ASGITransport(app=app)

    async def start(client):
        guest_token = client.cookies.get("paperdesk_profile")
        response = await client.get("/api/auth/google")
        assert response.status_code == 303
        if guest_token:
            assert guest_token == client.cookies["paperdesk_profile"]
            assert any("paperdesk_profile=" in cookie and "samesite=lax" in cookie.lower()
                       for cookie in response.headers.get_list("set-cookie"))
        query = parse_qs(urlsplit(response.headers["location"]).query)
        assert query["scope"] == ["openid email"]
        verifier = client.cookies[auth.FLOW]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        assert query["code_challenge"] == [challenge]
        claims.update(nonce=query["nonce"][0], verifier=verifier)
        return {"state": query["state"][0], "code": "code"}

    async with (app.router.lifespan_context(app),
                httpx.AsyncClient(transport=transport, base_url=ORIGIN) as user,
                httpx.AsyncClient(transport=transport, base_url=ORIGIN) as other):
        guest = (await user.get("/api/demo")).json()
        assert guest["google"] and guest["email"] is None
        thread = uuid4().hex
        await user.post("/api/chat", json={"thread_id": thread, "message": "Never trade NVLX"})
        params = await start(user)
        assert (await other.get(auth.CALLBACK, params=params)).status_code == 400
        assert (await user.get(auth.CALLBACK, params={"state": "bad"})).status_code == 400
        response = await user.get(auth.CALLBACK, params=params)
        assert response.headers["location"] == "/?auth=signed-in"
        session = user.cookies[auth.SESSION]
        assert "HttpOnly" in response.headers["set-cookie"] and "Secure" in response.headers["set-cookie"]
        assert (await user.get(auth.CALLBACK, params=params)).status_code == 400
        account = (await user.get("/api/demo")).json()
        assert account["email"] == claims["email"] and account["workspace"] != guest["workspace"]
        assert (await user.get("/api/threads/" + thread)).status_code == 404
        assert (await user.get("/api/memory")).json()["blocked"] == []
        assert (await user.get("/api/memory", headers={"X-Paperdesk-Workspace": guest["workspace"]})).status_code == 409
        await user.post("/api/chat", json={"thread_id": uuid4().hex, "message": "Never trade QNTA"})
        await other.get(auth.CALLBACK, params=await start(other))
        assert (await other.get("/api/memory")).json()["blocked"] == ["QNTA"]
        assert (await user.post("/api/auth/logout", headers={"origin": "https://elsewhere.test"})).status_code == 403
        assert (await user.post("/api/auth/logout", headers={"origin": ORIGIN})).status_code == 303
        assert (await user.get("/api/memory")).json()["blocked"] == ["NVLX"]
        assert await auth.configured().session(session) is None
        assert (await other.get("/api/demo")).json()["workspace"] == account["workspace"]
        async with await psycopg.AsyncConnection.connect(DB) as conn:
            await conn.execute("UPDATE paperdesk_sessions SET expires=now() WHERE token_hash=%s",
                               (auth.digest(other.cookies[auth.SESSION]),))
        assert (await other.get("/api/demo")).json()["email"] is None

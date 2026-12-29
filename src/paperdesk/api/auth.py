"""Optional Google OpenID Connect. Only opaque, revocable sessions reach the browser."""
import base64
import hashlib
import os
import secrets
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
import psycopg
from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse

CALLBACK = "/api/auth/google/callback"
SESSION = "paperdesk_session"
FLOW = "paperdesk_login"
LIFETIME = 7 * 86400
SCHEMA = """
CREATE TABLE IF NOT EXISTS paperdesk_logins (
    state_hash text PRIMARY KEY, browser_hash text NOT NULL,
    nonce text NOT NULL, expires timestamptz NOT NULL
);
CREATE TABLE IF NOT EXISTS paperdesk_sessions (
    token_hash text PRIMARY KEY, profile text NOT NULL,
    email text NOT NULL, expires timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS paperdesk_sessions_expiry ON paperdesk_sessions(expires);
CREATE INDEX IF NOT EXISTS paperdesk_login_expiry ON paperdesk_logins(expires);
"""


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def configured():
    client = os.getenv("PAPERDESK_GOOGLE_CLIENT_ID", "").strip()
    secret = os.getenv("PAPERDESK_GOOGLE_CLIENT_SECRET", "").strip()
    origin = os.getenv("PAPERDESK_PUBLIC_URL", "").strip().rstrip("/")
    db = os.getenv("DATABASE_URL")
    if not all((client, secret, origin, db)):
        return None
    url = urlsplit(origin)
    if (not url.hostname or url.username or url.password or url.path or url.query or url.fragment
            or not (url.scheme == "https" or (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1")))):
        raise ValueError("PAPERDESK_PUBLIC_URL must be an HTTPS origin or local development URL")
    return GoogleLogin(client, secret, origin, db)


class GoogleLogin:
    def __init__(self, client, secret, origin, db):
        self.client, self.secret, self.origin, self.db = client, secret, origin, db
        self.secure = origin.startswith("https://")

    async def setup(self):
        async with await psycopg.AsyncConnection.connect(self.db) as conn:
            await conn.execute(SCHEMA)

    async def session(self, token):
        if not token:
            return None
        async with await psycopg.AsyncConnection.connect(self.db) as conn:
            result = await conn.execute(
                "SELECT profile,email FROM paperdesk_sessions WHERE token_hash=%s AND expires>now()",
                (digest(token),))
            return await result.fetchone()

    async def start(self, request: Request):
        if request.headers.get("host") != urlsplit(self.origin).netloc:
            raise HTTPException(400, "Open Paperdesk on its configured sign-in hostname.")
        state, verifier, nonce = (secrets.token_urlsafe(32) for _ in range(3))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        async with await psycopg.AsyncConnection.connect(self.db) as conn:
            await conn.execute("DELETE FROM paperdesk_logins WHERE expires<=now()")
            await conn.execute("DELETE FROM paperdesk_sessions WHERE expires<=now()")
            await conn.execute("INSERT INTO paperdesk_logins VALUES (%s,%s,%s,now()+interval '10 minutes')",
                               (digest(state), digest(verifier), nonce))
        query = urlencode(dict(client_id=self.client, redirect_uri=self.origin + CALLBACK,
                               response_type="code", scope="openid email", state=state, nonce=nonce,
                               code_challenge=challenge, code_challenge_method="S256", prompt="select_account"))
        response = RedirectResponse("https://accounts.google.com/o/oauth2/v2/auth?" + query, 303)
        response.set_cookie(FLOW, verifier, httponly=True, secure=self.secure, samesite="lax",
                            max_age=600, path=CALLBACK)
        return response

    async def verify(self, code, verifier, nonce):
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            token = await client.post("https://oauth2.googleapis.com/token", data={
                "client_id": self.client, "client_secret": self.secret, "code": code,
                "redirect_uri": self.origin + CALLBACK, "code_verifier": verifier,
                "grant_type": "authorization_code"})
            encoded = token.raise_for_status().json()["id_token"]
            kid = jwt.get_unverified_header(encoded)["kid"]
            keys = await client.get("https://www.googleapis.com/oauth2/v3/certs")
            key = jwt.PyJWKSet.from_dict(keys.raise_for_status().json())[kid]
        claims = jwt.decode(encoded, key, algorithms=["RS256"], audience=self.client,
                            issuer=["https://accounts.google.com", "accounts.google.com"],
                            options={"require": ["exp", "iat", "sub", "nonce", "email"]})
        if (claims["nonce"] != nonce or claims.get("azp", self.client) != self.client
                or claims.get("email_verified") is not True or not claims["sub"]):
            raise ValueError("Invalid Google identity")
        # A guest profile is SHA256(UTF-8 cookie). The binary prefix keeps the
        # account namespace disjoint even if someone knows a Google subject ID.
        profile = hashlib.sha256(b"\xffgoogle:" + claims["sub"].encode()).hexdigest()
        return profile, claims["email"]

    async def callback(self, request: Request):
        params = request.query_params
        verifier = request.cookies.get(FLOW)
        if not verifier or not params.get("state"):
            raise HTTPException(400, "Sign-in expired. Return to Paperdesk and try again.")
        async with await psycopg.AsyncConnection.connect(self.db) as conn:
            result = await conn.execute("""
                DELETE FROM paperdesk_logins WHERE state_hash=%s AND browser_hash=%s
                AND expires>now() RETURNING nonce""", (digest(params["state"]), digest(verifier)))
            row = await result.fetchone()
        if not row:
            raise HTTPException(400, "Invalid or expired sign-in. Return to Paperdesk and try again.")
        response = RedirectResponse("/?auth=failed", 303)
        response.delete_cookie(FLOW, path=CALLBACK, secure=self.secure, httponly=True, samesite="lax")
        if params.get("error") == "access_denied":
            response.headers["location"] = "/"
            return response
        try:
            profile, email = await self.verify(params["code"], verifier, row[0])
        except (httpx.HTTPError, jwt.PyJWTError, ValueError, KeyError, TypeError):
            return response
        token = secrets.token_urlsafe(32)
        async with await psycopg.AsyncConnection.connect(self.db) as conn:
            await conn.execute("DELETE FROM paperdesk_sessions WHERE token_hash=%s",
                               (digest(request.cookies.get(SESSION, "")),))
            await conn.execute("INSERT INTO paperdesk_sessions VALUES (%s,%s,%s,now()+interval '7 days')",
                               (digest(token), profile, email))
        response.set_cookie(SESSION, token, max_age=LIFETIME, httponly=True, secure=self.secure, samesite="lax")
        response.headers["location"] = "/?auth=signed-in"
        return response

    async def logout(self, request: Request):
        if request.headers.get("origin") != self.origin:
            raise HTTPException(403, "Invalid logout origin.")
        async with await psycopg.AsyncConnection.connect(self.db) as conn:
            await conn.execute("DELETE FROM paperdesk_sessions WHERE token_hash=%s",
                               (digest(request.cookies.get(SESSION, "")),))
        response = RedirectResponse("/?auth=signed-out", 303)
        response.delete_cookie(SESSION, secure=self.secure, httponly=True, samesite="lax")
        response.delete_cookie(FLOW, path=CALLBACK, secure=self.secure, httponly=True, samesite="lax")
        return response

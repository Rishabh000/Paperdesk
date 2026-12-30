# Deploy Paperdesk on Render and Neon

The [Blueprint](../render.yaml) requests a single **Free** web service in Virginia.
Render provides an HTTPS address ending in `.onrender.com`. This setup runs
independently of the Mac and Cloudflare. Use a new Neon Free project for
demo conversations only. Guest profiles depend on browser cookies.

## 1. Prepare the repository

Push the deployment files and application changes to the repository's main
branch. Confirm the Paperdesk checks pass. No local env files belong in Git.
The Docker build uses the checked-in frontend bundle, installs the Python
app and downloads a checksum-verified 8-bit MiniLM model. The private Google
ADK agent runs on loopback inside the container. Only FastAPI listens on
Render's public port. One worker coordinates approvals and active chats.

## 2. Create an empty Neon database

1. Open [Neon](https://console.neon.tech/) and create a **Free** project
   named `paperdesk-demo` on AWS US East (N. Virginia), PostgreSQL 17.
   Keep scale-to-zero enabled. Use the default database and owner role.
2. In SQL Editor, select the same database you will connect to and run
   `CREATE EXTENSION IF NOT EXISTS vector;`. The app sets up its own tables.
3. Click **Connect** and disable **Connection pooling**. Copy the complete
   direct PostgreSQL URL, including the TLS query string. The hostname
   should not contain `-pooler`. Keep the URL private. Never paste a shell
   command, quotes or the `DATABASE_URL=` prefix into Render's value field.

## 3. Deploy the Blueprint

1. In the [Render dashboard](https://dashboard.render.com/), use a Hobby
   workspace. Select **New → Blueprint**, connect GitHub, and grant access
   to the Paperdesk repository. Choose `main` and the root `render.yaml`.
2. Name the Blueprint `paperdesk`. Enter the Neon connection string for
   `DATABASE_URL` when prompted. Do not import your development .env.
3. Review the preview. It should have one Free web service and no Render
   database, disk or paid services. For a strict zero budget use a free
   workspace without a payment method and stay within both providers'
   quotas. Cancel if a charge is shown.
4. Select **Deploy Blueprint**. Watch the service logs until Live, then
   copy the assigned HTTPS URL. Future deployments wait for GitHub checks.
   If deployment is waiting, inspect the linked commit's checks in GitHub.
   By default the launcher uses simulated prices and the deterministic demo model,
   stores metadata-only traces in Neon, disables external tracing and sets
   both model budgets to zero. See [trace lookup](../README.md#tracing).

## Company research on Render

The default `PAPERDESK_MARKET_PROVIDER=paper` lists AAPL, MSFT, NVDA, AMZN
and GOOGL. The ticker tape and **Charts** panel load directly from
TradingView in the browser. Prices can be delayed depending on market and feed.
No TradingView account, API key or new Render service is needed. The browser
contacts TradingView when the tape loads. If you add a Content Security Policy,
allow `https://www.tradingview-widget.com` in `frame-src`. The widgets do not
supply data to chat, Gemini, evaluations or simulated orders.

In paper mode, chat quotes, daily changes and ranges are fixed practice values.
They have no connection to exchange prices. Orders use simulated cash and
require approval. Historical fixture conversations stay in your account.
Start a new chat to avoid mixing old and new symbols.

In Render **Environment**, set `SEC_USER_AGENT` to the app name, your name
and a working email address separated by spaces. The SEC receives this
contact header. Save and deploy. Check `/api/demo` for `research_mode: true`,
`edgar: true` and `public_quotes: false`. Ask “MSFT 10-K risks” and open the
filing link. In **Charts**, select MSFT and ask about 10-Q revenue.
The shortcut sends a research question to chat and can use Gemini quota.
Missing contact details or an unavailable filing produce an
error. No synthetic filing is substituted.

### Licensed Twelve Data deployments only

[Check usage rights](https://support.twelvedata.com/en/articles/18932660-how-you-can-use-the-data)
before enabling public quotes. Basic and individual plans are for internal
use. Confirm rights for the specific dataset, external display, storage
and any downstream processing (including Gemini and notes). A flag cannot
grant rights. Leave these settings unset on the free public demo.

For an authorized deployment set `PAPERDESK_MARKET_PROVIDER=twelvedata`,
`TWELVE_DATA_API_KEY` as a secret and `PAPERDESK_TWELVE_PUBLIC_LICENSE=1`
to acknowledge permission. The launcher rejects an incomplete setup.
Check `public_quotes: true` and try “Quote AAPL”. Snapshots may be delayed.
Failed requests block fills. Switching providers changes execution prices,
so resolve pending orders before switching and use separate demo accounts.

The single MCP process caches successful quotes for
`PAPERDESK_QUOTE_CACHE_SECONDS` (60 by default). Rolling request limits
`PAPERDESK_TWELVE_RPM` (8) and `PAPERDESK_TWELVE_RPD` (800) count upstream
attempts including errors. Cache hits are free. These are app limits,
not an account quota guarantee. Counters reset on process restart and
are not shared across instances or other applications using the key.
SEC access is separate and spaced at least 250 ms apart in this process.

## LangSmith on Render

1. In the Paperdesk web service, open **Environment** and add
   `LANGSMITH_API_KEY` as a secret. Keep it out of Git and the frontend.
   If `LANGSMITH_TRACING` already exists, set it to `true`.
2. The default project is `paperdesk-render`. Set `LANGSMITH_PROJECT` to
   override it. Set `LANGSMITH_ENDPOINT` or `LANGSMITH_WORKSPACE_ID` only
   if required by your workspace.
3. Save and deploy the updated launcher. Check for
   `LangSmith metadata export: configured` in the startup logs. This
   confirms configuration only. Send a test chat, copy the `X-Run-ID`
   response header from `/api/chat` in browser developer tools and find
   that run in the LangSmith project to verify delivery.

Only the web process receives the key. Paperdesk exports step names,
hashed identifiers, timing, usage and failure categories. Automatic SDK
tracing stays disabled. Set `LANGSMITH_TRACING=false` and redeploy to
stop export while retaining local traces.

## Gemini for guests and Google accounts

Deploy the updated image first. In Render's web service under Environment,
add these three settings, keeping DATABASE_URL and OAuth settings unchanged.

| Key | Value |
| --- | --- |
| PAPERDESK_PUBLIC_GEMINI | 1 |
| PAPERDESK_MODEL | google_genai:gemini-3.5-flash-lite |
| GOOGLE_API_KEY | Gemini API key stored only on the server |

Save and deploy. The sidebar and `/api/demo` should show the configured
model. Try a simulated AAPL quote as a guest and after signing in. Inspect
the trace for model usage. Each question may trigger several provider calls.
Do not use the offline smoke test while Gemini is enabled.

Both modes keep approval interrupts and separate paper
accounts. Google receives recent chat messages, summaries, relevant memories,
constraints and tool results. The agent has no access to OAuth credentials.
Use a dedicated Gemini project for the public service. Provider billing
depends on that project's plan. Check its quotas and prices before enabling.

| Optional Render limit | Default |
| --- | ---: |
| PAPERDESK_REQUEST_BUDGET_USD | 0.05 |
| PAPERDESK_DAILY_BUDGET_USD | 2 |
| PAPERDESK_MONTHLY_BUDGET_USD | 10 |
| PAPERDESK_PROFILE_RPD | 20 |
| PAPERDESK_GEMINI_RPM | 10 |
| PAPERDESK_GEMINI_RPD | 499 |

The PostgreSQL ledger uses estimated model charges, including outstanding
reservations. Daily and monthly spending and per-workspace attempt counts
reset on UTC boundaries. The shared Gemini daily count resets at Pacific
midnight. All limits apply to this database only. New guest cookies can
reset the workspace count, so keep the shared limits enabled. On budget
or quota exhaustion the graph uses the rules-based model through the same
approval gate. To disable public inference set PAPERDESK_PUBLIC_GEMINI to
0 and redeploy. No Gemini key is passed to the web process in that mode.

## 4. Verify the public URL

Open `/api/health` (expect `{"status":"ok"}`), `/results` and the root page.
Try “Quote AAPL”, save the note and request “Buy 2 AAPL”. Reload before
approving to check recovery. For an automated test, replace the URL below.
It creates a fresh guest profile, stores synthetic data and approves one
simulated purchase. It checks streaming, trace contents, profile isolation and approval status.

```sh
venv/bin/python docker/render_smoke.py https://YOUR-SERVICE.onrender.com
```

The agent emits tool events and streams the deterministic text in small
pieces over server-sent events. No Gemini inference is involved. Test
on the assigned Render URL before sharing. A local test cannot check
Render's proxy or Neon connectivity.

## Local resource check (optional)

```sh
docker compose -p paperdesk-render-check -f docker/render-test.yml up -d --build --wait
venv/bin/python docker/render_smoke.py http://127.0.0.1:18080
docker compose -p paperdesk-render-check -f docker/render-test.yml down
```

This check has a disposable database and a 512 MiB container memory limit.
It does not simulate the hosted CPU, architecture, network or cold start.
The small instance is intended for light portfolio traffic. Monitor memory,
compute, storage and outbound bandwidth. Render sleeps after 15 idle minutes.
Avoid keep-alive pings. Never enter real financial or personal data. To take
the demo offline, suspend the web service in Render. Neon retains its data.

[Render free limits](https://render.com/docs/free) ·
[Render Blueprints](https://render.com/docs/infrastructure-as-code) ·
[Neon limits](https://neon.com/pricing) ·
[Neon pgvector](https://neon.com/docs/extensions/pgvector)

## Optional Google sign-in with guest access

The demo opens as a guest. Signing in selects a separate Google workspace
with its own balance, chat history, approvals, notes and preferences.
Choose **Profile → Sign out** in the top right to return to this browser's guest workspace. No data is merged.
Sign in on another device and open Chat history to continue a saved chat.
A Google session lasts seven days. Logout revokes just the current session.

1. Select the project that owns the OAuth credentials in
   [Google Auth Platform](https://console.cloud.google.com/auth/overview).
   Under Branding, set Paperdesk as the app name and add a support email.
   For personal Google accounts use an External audience. In Testing, add
   your account to Test users. The app requests only openid and email.
2. Under Clients, choose the existing **Web application** client. Add this
   exact authorized redirect URI and save it (no trailing slash):

   ```text
   https://paperdesk-h2xx.onrender.com/api/auth/google/callback
   ```

   No JavaScript origin is required for this server-side redirect flow.
   Use your own HTTPS hostname if deploying a fork. For native local tests
   also register `http://127.0.0.1:8001/api/auth/google/callback`, set
   `PAPERDESK_PUBLIC_URL=http://127.0.0.1:8001` in .env with your credentials
   and PostgreSQL URL, then run the native server on port 8001 with
   `--no-access-log`. Keep the development server private.
3. Deploy the updated code. On the Render **web service**, go to Environment,
   then add `PAPERDESK_GOOGLE_CLIENT_ID` and `PAPERDESK_GOOGLE_CLIENT_SECRET`
   from that client. Retain DATABASE_URL. Save and deploy. The launcher
   takes the origin from RENDER_EXTERNAL_URL automatically. Only use
   PAPERDESK_PUBLIC_URL to override it for a different canonical hostname.
   Never import the full .env file or put credentials in Git or the frontend.
   No Gemini key, Neon console changes or additional service is needed.
4. Confirm `/api/demo` returns `"google":true`. Try a guest chat, sign in
   from the top-right header and check that the signed-in email appears. Save a
   different chat. Sign out and verify that the guest chat returns. Reopen
   the signed-in chat on another device. If Google reports redirect_uri_mismatch,
   compare the exact callback, including scheme, hostname, port and path.
5. When ready for other Google users, review the consent screen, privacy
   disclosures and Google's requirements before switching Audience to
   In production. Guest access remains available during testing.

Postgres stores a derived Google subject identifier, a session token hash
and the verified email for session display. Expired sessions are refused
and cleaned up at the next sign-in attempt. Google access and ID tokens are
discarded after verification. Sign-out does not delete the account's data.
Removing the OAuth variables disables login and leaves guest access available.

[Google OpenID Connect](https://developers.google.com/identity/openid-connect/openid-connect) ·
[Render environment variables](https://render.com/docs/configure-environment-variables)

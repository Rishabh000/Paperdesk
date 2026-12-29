# Deploy Paperdesk on Render and Neon

The [Blueprint](../render.yaml) requests a single **Free** web service in Virginia.
Render provides an HTTPS address ending in `.onrender.com`. This setup runs
independently of the Mac and Cloudflare. Use a new Neon Free project for
synthetic conversations only. Guest profiles depend on browser cookies.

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
   The launcher forces synthetic data and the deterministic demo model,
   stores metadata-only traces in Neon, disables external tracing and sets
   both model budgets to zero. See [trace lookup](../README.md#tracing).

## 4. Verify the public URL

Open `/api/health` (expect `{"status":"ok"}`), `/results` and the root page.
Try “NVLX risks”, save the note and request “Buy 2 NVLX”. Reload before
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

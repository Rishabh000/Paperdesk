# Paperdesk deployment

## Local Docker demo

From the repository root with Docker Compose v2 running, use

```bash
docker compose --profile demo up -d --build --wait
docker compose --profile demo ps
curl -fsS http://127.0.0.1:8000/api/health
```

Open [the local app](http://127.0.0.1:8000). Only the web app and the local
Postgres development port bind to loopback. The Google ADK service has no
host port. Its private card lives at
`http://notes:8080/a2a/notes/.well-known/agent-card.json`. The web server
sends A2A JSON-RPC `message/send` requests to the configured private URL.
The pinned ADK A2A executor is experimental. The ADK session and task objects
are transient. Filed notes, simulated balances, memory and LangGraph
checkpoints live in the Postgres volume.

The demo uses synthetic data and a rules-based chat model. There are no model
keys or external inference calls, giving a $0 model spend cap. Hosting still
costs money. The API allows 60 requests per source address per minute and 600
total per minute per worker, excluding health checks. The limiter resets on
restart. Run one web worker because the conversation lock is process-local.

Run `python docker/smoke.py` from a Python environment with httpx installed.
This writes synthetic test data under two fresh profiles on localhost port
8000. Stop the stack with `docker compose --profile demo down`. The named
volume survives. Avoid `down -v` unless you intend to discard the database.

## Public hosting on a single VM

These steps describe a future deployment. Keep local data and credentials off
the VM. Use a clean host, a domain you control, Docker Compose v2, and a
host-installed Caddy reverse proxy. This is a disposable demo for synthetic
research. Browser cookies provide profile separation, with no identity
verification, recovery or multi-device login. Do not collect private data.

1. Point the domain at the VM. Allow public TCP 80 and 443, restrict management
   access, and block external access to 5432, 8000 and 8080. Keep the Docker
   network private. The internal A2A endpoint trusts the web service.
2. Copy only the project sources, Dockerfiles and Compose configuration. Exclude
   the developer .env, virtual environments, local databases and evaluation
   output. On the fresh host create a private configuration file once, before
   Postgres initializes. The password must be URL-safe. Changing the variable
   later does not change an existing Postgres role's password.

   ```bash
   umask 077
   printf 'PAPERDESK_DB_PASSWORD=%s\nPAPERDESK_HTTPS=1\n' "$(openssl rand -hex 32)" > .env
   docker compose --profile demo up -d --build --wait
   docker compose --profile demo ps
   ```

3. Put this site block in the host Caddyfile, replacing the example domain.
   Validate and reload Caddy. Keep the backend bound to loopback.

   ```caddyfile
   demo.example.com {
       request_body {
           max_size 32KB
       }
       reverse_proxy 127.0.0.1:8000 {
           flush_interval -1
       }
   }
   ```

4. Set a per-client rate limit at the public edge. The app deliberately ignores
   forwarded headers, so clients behind one proxy share an application limit.
   Set VM resource limits and disk alerts. Restrict database credentials and
   access to the private network. Do not expose provider-backed development
   mode. The shared Postgres role and ephemeral ADK task store are intended
   for a small demo. For sustained traffic separate database permissions,
   add retention and bound task storage before increasing capacity.
5. Check `https://demo.example.com/api/health` and exercise the app through
   HTTPS in two independent browser profiles. Verify the disclaimer, seeded
   cash, saved research, restriction enforcement, approval and rejection.
   Confirm the second profile has no access to the first profile's notes.
   With secure cookies enabled, use HTTPS for the browser checks.
6. Back up the volume before upgrades. Keep the previous image tags or source
   revision for rollback. Redeploy with the same Compose project name and
   volume. To take the demo offline, disable the proxy site and run
   `docker compose --profile demo down`.

## Cloudflare Tunnel on the Docker host

This alternative keeps the origin on your computer. The computer, Docker
and the tunnel must stay running. Use a domain managed in Cloudflare and a
[named tunnel](https://developers.cloudflare.com/tunnel/). Quick Tunnels
do not support the server-sent events used for chat.

1. Use Docker Compose v2.24.4 or newer. Keep the private, ignored
   `.env.cloudflare` file separate from the development `.env`. On a new
   machine initialize it once in the project root.

   ```sh
   umask 077
   test -e .env.cloudflare || printf 'PAPERDESK_DB_PASSWORD=%s\nPAPERDESK_TUNNEL_TOKEN=\n' "$(openssl rand -hex 32)" > .env.cloudflare
   docker/public-demo prepare
   ```

2. Create a Cloudflare Tunnel named `paperdesk` in the Cloudflare dashboard.
   Select the Docker connector. Copy just its token into the existing
   `PAPERDESK_TUNNEL_TOKEN=` line without quotes. Keep the token private.
   Add a published application for an unused subdomain, with HTTP service
   `http://web:8000`. Only the web container joins the connector network.
   Leave the database and ADK services private. Enforce HTTPS at the edge,
   bypass caching for API requests and limit traffic to the demo hostname.
3. Run `docker/public-demo publish`, then `docker/public-demo status`.
   Check the public HTTPS paths `/api/health`, `/results` and `/`. Verify
   guest isolation, chat streaming and the paper approval flow before sharing.
   The demo uses synthetic quotes and a rules-based model. All clients
   behind the connector share the application rate limit.
4. To update, run `docker/public-demo prepare` again. To stop the stack
   and keep its data, run `docker/public-demo stop`. Remove the hostname
   route from Cloudflare if retiring the demo. The Compose project
   `paperdesk-public` has its own database volume and publishes no host ports.

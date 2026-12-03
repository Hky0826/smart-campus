# Self-Hosted Haraka SMTP Relay (`cloud/haraka`)

This directory contains the self-contained **Haraka** SMTP relay and durable outbound mail queue for Smart Campus Cloud (replacing RabbitMQ). Keeping the full Haraka configuration, plugin, and Dockerfile inside the repository allows deploying the entire stack to any cloud host via `docker-compose.prod.yml` or directly with Node.js.

## Delivery Modes (`HARAKA_DELIVERY_MODE`)

| Mode | Behavior | Best For |
| --- | --- | --- |
| `outbound` *(default)* | Queues durably on disk and delivers directly to recipient MX servers with automatic retries. | Cloud VPS with outbound port 25 open + SPF/DKIM/DMARC configured. |
| `forward` | Queues durably on disk and relays through an upstream SMTP smart-host (`HARAKA_UPSTREAM_HOST/PORT/USER/PASS`). | Cloud hosts where port 25 is blocked (AWS, GCP, Azure, DigitalOcean, etc.). |
| `sink` | Captures emails into `/app/queue/sink/*.eml` + `.json` without sending external mail. | Local development & staging verification. |

## Environment Variables

- `HARAKA_HOST` / `HARAKA_PORT`: Bind address and port (default `0.0.0.0:2525`).
- `HARAKA_HOSTNAME`: SMTP HELO/EHLO hostname (default `mail.smart-campus.local`).
- `HARAKA_DELIVERY_MODE`: `outbound`, `forward`, or `sink`.
- `HARAKA_RELAY_CLIENTS`: Comma-separated trusted CIDRs allowed to relay without auth (defaults to loopback + RFC1918 private networks).
- `HARAKA_AUTH_USER` / `HARAKA_AUTH_PASS`: Optional SMTP AUTH credentials (`auth/flat_file`). Set `HARAKA_REQUIRE_AUTH=true` to require auth even from trusted CIDRs.
- `HARAKA_UPSTREAM_HOST` / `HARAKA_UPSTREAM_PORT` / `HARAKA_UPSTREAM_USER` / `HARAKA_UPSTREAM_PASS` / `HARAKA_UPSTREAM_TLS`: Upstream smart-host settings used when `HARAKA_DELIVERY_MODE=forward`.

## Running Standalone (Without Docker)

```bash
cd cloud/haraka
npm install
npx haraka -c .
```

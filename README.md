# PulseWatch

Local-development API monitoring MVP. FastAPI stores monitors and check history in PostgreSQL; Celery Beat dispatches due checks through Redis to workers; Next.js displays results.

## Run
Install Docker with Compose, then run `docker compose up --build`. Open http://localhost:3000 or API docs at http://localhost:8000/docs. Add a public HTTP(S) endpoint. Checks are dispatched every 10 seconds, with a minimum per-monitor interval of 30 seconds. Uptime is the fraction of completed checks in the past 24 hours that returned HTTP 2xx after retries; latency is the final attempt's elapsed time until response headers or failure. No response bodies are stored. Stop with `docker compose down`.

## Probe timeouts and retries
Each check makes up to `1 + retries` probe attempts (default 2 attempts; monitor settings allow 0–2 retries), each validating the target before sending an HTTP GET. HTTPX uses a 5-second timeout for each network operation, not a five-second total deadline for the entire check. DNS validation is performed separately on every attempt. If an attempt fails, the probe waits one second before the next attempt; it stops immediately on HTTP 2xx or after exhausting the configured attempts. Non-2xx responses and request errors, including connection and read timeouts, are retried.

Only the final attempt's status, error and elapsed time are stored. A connection or read timeout before a response is received has a null status and an error such as `ConnectTimeout` or `ReadTimeout`. Earlier failures do not open an incident if a retry succeeds; an incident is opened on a failed check after all attempts fail, and resolved when a later check succeeds. Latency excludes earlier attempts and retry delays.

## Browsing monitor history
`GET /monitors/{mid}/checks` and `GET /monitors/{mid}/incidents` return arrays ordered by descending ID. Both accept `limit` (1–100, default 100) and an optional exclusive `before_id` cursor.

For example, request `/monitors/1/checks?limit=25`. If the last check has ID 73, request `/monitors/1/checks?limit=25&before_id=73` for the next page. Repeat with the last ID from each page until the array is empty. Newer checks won't shift the page boundary.

## Tests
From backend: `pip install -r requirements.txt` and `pytest -q`. Run `python -m pytest -q test_probe.py` from the backend directory for deterministic timeout/retry tests using HTTPX MockTransport (no real HTTP requests or retry sleeps). Incident integration tests also verify that retry outcomes control persisted check history and incident transitions. CI exercises PostgreSQL and builds the frontend.

## Limitations / next steps
Local trusted-user demo only: no authentication, alert delivery, retention policy, or production egress isolation. DNS prevalidation is not sufficient against DNS rebinding; enforce network-level egress restrictions before exposing to untrusted users. Scheduler enqueue and database update are not atomic; use an outbox and idempotent check IDs for durable delivery. Concurrent deletion and checks may race. No lockfiles yet. Do not deploy publicly as-is.

## Database migrations
Revision `0003_query_indexes` indexes `monitors.next_check` for scheduling due checks and replaces the single-column history indexes with `(monitor_id, id)` indexes for cursor pagination (particularly PostgreSQL). The new indexes still support monitor-only lookups, and the unique active-incident index remains unchanged. The migration adds or replaces indexes only, without deleting any monitoring data. Index creation can block writes on large tables; plan a maintenance window for existing large databases. These are query access-path improvements, not a measured throughput guarantee.

Revision `0002_incidents` adds outage history without changing existing monitors or checks. It does not backfill incidents from past checks. Downgrading to `0001_initial` removes incident history only.

The API runs `alembic upgrade head` before starting. New databases are initialized automatically. For an existing pre-Alembic database, stop the application services, back up the database, and verify that its tables and index match revision `0001_initial` before running `docker compose run --rm api alembic stamp 0001_initial`. Then restart with `docker compose up --build`. Do not stamp an empty or mismatched database. For local development outside Docker, run `alembic upgrade head` from `backend` with the same `DATABASE_URL` as the application. Generate future revisions with `alembic revision -m "description"` and review them before applying. Downgrading the initial revision deletes monitoring data.

# Chronos deployment

Production uses the existing Docker Compose API/worker/Caddy architecture with a **managed Redis service**. Caddy obtains and renews an HTTPS certificate for the configured domain. The API is not published directly to the internet; only ports 80 and 443 are exposed. A local/self-hosted Redis service is available for development and staging through a Compose profile; it is not the recommended production data store.

## Render Free staging topology

The root [render.yaml](../render.yaml) defines one Render Free Docker web service. It runs the API and the existing RQ worker under [the supervisor](../backend/app/supervisor.py), uses Render's `PORT`, and checks the existing `/health` endpoint. The shell startup command uses `exec` so the supervisor receives container signals directly. Both child processes inherit the same Upstash `REDIS_URL`; the worker uses the shared `chronos-analysis` queue. Production settings still require Redis TLS (`rediss://`) and exact extension origins. The Blueprint does not define a Render Key Value service, a separate worker, or any paid service.

See the [free Render/Upstash staging guide](free-deployment.md) for the resource limits, secret setup, owner-supplied values, extension build, provider limitations, and validation procedure. The Blueprint uses `sync: false` for `REDIS_URL` and `ALLOWED_ORIGINS`; provide them securely in Render rather than committing values.

Uvicorn's forwarded-header trust configuration is not broadened by this Blueprint. Verify Render's current client-IP mechanism and trusted proxy boundary before relying on per-client rate limits; do not set `--forwarded-allow-ips=*` or trust spoofable forwarded headers. The Blueprint's low queue and concurrency caps are intended for staging, not a substitute for this verification.

## Compose requirements

- A Linux host with Docker Engine and the Docker Compose plugin.
- A DNS name whose A/AAAA records point to the host.
- Inbound TCP ports 80 and 443 available for Caddy and certificate issuance.
- The final Chrome extension ID, so the API can allow exactly that `chrome-extension://` origin.

## Deploy

1. Copy `.env.example` to `.env`. Set `ENVIRONMENT=production`, `CHRONOS_DOMAIN`, and `REDIS_URL` to the managed provider's TLS endpoint (`rediss://...`). Configure that provider for persistence, automatic failover/availability, TLS certificate validation, and a no-eviction memory policy. Replace `ALLOWED_ORIGINS` with the exact published extension origin, `chrome-extension://<32-lowercase-extension-id>`. Do not use `*`; URL-encode reserved characters in Redis credentials.
2. Start the stack from the project root:

   ```sh
   docker compose --env-file .env config --quiet
   docker compose up --build -d
   docker compose ps
   docker compose logs -f api worker caddy
   ```

3. Verify `https://<CHRONOS_DOMAIN>/health` returns the Chronos API health response and `/ready` returns `{"status":"ready",...}` after the RQ worker starts.
4. Build the production extension using the exact public API URL:

   ```sh
   cd extension
   CHRONOS_ENVIRONMENT=production CHRONOS_API_BASE=https://<CHRONOS_DOMAIN> npm run build
   ```

   The packaged extension is in `extension/dist`. Its host permission is restricted to that API's origin. Load that directory in Chrome for a pre-release smoke test, then publish the same build.

On Windows PowerShell, set the build variables before running the build:

```powershell
$env:CHRONOS_ENVIRONMENT = "production"
$env:CHRONOS_API_BASE = "https://<CHRONOS_DOMAIN>"
npm run build
```

If the extension ID changes, update `ALLOWED_ORIGINS`, restart the API, and rebuild/retest the extension. Keep `.env` out of source control. The API and worker share the same production settings and Redis endpoint.

## Configuration and resource bounds

Compose fails configuration when `REDIS_URL`, `ALLOWED_ORIGINS`, or `CHRONOS_DOMAIN` is missing. In production, the backend additionally requires a TLS Redis URL (`rediss://`) and one or more exact Chrome extension origins. Never put real credentials in `.env.example`; keep `.env` outside version control and configure production values through the hosting platform's secret/environment manager.

| Variable | Default | Purpose |
| --- | --- | --- |
| `ENVIRONMENT` | `production` in Compose | Enforces production settings. |
| `REDIS_URL` | Required by Compose | Managed TLS Redis URL in production; `redis://redis:6379/0` only for the self-hosted Redis profile. |
| `ALLOWED_ORIGINS` | Required by Compose | Exact Chrome extension origin(s); not authentication. |
| `CHRONOS_DOMAIN` | Required by Compose | DNS name used by Caddy for HTTPS. |
| `MAX_REPOSITORY_SIZE_MB` | `500` | Git pack-data threshold, not an aggregate disk quota. |
| `MAX_ANALYSIS_SECONDS` | `900` | RQ job timeout; clone command itself is capped at 180 seconds or this lower value. |
| `MAX_QUEUE_LENGTH` | `20` | Admission bound for queued RQ jobs. |
| `MAX_CONCURRENT_JOBS_PER_IP` | `2` | Active-job bound per observed client address. |
| `RATE_LIMIT_PER_IP` / `RATE_LIMIT_WINDOW_SECONDS` | `10` / `60` | Request limit for each rate-limited API action. |
| `MAX_RESPONSE_BYTES` | `10485760` | Maximum serialized analysis result size. |
| `CACHE_TTL_SECONDS` / `JOB_TTL_SECONDS` | `3600` / `21600` | Analysis cache and job/result retention. Job TTL must cover configured queue and analysis bounds. |

Compose configures memory and CPU ceilings per service: Redis 768 MiB/0.5 CPU, API 1 GiB/0.5 CPU, worker 2 GiB/2 CPUs, and Caddy 256 MiB/0.25 CPU. These are deployment starting points, not capacity guarantees; test and tune them on the target host. API and worker use the same anchored environment settings so queue, timeout, and Redis behavior remain consistent.

On Windows PowerShell, validate and start Compose from the project root with:

```powershell
docker compose --env-file .env config --quiet
docker compose --env-file .env up --build -d
docker compose --env-file .env ps
docker compose --env-file .env logs -f api worker caddy
```

## Production operations

- Set up host firewall rules, OS security updates, disk monitoring, and an external uptime alert for `/ready`.
- Back up Caddy's `/data` volume if preserving ACME certificates is desired. Production Redis persistence/failover is provided by the configured managed service; verify the provider's RPO, backup/restore procedure, maintenance, and failover behavior before launch.
- Cache, job metadata/results, rate counters, active claims, and RQ queue/job records all reside in Redis. TTLs delete logical keys, but provider backups/AOF may retain historical bytes according to provider retention. A Redis restart with persistence can restore queued metadata; interrupted running jobs are not promised to replay exactly once. RQ scheduler recovery marks abandoned jobs failed, and users may submit them again.
- Redis connections use configurable connect/socket timeouts (defaults 3s/10s), a 30-second health check, and up to three exponential-backoff retries for connection failures. Redis outages produce API 503 responses; the worker/container supervisor restarts failed workers. This does not make the job pipeline exactly-once.
- For development/staging with self-hosted persistent Redis, set `ENVIRONMENT=development` and `REDIS_URL=redis://redis:6379/0` in `.env`, then run `docker compose --env-file .env --profile self-hosted-redis up --build -d`. This profile stores AOF/RDB data in the `redis-data` volume and binds Redis only to loopback. Do not treat this single-node Redis setup as production HA.
- Set limits for expected host capacity before accepting public traffic. Redis serializes queue admission so concurrent requests cannot exceed `MAX_QUEUE_LENGTH`; contention or saturation returns 503. Per-IP rate/concurrency limits return 429.
- The Compose network uses `172.30.0.0/24` and assigns Caddy `172.30.0.2`; verify that subnet does not overlap another host/Docker network before deploying. Uvicorn trusts forwarded client addresses only from this Caddy address; do not broaden `--forwarded-allow-ips` or expose the API port directly.
- Rate limiting is IP-based, not account-based. NAT/shared networks can cause unrelated users to share limits; users can also evade limits by changing network. If another proxy/load balancer is placed before Caddy, configure and trust only its known addresses and ensure it sanitizes forwarded headers. CORS is not authentication.
- Analysis job IDs are UUIDv4 capability identifiers (122 random bits) and are the only access reference because the API is anonymous. A party that obtains an ID can read that job's public-repository analysis; IDs are not credentials for private data. Restrict access to Caddy/API logs, which may contain job IDs and repository paths.
- Jobs queued beyond the configured maximum queue-wait bound are failed and their active claims released when polled. Missing RQ jobs and terminal RQ states without a stored result are also failed and released. RQ's scheduler detects abandoned started jobs; no automatic retry/exactly-once recovery is promised.
- `JOB_TTL_SECONDS` must be at least `MAX_QUEUE_LENGTH * MAX_ANALYSIS_SECONDS + MAX_ANALYSIS_SECONDS + 60`. The default 21,600 seconds covers the default queue/analysis bounds. Startup rejects shorter values to avoid expiring active job metadata and claims before dequeue/finish.
- The worker cleans its dedicated clone-temp directory on startup after a prior crash. Normal failures clean clones through `TemporaryDirectory`; a forced kill may leave a clone until that worker container restarts.
- `MAX_REPOSITORY_SIZE_MB` enforces a Git pack-file byte threshold during cloning and again after Git exits. It is not a total or aggregate temporary-disk quota. Loose objects, Git metadata, diagnostics, multiple worker replicas, and other data may use additional storage. Monitor free space and arrange a dedicated disk/volume quota externally if a hard ceiling is required; Compose does not provide a portable worker disk-quota setting.
- Use a process supervisor / deployment platform to restart failed containers and monitor API, worker, Redis, and Caddy logs. Logs include request paths and job/repository identifiers; Caddy access logs may include client network addresses.
- The API accepts only public GitHub owner/repository identifiers, constructs GitHub HTTPS clone URLs itself, and does not execute repository content. Avoid adding arbitrary URL or private-repository support without a separate security review.
- `/health` is liveness only. `/ready` checks Redis and a registered RQ worker.

## Local API and worker

For development, start a local Redis instance and run the API and worker separately:

```powershell
# Terminal 1: start persistent, loopback-only Redis
docker run --rm --name chronos-redis -p 127.0.0.1:6379:6379 -v chronos-redis-data:/data redis:7-alpine redis-server --appendonly yes --appendfsync everysec --save 60 1000

# Terminal 2: from backend, with its virtual environment active
$env:ENVIRONMENT = "development"
$env:REDIS_URL = "redis://127.0.0.1:6379/0"
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

# Terminal 3: from backend, with its virtual environment active
$env:ENVIRONMENT = "development"
$env:REDIS_URL = "redis://127.0.0.1:6379/0"
python -m app.worker
```

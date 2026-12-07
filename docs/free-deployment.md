# Free staging deployment: Render and Upstash

This guide describes a **hobby/staging** topology, not a production-ready deployment. One Render Free Docker web service runs the FastAPI API and the existing RQ worker under a small supervisor. Both use a separate Upstash Free Redis database through its native Redis-over-TLS (`rediss://`) endpoint. The supervisor is for reliable process lifecycle only; it does not add capacity or make jobs exactly-once.

The project does not contain owner-specific accounts, domains, extension IDs, or credentials. Values in angle brackets below are owner-supplied placeholders. Do not commit populated secrets or replace placeholders with invented values.

## Environment variables

The Blueprint configures the following values. Render supplies `PORT`; do not hardcode it.

| Variable | Value/source | Notes |
| --- | --- | --- |
| `ENVIRONMENT` | `production` | Keeps production validation enabled. |
| `REDIS_URL` | Render secret; owner copies the Upstash native TLS URL | Must begin with `rediss://`; never commit it. |
| `ALLOWED_ORIGINS` | Render value; owner supplies the exact extension origin | `chrome-extension://<32-character-extension-id>`; never `*`. |
| `PORT` | Render-injected | Supervisor binds Uvicorn to `0.0.0.0:$PORT`. |
| `CACHE_TTL_SECONDS` / `JOB_TTL_SECONDS` | `3600` / `21600` | Result cache and job metadata retention. |
| `REDIS_CONNECT_TIMEOUT_SECONDS` / `REDIS_SOCKET_TIMEOUT_SECONDS` | `3` / `10` | Redis client timeouts; RQ raises its own blocking socket timeout as needed. |
| `REDIS_RETRY_ATTEMPTS` | `3` | Existing Redis connection retry count. |
| `MAX_REPOSITORY_SIZE_MB` / `MAX_ANALYSIS_SECONDS` | `25` / `240` | Conservative staging limits; see resource notes below. |
| `MAX_QUEUE_LENGTH` / `MAX_CONCURRENT_JOBS_PER_IP` | `1` / `1` | Existing admission limits for the small service. |
| `RATE_LIMIT_PER_IP` / `RATE_LIMIT_WINDOW_SECONDS` | `10` / `60` | Existing request rate limit. |
| `MAX_RESPONSE_BYTES` | `4000000` | Keeps stored results below Upstash's maximum request size. |
| `CHRONOS_RQ_WORKER_TTL_SECONDS` | `250` | Sets RQ's idle dequeue timeout to 235 seconds. |
| `LOG_LEVEL` | `INFO` | Application and supervisor logging. |

## What this deployment provides

`render.yaml` defines one `chronos-api` web service:

| Setting | Value |
| --- | --- |
| Service type/runtime | Web service using Docker |
| Dockerfile/context | `backend/Dockerfile` / repository root |
| Region | Singapore |
| Plan | Render Free |
| Startup | `/bin/sh -c 'exec python -m app.supervisor'` |
| HTTP binding | Uvicorn on `0.0.0.0:$PORT` |
| Health check | Existing `/health` liveness endpoint |
| Shutdown window | 300 seconds |
| Redis | Owner-provided Upstash native TLS URL |
| Auto deploy | Off |

Render Free currently provides 0.1 CPU and 512 MB memory, spins an idle web service down after about 15 minutes without inbound traffic, and gives a cold start of roughly a minute. Render grants 750 free instance hours per workspace per calendar month; all free services in the workspace share this allowance. Free service restarts and spin-down discard container filesystem changes. The service has no persistent disk. Review [Render's current Free plan limits](https://render.com/docs/free) before provisioning; availability and allowances can change.

## Important 512 MB constraints

Chronos currently caps dependency extraction at 1,500 source files, 512 KiB per file, 24 MiB of source contents, and 12,000 graph edges. Repository intelligence scans up to 5,000 commits by default and bounds history processing to 100,000 change entries. These are work bounds, not a RAM ceiling: parsing, Git data, result serialization, the API, RQ parent, RQ scheduler, and a forked job process can all consume memory. The API remains active while the worker analyzes a repository.

The Blueprint uses intentionally restrictive staging settings:

| Variable | Blueprint value | Effect |
| --- | ---: | --- |
| `MAX_REPOSITORY_SIZE_MB` | `25` | Rejects clones whose Git pack data exceeds this threshold. It does **not** cap unpacked disk use or RAM. |
| `MAX_ANALYSIS_SECONDS` | `240` | Bounds an RQ analysis job; analysis that needs longer can fail. |
| `MAX_QUEUE_LENGTH` | `1` | At most one waiting job is admitted; one additional job may be active in the single worker. |
| `MAX_CONCURRENT_JOBS_PER_IP` | `1` | Restricts concurrent claims for each observed client address. Proxy/client-IP handling is not customized by this Blueprint. |
| `MAX_RESPONSE_BYTES` | `4000000` | Keeps serialized results below Upstash's documented 10 MB maximum request size with room for Redis command/script overhead. |
| `CHRONOS_RQ_WORKER_TTL_SECONDS` | `250` | Makes RQ's blocking dequeue timeout 235 seconds, leaving time inside Render's shutdown window to stop an idle worker cleanly. |

These configuration values can reject work the normal deployment accepts. They are conservative starting points, not proof that every accepted repository fits in 512 MB. The Render Free CPU allocation is also very small. Do not increase limits or concurrency without measuring memory and command usage on the target service. If a workload exceeds memory, Render can restart the container and interrupt the job.

## Create Upstash Redis

1. Create an Upstash account and a **Redis** database on its Free plan. Select a regional database, choosing Singapore if it is offered for the account; otherwise use the closest available region. Do not create a Global database for this single service.
2. In the database's **Connect** menu, copy its native Redis/TCP TLS connection URL. It must start with `rediss://`. Do not use the REST URL/token; RQ needs Redis TCP commands such as blocking list operations, Pub/Sub, and Lua scripts.
3. Keep the URL private. Do not paste it into source code, documentation, a shell command, issue, or log. The complete URL, including its password, will be entered only into Render's secret field.
4. Keep the database on the Free plan and review its usage dashboard. Upstash currently documents 250 MB storage, 500,000 commands/month, 10 GB monthly bandwidth, and a 10 MB maximum request size for Free Redis. Lua script usage is counted as the `EVAL` plus commands called inside the script, so Chronos' rate limits and job-state scripts consume more than one command per operation. Exceeding the command quota causes Redis commands to fail; it does not make the application degrade gracefully. See [Upstash pricing and billing](https://upstash.com/docs/redis/overall/billing) for current limits and overage behavior.
5. Keep the Upstash database on Free and do not enable a paid plan. A strict $0 total also depends on the billing settings of the owner's Render and Upstash accounts; the Blueprint cannot impose an account-level spending cap. Review account usage and billing before proceeding.

`redis-py`'s `Redis.from_url()` accepts `rediss://` and configures a TLS connection. Chronos' production settings reject `redis://` and require `rediss://`; do not turn off certificate or hostname verification. A real Upstash connection cannot be verified without an owner-created database and secret.

## Configure Render

1. Create/sign in to Render and connect the owner-controlled GitHub repository. Review the root `render.yaml` before creating anything. The Blueprint contains no paid services and disables automatic deploys.
2. Create the Blueprint from the repository. It defines only the `chronos-api` Free Web Service in Singapore; the API and worker run in the same container and inherit the same `REDIS_URL` and queue configuration.
3. When Render prompts for Blueprint variables, provide:
   - `REDIS_URL`: the exact Upstash native TLS URL copied from its Connect menu. Store it as a secret in the Render Dashboard. Never commit it to GitHub.
   - `ALLOWED_ORIGINS`: the exact `chrome-extension://<32-character-extension-id>` origin supplied by the extension owner. Do not use `*`. If the final extension ID is not yet available, wait to start the service or supply the owner-selected stable ID; do not guess one.
4. Confirm the service plan is Free and the region is Singapore (or another owner-selected available region if Singapore is unavailable). Confirm that there is exactly one web service and no Render Key Value or background worker resource.
5. Deploy manually only after the environment values are configured. The `/health` endpoint is liveness; use `/ready` to verify both Redis connectivity and a registered RQ worker. The Blueprint does not create Upstash or deploy on its own.

The Blueprint declares `REDIS_URL` and `ALLOWED_ORIGINS` with `sync: false`; these values are supplied in Render rather than stored in YAML. The API and worker are child processes of one service and receive the same environment without separately configured overrides.

## Build the extension for the hosted API

Use the HTTPS URL Render assigns to the service, not a guessed domain. On Windows PowerShell:

```powershell
Set-Location .\extension
$env:CHRONOS_ENVIRONMENT = "production"
$env:CHRONOS_API_BASE = "https://<render-service>.onrender.com"
npm run build
npm test
```

Replace `<render-service>` with the actual Render-assigned hostname. The production build writes to `extension/dist`, uses that API base URL, and restricts the manifest host permission to the API's exact origin. The local development build remains unchanged and defaults to `http://127.0.0.1:8000`.

The published extension's exact ID must match `ALLOWED_ORIGINS`. Test the packaged extension against `/health`, `/ready`, and a small public repository before sharing it. A sleeping Render service can make the first request wait for its cold start; do not interpret a cold start as an API response-validation failure.

## Processes and shutdown behavior

`app.supervisor` starts Uvicorn and `app.worker` as separate child processes. It checks both continuously. If either exits—including an apparently successful unexpected exit—the supervisor logs the process name and exit code, terminates the peer, and exits nonzero so Render can report/restart the failed service.

On `SIGTERM` or `SIGINT`, it stops the API first (10-second graceful limit), then sends `SIGTERM` to the RQ worker. RQ's warm shutdown lets an active job finish; the staging RQ timeout is 240 seconds, its idle dequeue timeout is 235 seconds, and Render's configured shutdown window is 300 seconds. A timeout is logged and escalated to a process-tree kill. No supervisor can prevent interruption from a platform hard kill, machine failure, memory exhaustion, or Redis outage. RQ's scheduler remains enabled as in the existing worker. Interrupted jobs are not guaranteed to replay exactly once; users may need to submit them again.

The existing Compose development workflow is unaffected: it still runs the API and worker as separate services using its current commands and resource ceilings. The Render command selects the new supervisor only for this single-service deployment.

## Free-tier and operational limitations

- **Sleeping/cold starts:** Render Free web services sleep after about 15 minutes without inbound requests and take roughly a minute to wake. The worker is unavailable while the service sleeps. The first request/job after idle can be delayed.
- **Restarts and local files:** Free instances can restart, and their filesystem is ephemeral. Temporary clones are stored in the container's temporary directory and are not durable. Do not store user data or queue state on disk; Redis is external.
- **Memory/CPU:** The combined API, RQ worker, scheduler and analysis process share 512 MB and 0.1 CPU. The repository and response limits above reduce exposure but do not prove a hard memory bound. One active worker avoids parallel heavy jobs, not API/analysis overlap.
- **Queue and job recovery:** The single worker can process one job at a time. One waiting job may be queued; excess requests are rejected by existing admission controls. A process or machine restart can interrupt an active clone or analysis; do not promise exactly-once processing.
- **Redis limits:** Free Redis has finite storage, command, bandwidth, and request-size limits. Monitor actual usage, particularly script command counts and large analysis results. A quota error makes Redis operations fail and can cause the API or worker to become unavailable.
- **Regional networking:** Render is set to Singapore. Choose an Upstash region as close as its current Free database creation options allow. The native Upstash TLS endpoint is reached over the network using its secret URL; do not publish or log it. Do not configure guessed IP allowlist ranges.
- **Zero-dollar caveat:** The service plan is Free, but this repository cannot guarantee the total price of an account. Free allowances, billing behavior, and plan availability can change; verify both provider dashboards and keep paid upgrades disabled.
- **No production claim:** Render documents Free instances for hobby/testing use and not production applications. This topology has no always-on guarantee, HA, durable worker process, independent worker scaling, or capacity guarantee.

## Local validation commands

From the repository root, run the backend suite with the project's Windows virtual environment:

```powershell
Set-Location .\backend
.\.venv\Scripts\python.exe -m pytest -q
Set-Location ..\extension
npm test
```

Before any owner-approved Render setup, parse `render.yaml` as YAML and verify the single `web`/`docker`/`free` service, `sync: false` secret, HTTPS extension origin, `/health` path, and supervisor command. Render CLI validation, Docker image builds, and live Upstash/RQ integration require those tools/services and are separate from these local tests.

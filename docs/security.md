# Chronos security overview

This document describes the security boundaries in the current implementation. It is not a guarantee of absolute security or a substitute for reviewing the selected production provider and deployment.

## Scope and trust boundaries

- Chronos accepts public GitHub repositories only. There are no user accounts, private-repository credentials, payments, or personal GitHub tokens.
- Users and repository contents are untrusted. The API accepts owner/repository identifiers, constructs a GitHub HTTPS URL itself, and rejects arbitrary hosts, URLs, credentials, query strings, and fragments.
- Git is configured to allow HTTPS only for the clone and remote revision lookup. HTTP redirects are disabled and submodule recursion is disabled. The analyzer reads Git metadata and source bytes; it does not run repository scripts, binaries, package managers, build tools, or installation hooks.
- The production extension build requires an HTTPS API base and replaces the development localhost host permission with the exact configured API origin.
- Redis is an internal API/worker dependency. Compose publishes only Caddy's HTTP/HTTPS ports; API and worker ports are not published. The optional self-hosted Redis profile binds the host port to loopback.
- Uvicorn trusts forwarded client addresses only from Caddy's configured Compose address. Production CORS permits only exact configured Chrome extension origins; development/test additionally accepts Chrome extension IDs matching the configured pattern. CORS is not authentication.

## Implemented controls

- GitHub identifier/URL validation and server-side clone URL construction.
- Git clone timeout, pack-size threshold checked during and after clone, no submodule recursion, and temporary-directory cleanup on normal success/error paths.
- Bounded analysis: history/commit limits, tracked-entry and source-file limits, per-file and aggregate source-byte limits, dependency graph/edge/evidence limits, and serialized response-size checks.
- Redis queue admission lock, per-IP rate/concurrency limits, revision-aware cache keys, UUIDv4 job references, finite job/cache TTLs, stale/missing RQ job detection, and enqueue-outcome reconciliation when an enqueue acknowledgment is lost.
- Compose memory and CPU ceilings for Redis, API, worker, and Caddy.
- Extension validation of job UUIDv4, allowed job states, expected repository identity, and required result structure. Dynamic repository data is rendered through text nodes; links are derived from the validated GitHub tab URL.

## Anonymous job IDs

Job IDs are bearer references. Anyone who obtains a valid ID can read its status and result until the record expires. Treat IDs and logs containing them as operationally sensitive. A job ID does not grant access to private repository data; private repositories are not supported.

## Known limitations and operational responsibilities

- `MAX_REPOSITORY_SIZE_MB` limits Git pack-file bytes only. It is not a total or aggregate temporary-disk quota. Multiple workers, diagnostics, Git metadata, or other temporary files can consume more host storage; monitor free space and apply a platform-specific disk quota if a hard bound is required.
- The enqueue lock and separate Redis metadata, client/repository claims, and RQ queue operations do not form one transaction. If an enqueue acknowledgment is lost, the API preserves metadata/claims when it can confirm or cannot rule out acceptance; a retry can deduplicate to that job. This is not exactly-once processing. Status polling, TTLs, and retrying an analysis provide recovery paths.
- Hard worker termination may leave temporary files until that worker container restarts and startup cleanup runs. Do not mount persistent storage at the clone temporary directory.
- IP-based controls can be shared by users behind NAT or evaded by changing networks. Keep the API private behind Caddy; if adding another proxy, configure and trust only its known addresses and sanitize forwarded headers.
- Redis persistence and provider backups may retain expired key data according to provider policy. Configure retention, access control, and recovery with the selected provider.
- Git and runtime dependencies process untrusted metadata and source. Keep dependencies and worker images patched, isolate workers, and tune resource limits against the target host.

## Owner-supplied items before release

- Production API domain, hosting provider/account, and managed Redis service/credentials configured through a secure environment manager.
- Published Chrome extension ID, published HTTPS privacy-policy URL, monitored support/privacy contact, and responsible-disclosure contact.
- Deployment-specific storage quota/monitoring, Redis backup/restore and retention policy, log retention/access controls, and incident-response process.

**Responsible disclosure contact:** [Monitored security contact supplied by the owner before publication. Do not send secrets or access tokens.]

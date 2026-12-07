from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
import os
import re
import subprocess
import uuid

from redis import Redis
from redis.backoff import ExponentialBackoff
from redis.retry import Retry
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from rq import Queue

from app.settings import settings

logger = logging.getLogger(__name__)
QUEUE_NAME = "chronos-analysis"
ANALYZER_VERSION = "1"
JOB_PREFIX = "chronos:job:"
CACHE_PREFIX = "chronos:cache:"
ACTIVE_REPOSITORY_PREFIX = "chronos:active-repository:"
ACTIVE_CLIENT_PREFIX = "chronos:active-client:"
QUEUE_ENQUEUE_LOCK_KEY = "chronos:queue-enqueue-lock"
QUEUE_ENQUEUE_LOCK_TTL_SECONDS = 30

_RATE_LIMIT_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return {count, redis.call('TTL', KEYS[1])}
"""

_CLAIM_CLIENT_SCRIPT = """
local count = redis.call('SCARD', KEYS[1])
if count >= tonumber(ARGV[1]) then return 0 end
redis.call('SADD', KEYS[1], ARGV[2])
redis.call('EXPIRE', KEYS[1], ARGV[3])
return 1
"""

_TRANSITION_SCRIPT = """
local current = redis.call('HGET', KEYS[1], 'status')
if not current then return 0 end
local next = ARGV[1]
local allowed =
  (current == 'queued' and (next == 'cloning' or next == 'completed' or next == 'failed' or next == 'cancelled')) or
  (current == 'cloning' and (next == 'analyzing' or next == 'failed' or next == 'cancelled')) or
  (current == 'analyzing' and (next == 'completed' or next == 'failed' or next == 'cancelled'))
if not allowed then return 0 end
redis.call('HSET', KEYS[1], 'status', next, 'updated_at', ARGV[2])
if ARGV[3] ~= '' then redis.call('HSET', KEYS[1], 'message', ARGV[3]) end
if ARGV[4] ~= '' then redis.call('HSET', KEYS[1], 'error', ARGV[4]) end
if ARGV[5] ~= '' then redis.call('HSET', KEYS[1], 'result', ARGV[5]) end
redis.call('EXPIRE', KEYS[1], ARGV[6])
return 1
"""

_DELETE_IF_VALUE_SCRIPT = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""


def redis_connection() -> Redis:
    return Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        **_redis_connection_options(),
    )


def rq_redis_connection() -> Redis:
    return Redis.from_url(settings.redis_url, **_redis_connection_options())


def _redis_connection_options() -> dict:
    return {
        "socket_connect_timeout": settings.redis_connect_timeout_seconds,
        "socket_timeout": settings.redis_socket_timeout_seconds,
        "health_check_interval": 30,
        "retry": Retry(
            ExponentialBackoff(cap=1, base=0.1),
            retries=settings.redis_retry_attempts,
            supported_errors=(RedisConnectionError,),
        ),
    }


def job_key(job_id: str) -> str:
    return f"{JOB_PREFIX}{job_id}"


def _active_repository_key(owner: str, repository: str, revision: str) -> str:
    identity = f"{owner.casefold()}/{repository.casefold()}@{revision}"
    return f"{ACTIVE_REPOSITORY_PREFIX}{hashlib.sha256(identity.encode()).hexdigest()}"


def _cache_key(owner: str, repository: str, revision: str) -> str:
    identity = f"{owner.casefold()}/{repository.casefold()}@{revision}:{ANALYZER_VERSION}"
    return f"{CACHE_PREFIX}{hashlib.sha256(identity.encode()).hexdigest()}"


def rate_limit(connection: Redis, client_ip: str, action: str) -> tuple[bool, int]:
    key = f"chronos:rate:{action}:{hashlib.sha256(client_ip.encode()).hexdigest()}"
    count, ttl = connection.eval(
        _RATE_LIMIT_SCRIPT, 1, key, settings.rate_limit_window_seconds
    )
    return int(count) <= settings.rate_limit_per_ip, max(1, int(ttl))


def resolve_remote_revision(owner: str, repository: str) -> str | None:
    from app.services.github_analyzer import normalize_github_repository

    url = normalize_github_repository(owner, repository)
    environment = {
        **os.environ,
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": "http.followRedirects",
        "GIT_CONFIG_VALUE_0": "false",
        "GIT_CONFIG_KEY_1": "protocol.https.allow",
        "GIT_CONFIG_VALUE_1": "always",
    }
    try:
        result = subprocess.run(
            ["git", "ls-remote", "--exit-code", url, "HEAD"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            env=environment,
        )
    except subprocess.TimeoutExpired as exc:
        raise RevisionLookupError("GitHub repository lookup timed out.") from exc
    except OSError as exc:
        raise RevisionLookupError("Git is unavailable for repository lookup.") from exc

    if result.returncode != 0:
        raise RevisionNotFoundError("Repository not found or not publicly accessible.")
    if not result.stdout.strip():
        return None
    revision = result.stdout.split()[0]
    if not re.fullmatch(r"[0-9a-fA-F]{40,64}", revision):
        raise RevisionLookupError("GitHub returned an invalid repository revision.")
    return revision.lower()


def _new_job_hash(
    connection: Redis,
    job_id: str,
    owner: str,
    repository: str,
    revision: str,
    status: str,
    message: str,
    client_hash: str,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    connection.hset(
        job_key(job_id),
        mapping={
            "job_id": job_id,
            "owner": owner,
            "repository": repository,
            "revision": revision,
            "status": status,
            "message": message,
            "created_at": now,
            "updated_at": now,
            "client_hash": client_hash,
        },
    )
    connection.expire(job_key(job_id), settings.job_ttl_seconds)


def _record_result(
    connection: Redis,
    job_id: str,
    status: str,
    message: str,
    result: str = "",
    error: str = "",
) -> bool:
    return bool(
        connection.eval(
            _TRANSITION_SCRIPT,
            1,
            job_key(job_id),
            status,
            datetime.now(timezone.utc).isoformat(),
            message,
            error,
            result,
            settings.job_ttl_seconds,
        )
    )


def release_job_claims(connection: Redis, job: dict[str, str]) -> None:
    connection.eval(
        _DELETE_IF_VALUE_SCRIPT,
        1,
        _active_repository_key(
            job["owner"], job["repository"], job.get("revision", "")
        ),
        job["job_id"],
    )
    connection.srem(f"{ACTIVE_CLIENT_PREFIX}{job['client_hash']}", job["job_id"])


def _rq_job_was_accepted(job_id: str, queue_connection: Redis) -> bool:
    from rq.exceptions import NoSuchJobError
    from rq.job import Job

    try:
        rq_job = Job.fetch(job_id, connection=queue_connection)
    except NoSuchJobError:
        return False

    status = rq_job.get_status(refresh=True)
    status_value = getattr(status, "value", str(status)).casefold()
    if status_value == "queued":
        return job_id in Queue(QUEUE_NAME, connection=queue_connection).job_ids
    return status_value in {"started", "finished", "failed"}


def create_analysis_job(
    connection: Redis,
    *,
    owner: str,
    repository: str,
    revision: str,
    client_ip: str,
) -> dict:
    client_hash = hashlib.sha256(client_ip.encode()).hexdigest()
    active_key = _active_repository_key(owner, repository, revision)

    active_job_id = connection.get(active_key)
    if active_job_id:
        existing = connection.hgetall(job_key(active_job_id))
        if existing and existing.get("status") in {"queued", "cloning", "analyzing"}:
            return _public_job(existing, deduplicated=True)
        connection.delete(active_key)

    cached = (
        connection.get(_cache_key(owner, repository, revision))
        if revision
        else None
    )
    job_id = str(uuid.uuid4())
    if cached is not None:
        _new_job_hash(
            connection,
            job_id,
            owner,
            repository,
            revision,
            "queued",
            "Loading cached analysis",
            client_hash,
        )
        _record_result(
            connection,
            job_id,
            "completed",
            "Cached analysis completed",
            result=cached,
        )
        job = connection.hgetall(job_key(job_id))
        job["cached"] = "true"
        connection.hset(job_key(job_id), "cached", "true")
        logger.info("analysis_cache_hit job_id=%s repository=%s/%s", job_id, owner, repository)
        return _public_job(job)

    client_key = f"{ACTIVE_CLIENT_PREFIX}{client_hash}"
    claimed = connection.eval(
        _CLAIM_CLIENT_SCRIPT,
        1,
        client_key,
        settings.max_concurrent_jobs_per_ip,
        job_id,
        settings.job_ttl_seconds,
    )
    if not claimed:
        raise ClientConcurrencyError("Too many active analyses from this network.")

    _new_job_hash(
        connection,
        job_id,
        owner,
        repository,
        revision,
        "queued",
        "Queued for analysis",
        client_hash,
    )
    locked = connection.set(active_key, job_id, ex=settings.job_ttl_seconds, nx=True)
    if not locked:
        connection.srem(client_key, job_id)
        connection.delete(job_key(job_id))
        active_job_id = connection.get(active_key)
        existing = connection.hgetall(job_key(active_job_id)) if active_job_id else {}
        if existing and existing.get("status") in {"queued", "cloning", "analyzing"}:
            return _public_job(existing, deduplicated=True)
        if existing:
            release_job_claims(connection, existing)
        elif active_job_id:
            connection.eval(
                _DELETE_IF_VALUE_SCRIPT,
                1,
                active_key,
                active_job_id,
            )
        raise QueueSaturatedError("An analysis for this repository is already starting.")

    queue_connection = None
    queue_lock_acquired = False
    enqueue_attempted = False
    try:
        queue_lock_acquired = bool(
            connection.set(
                QUEUE_ENQUEUE_LOCK_KEY,
                job_id,
                ex=QUEUE_ENQUEUE_LOCK_TTL_SECONDS,
                nx=True,
            )
        )
        if not queue_lock_acquired:
            raise QueueSaturatedError("Chronos is busy. Please try again shortly.")

        queue_connection = rq_redis_connection()
        queue = Queue(QUEUE_NAME, connection=queue_connection)
        if len(queue) >= settings.max_queue_length:
            raise QueueSaturatedError("Chronos is busy. Please try again shortly.")
        enqueue_attempted = True
        queue.enqueue(
            "app.worker.process_analysis_job",
            job_id,
            owner,
            repository,
            revision,
            job_id=job_id,
            job_timeout=settings.max_analysis_seconds,
            result_ttl=settings.job_ttl_seconds,
            failure_ttl=settings.job_ttl_seconds,
        )
    except QueueSaturatedError:
        release_job_claims(connection, connection.hgetall(job_key(job_id)))
        connection.delete(job_key(job_id))
        raise
    except Exception as exc:
        enqueue_accepted = False
        outcome_unknown = False
        if enqueue_attempted and queue_connection is not None:
            try:
                enqueue_accepted = _rq_job_was_accepted(job_id, queue_connection)
            except RedisError:
                outcome_unknown = True

        if not enqueue_accepted and not outcome_unknown:
            release_job_claims(connection, connection.hgetall(job_key(job_id)))
            connection.delete(job_key(job_id))
        else:
            logger.warning(
                "analysis_enqueue_outcome_uncertain job_id=%s accepted=%s error_type=%s",
                job_id,
                enqueue_accepted,
                type(exc).__name__,
            )
        logger.exception("analysis_enqueue_failed job_id=%s", job_id)
        raise
    finally:
        try:
            if queue_connection is not None:
                queue_connection.close()
        finally:
            if queue_lock_acquired:
                connection.eval(
                    _DELETE_IF_VALUE_SCRIPT,
                    1,
                    QUEUE_ENQUEUE_LOCK_KEY,
                    job_id,
                )

    logger.info("analysis_job_queued job_id=%s repository=%s/%s", job_id, owner, repository)
    return _public_job(connection.hgetall(job_key(job_id)))


def _public_job(job: dict[str, str], deduplicated: bool = False) -> dict:
    return {
        "job_id": job.get("job_id", ""),
        "status": job.get("status", "queued"),
        "repository": f"{job.get('owner', '')}/{job.get('repository', '')}",
        "message": job.get("message", ""),
        "cached": job.get("cached") == "true",
        "deduplicated": deduplicated,
    }


def get_analysis_job(connection: Redis, job_id: str) -> dict | None:
    job = connection.hgetall(job_key(job_id))
    if not job:
        return None

    if job.get("status") in {"queued", "cloning", "analyzing"}:
        from rq.job import Job
        from rq.exceptions import NoSuchJobError

        queue_connection = rq_redis_connection()
        try:
            rq_job = Job.fetch(job_id, connection=queue_connection)
            rq_status = rq_job.get_status(refresh=True)
            status_value = getattr(rq_status, "value", str(rq_status)).casefold()
            created_at = datetime.fromisoformat(job["created_at"])
            queue_age = (
                datetime.now(timezone.utc) - created_at.astimezone(timezone.utc)
            ).total_seconds()
            abandoned = (
                status_value == "queued"
                and queue_age > settings.max_queue_wait_seconds
            ) or (
                status_value == "started"
                and queue_age
                > settings.max_queue_wait_seconds + settings.max_analysis_seconds
            )
            terminal_without_result = status_value not in {"queued", "started"}
            if abandoned or terminal_without_result:
                _record_result(
                    connection,
                    job_id,
                    "failed",
                    "Analysis failed",
                    error=(
                        "Analysis job expired while waiting for a worker."
                        if abandoned
                        else "Analysis worker failed, stopped, or finished without storing a result."
                    ),
                )
                job = connection.hgetall(job_key(job_id))
                release_job_claims(connection, job)
        except NoSuchJobError:
            _record_result(
                connection,
                job_id,
                "failed",
                "Analysis failed",
                error="Analysis job was lost before a worker could process it.",
            )
            job = connection.hgetall(job_key(job_id))
            if job:
                release_job_claims(connection, job)
        finally:
            queue_connection.close()

    if not job:
        return None
    return {
        **_public_job(job),
        "progress": None,
        "created_at": job.get("created_at"),
        "updated_at": job.get("updated_at"),
        "error": job.get("error") or None,
    }


def get_analysis_result(connection: Redis, job_id: str) -> tuple[str, str | None]:
    job = connection.hgetall(job_key(job_id))
    if not job:
        raise JobNotFoundError("Analysis result expired or was not found.")
    if job.get("status") != "completed":
        return job.get("status", "queued"), None
    return "completed", job.get("result")


class QueueSaturatedError(RuntimeError):
    pass


class ClientConcurrencyError(RuntimeError):
    pass


class JobNotFoundError(RuntimeError):
    pass


class RevisionLookupError(RuntimeError):
    pass


class RevisionNotFoundError(RuntimeError):
    pass


def complete_analysis_job(
    connection: Redis,
    job_id: str,
    owner: str,
    repository: str,
    revision: str,
    result: dict,
) -> None:
    encoded = json.dumps(result, default=lambda value: value.isoformat())
    if len(encoded.encode("utf-8")) > settings.max_response_bytes:
        _record_result(
            connection,
            job_id,
            "failed",
            "Analysis response exceeded the configured size limit.",
            error="Analysis result too large.",
        )
    else:
        completed = _record_result(
            connection,
            job_id,
            "completed",
            "Analysis completed",
            result=encoded,
        )
        if completed and revision:
            connection.set(
                _cache_key(owner, repository, revision),
                encoded,
                ex=settings.cache_ttl_seconds,
            )
    job = connection.hgetall(job_key(job_id))
    if job:
        release_job_claims(connection, job)


def fail_analysis_job(connection: Redis, job_id: str, message: str) -> None:
    _record_result(connection, job_id, "failed", "Analysis failed", error=message)
    job = connection.hgetall(job_key(job_id))
    if job:
        release_job_claims(connection, job)


def set_analysis_state(
    connection: Redis, job_id: str, status: str, message: str
) -> bool:
    return _record_result(connection, job_id, status, message)

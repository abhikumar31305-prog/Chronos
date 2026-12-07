from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import pytest
import uuid

import fakeredis
from fastapi.testclient import TestClient
from rq import Queue
from rq.job import Job
from redis.exceptions import RedisError
from redis.retry import Retry

import app.job_service as jobs
import app.main as main
import app.worker as worker
from app.settings import settings
from app.settings import Settings


def _fake_connections(monkeypatch):
    server = fakeredis.FakeServer()
    metadata_connection = fakeredis.FakeRedis(
        server=server, decode_responses=True
    )
    rq_connection = fakeredis.FakeRedis(server=server)
    monkeypatch.setattr(jobs, "rq_redis_connection", lambda: rq_connection)
    monkeypatch.setattr(main, "rq_redis_connection", lambda: rq_connection)
    return metadata_connection, rq_connection


def _client(monkeypatch, connection):
    monkeypatch.setattr(main, "redis_connection", lambda: connection)
    monkeypatch.setattr(main, "rate_limit", lambda *_args: (True, 1))
    monkeypatch.setattr(
        main, "resolve_remote_revision", lambda *_args: "a" * 40
    )
    return TestClient(main.app)


def test_job_api_deduplicates_active_jobs_and_serves_revision_cache(monkeypatch) -> None:
    connection, rq_connection = _fake_connections(monkeypatch)
    client = _client(monkeypatch, connection)
    request = {"owner": "octocat", "repository": "Hello-World"}

    created = client.post("/api/v1/analysis-jobs", json=request)
    assert created.status_code == 202
    job = created.json()
    assert job["status"] == "queued"
    assert job["repository"] == "octocat/Hello-World"
    assert uuid.UUID(job["job_id"]).version == 4
    assert connection.get(jobs.QUEUE_ENQUEUE_LOCK_KEY) is None

    duplicate = client.post("/api/v1/analysis-jobs", json=request)
    assert duplicate.status_code == 202
    assert duplicate.json()["job_id"] == job["job_id"]
    assert duplicate.json()["deduplicated"] is True
    assert len(Queue(jobs.QUEUE_NAME, connection=rq_connection)) == 1

    result = {"owner": "octocat", "repository": "Hello-World", "nodes": []}
    assert jobs.set_analysis_state(connection, job["job_id"], "cloning", "Cloning")
    assert jobs.set_analysis_state(connection, job["job_id"], "analyzing", "Analyzing")
    jobs.complete_analysis_job(
        connection,
        job["job_id"],
        "octocat",
        "Hello-World",
        "a" * 40,
        result,
    )
    status = client.get(f"/api/v1/analysis-jobs/{job['job_id']}")
    assert status.status_code == 200
    assert status.json()["status"] == "completed"
    assert client.get(f"/api/v1/analysis-jobs/{job['job_id']}/results").json() == result

    cached = client.post("/api/v1/analysis-jobs", json=request)
    assert cached.status_code == 200
    assert cached.json()["status"] == "completed"
    assert cached.json()["cached"] is True
    assert len(Queue(jobs.QUEUE_NAME, connection=rq_connection)) == 1

    monkeypatch.setattr(main, "resolve_remote_revision", lambda *_args: "b" * 40)
    refreshed = client.post("/api/v1/analysis-jobs", json=request)
    assert refreshed.status_code == 202
    assert refreshed.json()["job_id"] != job["job_id"]
    assert len(Queue(jobs.QUEUE_NAME, connection=rq_connection)) == 2
    connection.close()
    rq_connection.close()


def test_new_revision_does_not_deduplicate_to_old_active_job(monkeypatch) -> None:
    connection, rq_connection = _fake_connections(monkeypatch)
    client = _client(monkeypatch, connection)
    request = {"owner": "octocat", "repository": "Hello-World"}

    first = client.post("/api/v1/analysis-jobs", json=request).json()
    monkeypatch.setattr(main, "resolve_remote_revision", lambda *_args: "b" * 40)
    second = client.post("/api/v1/analysis-jobs", json=request).json()

    assert second["job_id"] != first["job_id"]
    assert second["deduplicated"] is False
    assert len(Queue(jobs.QUEUE_NAME, connection=rq_connection)) == 2
    connection.close()
    rq_connection.close()


def test_job_api_validates_input_rate_limits_and_unknown_ids(monkeypatch) -> None:
    connection, rq_connection = _fake_connections(monkeypatch)
    client = _client(monkeypatch, connection)

    invalid = client.post(
        "/api/v1/analysis-jobs",
        json={"owner": "../etc", "repository": "repo"},
    )
    assert invalid.status_code == 400
    assert client.get("/api/v1/analysis-jobs/not-a-uuid").status_code == 404
    assert client.get(
        "/api/v1/analysis-jobs/00000000-0000-0000-0000-000000000000/results"
    ).status_code == 404
    valid_id = str(uuid.uuid4())
    altered_id = str(uuid.UUID(int=uuid.UUID(valid_id).int ^ 1))
    assert client.get(f"/api/v1/analysis-jobs/{altered_id}").status_code == 404
    assert client.get(f"/api/v1/analysis-jobs/{valid_id.replace('-', '')}").status_code == 404

    monkeypatch.setattr(main, "rate_limit", lambda *_args: (False, 42))
    limited = client.post(
        "/api/v1/analysis-jobs",
        json={"owner": "octocat", "repository": "Hello-World"},
    )
    assert limited.status_code == 429
    assert limited.headers["retry-after"] == "42"
    connection.close()
    rq_connection.close()


def test_job_queue_backpressure_and_concurrency_claims(monkeypatch) -> None:
    connection, rq_connection = _fake_connections(monkeypatch)
    monkeypatch.setattr(
        jobs, "settings", replace(settings, max_concurrent_jobs_per_ip=1, max_queue_length=10)
    )
    first = jobs.create_analysis_job(
        connection,
        owner="octocat",
        repository="one",
        revision="a" * 40,
        client_ip="192.0.2.1",
    )

    try:
        jobs.create_analysis_job(
            connection,
            owner="octocat",
            repository="two",
            revision="b" * 40,
            client_ip="192.0.2.1",
        )
    except jobs.ClientConcurrencyError:
        pass
    else:
        raise AssertionError("Per-client active job limit was not enforced.")

    monkeypatch.setattr(
        jobs, "settings", replace(settings, max_concurrent_jobs_per_ip=2, max_queue_length=1)
    )
    try:
        jobs.create_analysis_job(
            connection,
            owner="acme",
            repository="three",
            revision="c" * 40,
            client_ip="192.0.2.2",
        )
    except jobs.QueueSaturatedError:
        pass
    else:
        raise AssertionError("Queue length limit was not enforced.")

    assert connection.hget(jobs.job_key(first["job_id"]), "status") == "queued"
    connection.close()
    rq_connection.close()


def test_queue_admission_lock_rejects_concurrent_enqueue_attempt(monkeypatch) -> None:
    connection, rq_connection = _fake_connections(monkeypatch)
    connection.set(jobs.QUEUE_ENQUEUE_LOCK_KEY, "active-enqueue", ex=30)

    with pytest.raises(jobs.QueueSaturatedError):
        jobs.create_analysis_job(
            connection,
            owner="octocat",
            repository="contended",
            revision="f" * 40,
            client_ip="192.0.2.5",
        )

    assert len(Queue(jobs.QUEUE_NAME, connection=rq_connection)) == 0
    assert connection.keys(jobs.JOB_PREFIX + "*") == []
    assert connection.scard(
        f"{jobs.ACTIVE_CLIENT_PREFIX}{hashlib.sha256(b'192.0.2.5').hexdigest()}"
    ) == 0
    assert connection.get(jobs.QUEUE_ENQUEUE_LOCK_KEY) == "active-enqueue"
    connection.close()
    rq_connection.close()


def test_repository_claim_race_does_not_leave_orphan_job_metadata(monkeypatch) -> None:
    connection, rq_connection = _fake_connections(monkeypatch)
    active_key = jobs._active_repository_key("octocat", "claim-race", "a" * 40)
    stale_job_id = str(uuid.uuid4())
    original_set = connection.set
    injected = False

    def set_with_interleaved_claim(name, *args, **kwargs):
        nonlocal injected
        if name == active_key and kwargs.get("nx") and not injected:
            injected = True
            original_set(active_key, stale_job_id, ex=60)
        return original_set(name, *args, **kwargs)

    monkeypatch.setattr(connection, "set", set_with_interleaved_claim)
    with pytest.raises(jobs.QueueSaturatedError):
        jobs.create_analysis_job(
            connection,
            owner="octocat",
            repository="claim-race",
            revision="a" * 40,
            client_ip="192.0.2.21",
        )

    client_key = f"{jobs.ACTIVE_CLIENT_PREFIX}{hashlib.sha256(b'192.0.2.21').hexdigest()}"
    assert connection.keys(jobs.JOB_PREFIX + "*") == []
    assert connection.scard(client_key) == 0
    assert connection.get(active_key) is None
    assert len(Queue(jobs.QUEUE_NAME, connection=rq_connection)) == 0
    connection.close()
    rq_connection.close()


def test_enqueue_acknowledgement_loss_preserves_accepted_rq_job(monkeypatch) -> None:
    connection, rq_connection = _fake_connections(monkeypatch)
    original_enqueue = Queue.enqueue
    enqueue_calls = 0

    def enqueue_then_lose_acknowledgement(queue, *args, **kwargs):
        nonlocal enqueue_calls
        enqueue_calls += 1
        original_enqueue(queue, *args, **kwargs)
        raise RedisError("simulated lost enqueue acknowledgement")

    monkeypatch.setattr(Queue, "enqueue", enqueue_then_lose_acknowledgement)
    client = _client(monkeypatch, connection)
    request = {"owner": "octocat", "repository": "enqueue-ack"}
    first_response = client.post("/api/v1/analysis-jobs", json=request)
    assert first_response.status_code == 503

    assert len(Queue(jobs.QUEUE_NAME, connection=rq_connection)) == 1
    job_id = Queue(jobs.QUEUE_NAME, connection=rq_connection).job_ids[0]
    assert connection.hget(jobs.job_key(job_id), "status") == "queued"
    retry = client.post("/api/v1/analysis-jobs", json=request)
    assert retry.status_code == 202
    assert retry.json()["job_id"] == job_id
    assert retry.json()["deduplicated"] is True
    assert enqueue_calls == 1
    connection.close()
    rq_connection.close()


def test_job_state_transitions_and_expired_results(monkeypatch) -> None:
    connection, rq_connection = _fake_connections(monkeypatch)
    created = jobs.create_analysis_job(
        connection,
        owner="octocat",
        repository="states",
        revision="d" * 40,
        client_ip="192.0.2.3",
    )
    job_id = created["job_id"]
    assert not jobs.set_analysis_state(connection, job_id, "analyzing", "Invalid skip")
    assert jobs.set_analysis_state(connection, job_id, "cloning", "Cloning")
    assert jobs.set_analysis_state(connection, job_id, "failed", "Failed")
    assert not jobs.set_analysis_state(connection, job_id, "completed", "Must not recover")
    connection.delete(jobs.job_key(job_id))

    client = _client(monkeypatch, connection)
    assert client.get(f"/api/v1/analysis-jobs/{job_id}/results").status_code == 404
    connection.close()
    rq_connection.close()


def test_failed_worker_records_safe_job_failure(monkeypatch) -> None:
    connection, rq_connection = _fake_connections(monkeypatch)
    created = jobs.create_analysis_job(
        connection,
        owner="octocat",
        repository="failure",
        revision="e" * 40,
        client_ip="192.0.2.4",
    )
    monkeypatch.setattr(worker, "redis_connection", lambda: connection)
    monkeypatch.setattr(
        worker,
        "analyze_github_repository_dependencies",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("private path")),
    )

    try:
        worker.process_analysis_job(
            created["job_id"], "octocat", "failure", "e" * 40
        )
    except RuntimeError as error:
        assert "private path" not in str(error)
    else:
        raise AssertionError("Expected failed analysis worker.")

    status = jobs.get_analysis_job(connection, created["job_id"])
    assert status["status"] == "failed"
    assert status["error"] == "Analysis failed unexpectedly. Please try again later."
    connection.close()
    rq_connection.close()


def test_health_readiness_and_cors(monkeypatch) -> None:
    connection, rq_connection = _fake_connections(monkeypatch)
    client = _client(monkeypatch, connection)
    assert client.get("/health").json()["status"] == "ok"

    monkeypatch.setattr(main.Worker, "all", lambda **_kwargs: [])
    assert client.get("/ready").status_code == 503
    monkeypatch.setattr(main.Worker, "all", lambda **_kwargs: [object()])
    assert client.get("/ready").status_code == 200

    response = client.options(
        "/api/v1/analysis-jobs",
        headers={
            "Origin": "chrome-extension://abcdefghijklmnopabcdefghijklmnop",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == (
        "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
    )
    connection.close()
    rq_connection.close()


def test_rq_timeout_failure_is_reflected_by_job_status(monkeypatch) -> None:
    connection, rq_connection = _fake_connections(monkeypatch)
    client = _client(monkeypatch, connection)
    created = client.post(
        "/api/v1/analysis-jobs",
        json={"owner": "octocat", "repository": "timed-out"},
    ).json()
    rq_job = Job.fetch(created["job_id"], connection=rq_connection)
    rq_job.set_status("failed")

    status = client.get(f"/api/v1/analysis-jobs/{created['job_id']}")
    assert status.status_code == 200
    assert status.json()["status"] == "failed"
    connection.close()
    rq_connection.close()


def test_missing_rq_job_marks_metadata_failed_and_releases_claims(monkeypatch) -> None:
    connection, rq_connection = _fake_connections(monkeypatch)
    client = _client(monkeypatch, connection)
    created = client.post(
        "/api/v1/analysis-jobs",
        json={"owner": "octocat", "repository": "lost-job"},
    ).json()
    rq_job = Job.fetch(created["job_id"], connection=rq_connection)
    rq_connection.delete(rq_job.key)

    status = jobs.get_analysis_job(connection, created["job_id"])

    assert status["status"] == "failed"
    assert status["error"] == "Analysis job was lost before a worker could process it."
    assert connection.get(
        jobs._active_repository_key("octocat", "lost-job", "a" * 40)
    ) is None
    assert not connection.sismember(
        f"{jobs.ACTIVE_CLIENT_PREFIX}{connection.hget(jobs.job_key(created['job_id']), 'client_hash')}",
        created["job_id"],
    )
    connection.close()
    rq_connection.close()


def test_queued_job_past_wait_bound_fails_instead_of_expiring_silently(monkeypatch) -> None:
    connection, rq_connection = _fake_connections(monkeypatch)
    created = jobs.create_analysis_job(
        connection,
        owner="octocat",
        repository="stale-queue",
        revision="a" * 40,
        client_ip="192.0.2.9",
    )
    connection.hset(
        jobs.job_key(created["job_id"]),
        "created_at",
        (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
    )

    status = jobs.get_analysis_job(connection, created["job_id"])

    assert status["status"] == "failed"
    assert status["error"] == "Analysis job expired while waiting for a worker."
    assert connection.get(
        jobs._active_repository_key("octocat", "stale-queue", "a" * 40)
    ) is None
    connection.close()
    rq_connection.close()


def test_worker_does_not_clone_if_job_state_is_no_longer_active(monkeypatch) -> None:
    connection, rq_connection = _fake_connections(monkeypatch)
    created = jobs.create_analysis_job(
        connection,
        owner="octocat",
        repository="already-failed",
        revision="a" * 40,
        client_ip="192.0.2.10",
    )
    jobs.fail_analysis_job(connection, created["job_id"], "stale job")
    analyzer_called = False

    def analyzer(*_args, **_kwargs):
        nonlocal analyzer_called
        analyzer_called = True
        return {}

    monkeypatch.setattr(worker, "redis_connection", lambda: connection)
    monkeypatch.setattr(worker, "analyze_github_repository_dependencies", analyzer)

    with pytest.raises(RuntimeError, match="Repository analysis failed"):
        worker.process_analysis_job(
            created["job_id"], "octocat", "already-failed", "a" * 40
        )

    assert not analyzer_called
    connection.close()
    rq_connection.close()


def test_worker_startup_cleanup_only_removes_chronos_clone_directories(tmp_path) -> None:
    from app.worker import cleanup_stale_clone_directories

    stale_clone = tmp_path / "chronos_repo_abandoned"
    stale_clone.mkdir()
    (stale_clone / "repository").mkdir()
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()

    assert cleanup_stale_clone_directories(tmp_path) == 1
    assert not stale_clone.exists()
    assert unrelated.is_dir()


def test_redis_connections_use_bounded_timeouts_and_retries(monkeypatch) -> None:
    captured = {}

    class RedisFactory:
        @staticmethod
        def from_url(url, **kwargs):
            captured["url"] = url
            captured.update(kwargs)
            return object()

    monkeypatch.setattr(jobs, "Redis", RedisFactory)
    connection = jobs.redis_connection()

    assert connection is not None
    assert captured["socket_connect_timeout"] == settings.redis_connect_timeout_seconds
    assert captured["socket_timeout"] == settings.redis_socket_timeout_seconds
    assert captured["health_check_interval"] == 30
    assert isinstance(captured["retry"], Retry)


def test_production_requires_explicit_redis_url(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv(
        "ALLOWED_ORIGINS", "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
    )
    monkeypatch.delenv("REDIS_URL", raising=False)

    with pytest.raises(ValueError, match="REDIS_URL must be explicitly configured"):
        Settings.load()


def test_production_rejects_non_extension_cors_origins(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ALLOWED_ORIGINS", "*")
    monkeypatch.setenv("REDIS_URL", "rediss://cache.example.test/0")

    with pytest.raises(ValueError, match="exact Chrome extension origins"):
        Settings.load()


def test_production_requires_tls_redis_endpoint(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv(
        "ALLOWED_ORIGINS", "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
    )
    monkeypatch.setenv("REDIS_URL", "redis://redis.internal:6379/0")

    with pytest.raises(ValueError, match="managed TLS Redis endpoint"):
        Settings.load()


def test_job_retention_must_cover_configured_queue_and_analysis_bounds(monkeypatch) -> None:
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("JOB_TTL_SECONDS", "1800")
    monkeypatch.setenv("MAX_QUEUE_LENGTH", "20")
    monkeypatch.setenv("MAX_ANALYSIS_SECONDS", "900")

    with pytest.raises(ValueError, match="queue wait and analysis time"):
        Settings.load()


def test_production_disables_legacy_synchronous_analysis(monkeypatch) -> None:
    monkeypatch.setattr(main, "settings", replace(settings, environment="production"))
    client = TestClient(main.app)

    response = client.post(
        "/api/v1/repositories/analyze",
        json={"repo_url": "https://github.com/octocat/Hello-World"},
    )

    assert response.status_code == 410

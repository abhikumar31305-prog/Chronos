from __future__ import annotations

from dataclasses import dataclass
import os
import re
from urllib.parse import urlsplit


def _integer(name: str, default: int, minimum: int = 1) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer.") from exc
    if parsed < minimum:
        raise ValueError(f"{name} must be at least {minimum}.")
    return parsed


@dataclass(frozen=True)
class Settings:
    environment: str
    redis_url: str
    redis_connect_timeout_seconds: int
    redis_socket_timeout_seconds: int
    redis_retry_attempts: int
    allowed_origins: tuple[str, ...]
    cache_ttl_seconds: int
    job_ttl_seconds: int
    max_repository_size_mb: int
    max_analysis_seconds: int
    max_concurrent_jobs_per_ip: int
    max_queue_length: int
    max_queue_wait_seconds: int
    rate_limit_per_ip: int
    rate_limit_window_seconds: int
    max_response_bytes: int
    log_level: str

    @classmethod
    def load(cls) -> Settings:
        environment = os.getenv("ENVIRONMENT", "development").strip().lower()
        if environment not in {"development", "production", "test"}:
            raise ValueError("ENVIRONMENT must be development, test, or production.")

        origins = tuple(
            origin.strip()
            for origin in os.getenv("ALLOWED_ORIGINS", "").split(",")
            if origin.strip()
        )
        if environment == "production" and not origins:
            raise ValueError(
                "ALLOWED_ORIGINS must contain the production Chrome extension origin."
            )
        if environment == "production" and any(
            not re.fullmatch(r"chrome-extension://[a-p]{32}", origin)
            for origin in origins
        ):
            raise ValueError(
                "Production ALLOWED_ORIGINS must contain exact Chrome extension origins."
            )
        redis_url = os.getenv("REDIS_URL")
        if environment == "production" and not redis_url:
            raise ValueError("REDIS_URL must be explicitly configured in production.")
        if environment == "production":
            redis_endpoint = urlsplit(redis_url)
            if redis_endpoint.scheme != "rediss" or not redis_endpoint.hostname:
                raise ValueError(
                    "Production REDIS_URL must use a managed TLS Redis endpoint (rediss://)."
                )

        max_analysis_seconds = _integer("MAX_ANALYSIS_SECONDS", 900)
        max_queue_length = _integer("MAX_QUEUE_LENGTH", 20)
        job_ttl_seconds = _integer("JOB_TTL_SECONDS", 21600)
        max_queue_wait_seconds = max_queue_length * max_analysis_seconds
        minimum_job_ttl = max_queue_wait_seconds + max_analysis_seconds + 60
        if job_ttl_seconds < minimum_job_ttl:
            raise ValueError(
                "JOB_TTL_SECONDS must cover the maximum configured queue wait and analysis time."
            )

        return cls(
            environment=environment,
            redis_url=redis_url or "redis://127.0.0.1:6379/0",
            redis_connect_timeout_seconds=_integer(
                "REDIS_CONNECT_TIMEOUT_SECONDS", 3
            ),
            redis_socket_timeout_seconds=_integer("REDIS_SOCKET_TIMEOUT_SECONDS", 10),
            redis_retry_attempts=_integer("REDIS_RETRY_ATTEMPTS", 3),
            allowed_origins=origins,
            cache_ttl_seconds=_integer("CACHE_TTL_SECONDS", 3600),
            job_ttl_seconds=job_ttl_seconds,
            max_repository_size_mb=_integer("MAX_REPOSITORY_SIZE_MB", 500),
            max_analysis_seconds=max_analysis_seconds,
            max_concurrent_jobs_per_ip=_integer("MAX_CONCURRENT_JOBS_PER_IP", 2),
            max_queue_length=max_queue_length,
            max_queue_wait_seconds=max_queue_wait_seconds,
            rate_limit_per_ip=_integer("RATE_LIMIT_PER_IP", 10),
            rate_limit_window_seconds=_integer("RATE_LIMIT_WINDOW_SECONDS", 60),
            max_response_bytes=_integer("MAX_RESPONSE_BYTES", 10 * 1024 * 1024),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        )


settings = Settings.load()

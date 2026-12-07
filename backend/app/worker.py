from __future__ import annotations

import logging
import os
from pathlib import Path
import shutil
import tempfile

from redis.exceptions import RedisError

from app.job_service import (
    QUEUE_NAME,
    complete_analysis_job,
    fail_analysis_job,
    redis_connection,
    rq_redis_connection,
    set_analysis_state,
)
from app.services.github_analyzer import (
    RepositoryAnalysisError,
    analyze_github_repository_dependencies,
)
from app.settings import settings

logger = logging.getLogger(__name__)


def cleanup_stale_clone_directories(temp_root: Path | None = None) -> int:
    root = temp_root or Path(tempfile.gettempdir())
    if not root.exists():
        return 0

    removed = 0
    for candidate in root.glob("chronos_repo_*"):
        if candidate.is_symlink() or not candidate.is_dir():
            continue
        shutil.rmtree(candidate)
        removed += 1
    if removed:
        logger.info("stale_clone_directories_removed count=%d", removed)
    return removed


def process_analysis_job(
    job_id: str, owner: str, repository: str, revision: str
) -> None:
    connection = redis_connection()

    def mark_analyzing() -> None:
        if not set_analysis_state(
            connection, job_id, "analyzing", "Analyzing repository history and source"
        ):
            raise RuntimeError("Analysis job entered an invalid state.")

    try:
        if not set_analysis_state(
            connection, job_id, "cloning", "Cloning public repository"
        ):
            raise RuntimeError("Analysis job entered an invalid state.")
        result = analyze_github_repository_dependencies(
            owner,
            repository,
            on_cloned=mark_analyzing,
            expected_revision=revision,
        )
        complete_analysis_job(
            connection, job_id, owner, repository, revision, result
        )
    except RepositoryAnalysisError as exc:
        logger.warning(
            "analysis_job_failed job_id=%s repository=%s/%s status=%s",
            job_id,
            owner,
            repository,
            exc.status_code,
        )
        fail_analysis_job(connection, job_id, str(exc))
        raise
    except RedisError:
        logger.exception("analysis_job_state_unavailable job_id=%s", job_id)
        raise
    except Exception as exc:
        logger.error(
            "analysis_worker_error job_id=%s error_type=%s",
            job_id,
            type(exc).__name__,
        )
        fail_analysis_job(
            connection,
            job_id,
            "Analysis failed unexpectedly. Please try again later.",
        )
        raise RuntimeError("Repository analysis failed.") from exc
    finally:
        connection.close()


def run_worker() -> None:
    from rq import Worker
    from rq import Queue

    worker_temp_root = Path(
        os.getenv(
            "CHRONOS_WORKER_TEMP_DIR",
            str(Path(tempfile.gettempdir()) / "chronos-worker"),
        )
    )
    worker_temp_root.mkdir(parents=True, exist_ok=True)
    cleanup_stale_clone_directories(worker_temp_root)
    tempfile.tempdir = str(worker_temp_root)
    connection = rq_redis_connection()
    queues = [Queue(QUEUE_NAME, connection=connection)]
    worker_ttl_seconds = int(os.getenv("CHRONOS_RQ_WORKER_TTL_SECONDS", "420"))
    if worker_ttl_seconds <= 15:
        raise ValueError("CHRONOS_RQ_WORKER_TTL_SECONDS must be greater than 15.")
    logger.info("analysis_worker_started")
    Worker(queues, connection=connection, worker_ttl=worker_ttl_seconds).work(
        with_scheduler=True
    )


if __name__ == "__main__":
    logging.basicConfig(level=settings.log_level)
    run_worker()

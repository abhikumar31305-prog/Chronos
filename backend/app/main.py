import json
import logging
import re
import time
import uuid

from fastapi import FastAPI, HTTPException, Path, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from redis.exceptions import RedisError
from rq import Queue, Worker

from app.schemas import (
    AnalysisJobCreated,
    AnalysisJobRequest,
    AnalysisJobStatus,
    RepositoryAnalysisRequest,
    RepositoryAnalysisResponse,
    RepositoryDependencyResponse,
    RepositoryIntelligenceResponse,
    RepositoryTimelineResponse,
)
from app.services.github_analyzer import (
    RepositoryAnalysisError,
    analyze_github_repository,
    analyze_github_repository_dependencies,
    analyze_github_repository_intelligence,
    analyze_github_repository_timeline,
    normalize_github_repository,
)
from app.job_service import (
    ClientConcurrencyError,
    JobNotFoundError,
    QueueSaturatedError,
    RevisionLookupError,
    RevisionNotFoundError,
    create_analysis_job,
    get_analysis_job,
    get_analysis_result,
    rate_limit,
    redis_connection,
    rq_redis_connection,
    resolve_remote_revision,
)
from app.settings import settings

logger = logging.getLogger(__name__)

app = FastAPI(
    title="Chronos API",
    version="0.1.0",
    description=(
        "Repository evolution intelligence. The first milestone analyzes public "
        "GitHub repository metadata and commit history."
    ),
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.allowed_origins),
    allow_origin_regex=(
        r"^chrome-extension://[a-p]{32}$"
        if settings.environment != "production"
        else None
    ),
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-Request-ID"],
    allow_credentials=False,
)


@app.middleware("http")
async def request_context(request: Request, call_next):
    supplied_id = request.headers.get("x-request-id", "")
    request_id = supplied_id if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", supplied_id) else str(uuid.uuid4())
    request.state.request_id = request_id
    started_at = time.monotonic()
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    logger.info(
        "http_request request_id=%s method=%s path=%s status=%s duration_ms=%d",
        request_id,
        request.method,
        request.url.path,
        response.status_code,
        int((time.monotonic() - started_at) * 1000),
    )
    return response


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _job_id_or_404(job_id: str) -> str:
    try:
        parsed_id = uuid.UUID(job_id)
        if parsed_id.version != 4 or str(parsed_id) != job_id.lower():
            raise ValueError("Job IDs must be canonical UUIDv4 values.")
        return str(parsed_id)
    except (ValueError, AttributeError) as exc:
        raise HTTPException(status_code=404, detail="Analysis job was not found.") from exc


def _check_rate_limit(connection, client_ip: str, action: str) -> None:
    allowed, retry_after = rate_limit(connection, client_ip, action)
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="Request limit reached. Please try again later.",
            headers={"Retry-After": str(retry_after)},
        )


def _legacy_analysis_allowed() -> None:
    if settings.environment == "production":
        raise HTTPException(
            status_code=410,
            detail="Synchronous analysis is disabled. Use the analysis jobs API.",
        )


@app.get("/health", tags=["Health"])
def health_check() -> dict[str, str]:
    return {"status": "ok", "service": "chronos-api"}


@app.get("/ready", tags=["Health"])
def readiness_check() -> JSONResponse:
    connection = rq_redis_connection()
    try:
        connection.ping()
        workers = Worker.all(connection=connection)
    except RedisError as exc:
        logger.warning("readiness_check_failed dependency=redis error=%s", type(exc).__name__)
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "dependency": "redis"},
        )
    finally:
        connection.close()

    if not workers:
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "dependency": "analysis_worker"},
        )
    return JSONResponse(
        status_code=200,
        content={"status": "ready", "service": "chronos-api"},
    )


@app.post(
    "/api/v1/analysis-jobs",
    response_model=AnalysisJobCreated,
    status_code=202,
    tags=["Analysis jobs"],
)
async def create_job(request: Request) -> JSONResponse:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 4096:
            raise HTTPException(status_code=413, detail="Analysis request is too large.")
    try:
        payload = AnalysisJobRequest.model_validate_json(bytes(body))
    except ValidationError as exc:
        raise HTTPException(
            status_code=400,
            detail="Provide valid GitHub owner and repository identifiers.",
        ) from exc

    connection = redis_connection()
    try:
        client_ip = _client_ip(request)
        _check_rate_limit(connection, client_ip, "create")
        try:
            revision = resolve_remote_revision(payload.owner, payload.repository)
        except RevisionNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RevisionLookupError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        try:
            job = create_analysis_job(
                connection,
                owner=payload.owner,
                repository=payload.repository,
                revision=revision or "",
                client_ip=client_ip,
            )
        except ClientConcurrencyError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        except QueueSaturatedError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

        status_code = 200 if job["status"] == "completed" else 202
        return JSONResponse(status_code=status_code, content=job)
    except RedisError as exc:
        logger.warning("analysis_job_creation_unavailable error=%s", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="Chronos analysis queue is temporarily unavailable.",
        ) from exc
    finally:
        connection.close()


@app.get(
    "/api/v1/analysis-jobs/{job_id}",
    response_model=AnalysisJobStatus,
    tags=["Analysis jobs"],
)
def get_job(job_id: str, request: Request) -> dict:
    job_id = _job_id_or_404(job_id)
    connection = redis_connection()
    try:
        _check_rate_limit(connection, _client_ip(request), "status")
        job = get_analysis_job(connection, job_id)
    except RedisError as exc:
        logger.warning("analysis_job_status_unavailable error=%s", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="Chronos analysis queue is temporarily unavailable.",
        ) from exc
    finally:
        connection.close()
    if job is None:
        raise HTTPException(status_code=404, detail="Analysis job was not found or expired.")
    return job


@app.get("/api/v1/analysis-jobs/{job_id}/results", tags=["Analysis jobs"])
def get_job_results(job_id: str, request: Request):
    job_id = _job_id_or_404(job_id)
    connection = redis_connection()
    try:
        _check_rate_limit(connection, _client_ip(request), "results")
        status, result = get_analysis_result(connection, job_id)
    except JobNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RedisError as exc:
        logger.warning("analysis_job_results_unavailable error=%s", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="Chronos analysis results are temporarily unavailable.",
        ) from exc
    finally:
        connection.close()

    if status == "completed" and result is not None:
        try:
            return JSONResponse(content=json.loads(result))
        except (json.JSONDecodeError, TypeError) as exc:
            logger.error("analysis_job_result_corrupt job_id=%s", job_id)
            raise HTTPException(
                status_code=500, detail="Analysis results could not be read."
            ) from exc
    if status in {"failed", "cancelled"}:
        return JSONResponse(
            status_code=410 if status == "cancelled" else 409,
            content={"job_id": job_id, "status": status, "message": "Analysis did not complete."},
        )
    return JSONResponse(
        status_code=202,
        content={"job_id": job_id, "status": status, "message": "Analysis is still in progress."},
    )


@app.post(
    "/api/v1/repositories/analyze",
    response_model=RepositoryAnalysisResponse,
    tags=["Repositories"],
)
def analyze_repository(request: RepositoryAnalysisRequest) -> RepositoryAnalysisResponse:
    _legacy_analysis_allowed()
    try:
        result = analyze_github_repository(request.repo_url)
        return RepositoryAnalysisResponse(**result)
    except RepositoryAnalysisError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@app.get(
    "/api/v1/repositories/{owner}/{repository}/timeline",
    response_model=RepositoryTimelineResponse,
    tags=["Repositories"],
)
def analyze_repository_timeline(
    owner: str = Path(..., min_length=1, max_length=39, pattern=r"^[A-Za-z0-9_.-]+$"),
    repository: str = Path(
        ..., min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$"
    ),
) -> RepositoryTimelineResponse:
    _legacy_analysis_allowed()
    try:
        result = analyze_github_repository_timeline(owner, repository)
        return RepositoryTimelineResponse(**result)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail="Invalid GitHub repository identifier.",
        ) from exc
    except RepositoryAnalysisError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@app.get(
    "/api/v1/repositories/{owner}/{repository}/intelligence",
    response_model=RepositoryIntelligenceResponse,
    tags=["Repositories"],
)
def analyze_repository_intelligence(
    owner: str = Path(..., min_length=1, max_length=39, pattern=r"^[A-Za-z0-9_.-]+$"),
    repository: str = Path(
        ..., min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$"
    ),
) -> RepositoryIntelligenceResponse:
    _legacy_analysis_allowed()
    try:
        normalize_github_repository(owner, repository)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail="Invalid GitHub repository identifier.",
        ) from exc

    try:
        result = analyze_github_repository_intelligence(owner, repository)
    except RepositoryAnalysisError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return RepositoryIntelligenceResponse(**result)


@app.get(
    "/api/v1/repositories/{owner}/{repository}/dependencies",
    response_model=RepositoryDependencyResponse,
    tags=["Repositories"],
)
def analyze_repository_dependencies(
    owner: str = Path(..., min_length=1, max_length=39, pattern=r"^[A-Za-z0-9_.-]+$"),
    repository: str = Path(
        ..., min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$"
    ),
) -> RepositoryDependencyResponse:
    _legacy_analysis_allowed()
    try:
        normalize_github_repository(owner, repository)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail="Invalid GitHub repository identifier.",
        ) from exc

    try:
        result = analyze_github_repository_dependencies(owner, repository)
        return RepositoryDependencyResponse(**result)
    except RepositoryAnalysisError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

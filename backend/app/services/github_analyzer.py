"""Clone and inspect public GitHub repositories without executing their code."""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from typing import Callable, Generator
from urllib.parse import urlparse

from git import Repo, InvalidGitRepositoryError, NoSuchPathError
from git.exc import GitCommandError


class RepositoryAnalysisError(RuntimeError):
    """Raised when a repository cannot be cloned or analyzed."""

    def __init__(self, message: str, status_code: int = 422) -> None:
        super().__init__(message)
        self.status_code = status_code


_GITHUB_PART_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
MAX_TIMELINE_COMMITS = 100_000
MAX_TIMELINE_HISTORY = 50
logger = logging.getLogger(__name__)
MAX_CLONE_SECONDS = 180


def _run_clone(command: list[str], clone_path: Path) -> tuple[int, bool]:
    timeout = int(os.getenv("MAX_ANALYSIS_SECONDS", str(MAX_CLONE_SECONDS)))
    max_pack_bytes = int(os.getenv("MAX_REPOSITORY_SIZE_MB", "500")) * 1024 * 1024
    environment = {
        **os.environ,
        "GIT_CONFIG_COUNT": "3",
        "GIT_CONFIG_KEY_0": "protocol.allow",
        "GIT_CONFIG_VALUE_0": "never",
        "GIT_CONFIG_KEY_1": "protocol.https.allow",
        "GIT_CONFIG_VALUE_1": "always",
        "GIT_CONFIG_KEY_2": "http.followRedirects",
        "GIT_CONFIG_VALUE_2": "false",
    }
    diagnostic_path = clone_path.parent / "clone-diagnostics.log"
    with diagnostic_path.open("wb") as diagnostic:
        process = subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=diagnostic,
            env=environment,
        )
        deadline = time.monotonic() + min(timeout, MAX_CLONE_SECONDS)
        pack_directory = clone_path / ".git" / "objects" / "pack"
        try:
            while process.poll() is None:
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    pack_bytes = sum(
                        item.stat().st_size
                        for item in pack_directory.iterdir()
                        if item.is_file()
                    )
                except FileNotFoundError:
                    pack_bytes = 0
                if pack_bytes > max_pack_bytes:
                    raise RepositoryAnalysisError(
                        "Repository exceeded the configured clone-size limit.",
                        status_code=413,
                    )
                time.sleep(0.2)
            return_code = process.returncode
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()

    if process.returncode == 0:
        try:
            pack_bytes = sum(
                item.stat().st_size
                for item in pack_directory.iterdir()
                if item.is_file()
            )
        except FileNotFoundError:
            pack_bytes = 0
        if pack_bytes > max_pack_bytes:
            raise RepositoryAnalysisError(
                "Repository exceeded the configured clone-size limit.",
                status_code=413,
            )

    try:
        diagnostic_text = diagnostic_path.read_bytes()[:8192].decode(
            "utf-8", errors="replace"
        ).casefold()
    except OSError:
        diagnostic_text = ""
    return return_code, "not found" in diagnostic_text or "does not exist" in diagnostic_text


def normalize_github_url(raw_url: str) -> str:
    """Accept only a plain HTTPS URL to github.com/{owner}/{repo}[.git]."""
    if not isinstance(raw_url, str) or not raw_url.strip():
        raise ValueError("A GitHub repository URL is required.")

    parsed = urlparse(raw_url.strip())
    if parsed.scheme != "https":
        raise ValueError("Only HTTPS GitHub repository URLs are supported.")
    if parsed.hostname != "github.com" or parsed.port is not None:
        raise ValueError("Only github.com repository URLs are supported.")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Credentials, query parameters, and fragments are not allowed in the URL.")

    parts = [part for part in parsed.path.strip("/").split("/") if part]
    if len(parts) != 2:
        raise ValueError("Use the format https://github.com/owner/repository.")

    owner, repository = parts
    if repository.endswith(".git"):
        repository = repository[:-4]
    if not _GITHUB_PART_RE.fullmatch(owner) or not _GITHUB_PART_RE.fullmatch(repository):
        raise ValueError("The GitHub owner or repository name contains invalid characters.")
    if owner in {".", ".."} or repository in {".", ".."}:
        raise ValueError("Invalid GitHub repository path.")

    return f"https://github.com/{owner}/{repository}.git"


def normalize_github_repository(owner: str, repository: str) -> str:
    """Validate path identifiers and return their canonical public GitHub URL."""
    if not isinstance(owner, str) or not isinstance(repository, str):
        raise ValueError("A GitHub owner and repository are required.")
    return normalize_github_url(f"https://github.com/{owner}/{repository}")


def _utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _week_start(value: date) -> date:
    return value - timedelta(days=value.weekday())


def _weekly_periods(counts: Counter[date], first: date | None, latest: date | None) -> list[dict]:
    if first is None or latest is None:
        return []

    periods = []
    current = _week_start(first)
    last_period = _week_start(latest)
    while current <= last_period:
        periods.append({"period_start": current, "commit_count": counts[current]})
        current += timedelta(days=7)
    return periods


def _monthly_periods(counts: Counter[date], first: date | None, latest: date | None) -> list[dict]:
    if first is None or latest is None:
        return []

    current = date(first.year, first.month, 1)
    last_period = date(latest.year, latest.month, 1)
    periods = []
    while current <= last_period:
        periods.append({"period_start": current, "commit_count": counts[current]})
        if current.month == 12:
            current = date(current.year + 1, 1, 1)
        else:
            current = date(current.year, current.month + 1, 1)
    return periods


def _get_default_branch(repo: Repo) -> str | None:
    try:
        symbolic_ref = repo.git.symbolic_ref("refs/remotes/origin/HEAD")
        return symbolic_ref.rsplit("/", 1)[-1]
    except GitCommandError:
        try:
            return repo.active_branch.name
        except TypeError:
            return None
        except GitCommandError:
            return None


def analyze_github_repository(repo_url: str) -> dict:
    """Clone a public GitHub repository into a temporary directory and summarize it.

    Repository files are never imported, executed, or evaluated. The temporary clone
    is deleted automatically when this function returns.
    """
    normalized_url = normalize_github_url(repo_url)
    parsed = urlparse(normalized_url)
    owner, repository = parsed.path.strip("/").removesuffix(".git").split("/", 1)

    with _cloned_repository(normalized_url) as repo:
        return _analyze_open_repository(repo, owner, repository)


def analyze_github_repository_timeline(owner: str, repository: str) -> dict:
    """Return repository summary and timeline analytics from a bounded clone."""
    normalized_url = normalize_github_repository(owner, repository)
    parsed = urlparse(normalized_url)
    canonical_owner, canonical_repository = (
        parsed.path.strip("/").removesuffix(".git").split("/", 1)
    )

    with _cloned_repository(normalized_url, timeline_mode=True) as repo:
        return _analyze_open_repository(
            repo,
            canonical_owner,
            canonical_repository,
            include_timeline=True,
        )


def analyze_github_repository_intelligence(owner: str, repository: str) -> dict:
    """Return bounded directory, file, contributor and timeline analytics."""
    normalized_url = normalize_github_repository(owner, repository)
    parsed = urlparse(normalized_url)
    canonical_owner, canonical_repository = (
        parsed.path.strip("/").removesuffix(".git").split("/", 1)
    )

    from app.services.repository_intelligence import (
        DEFAULT_COMMIT_LIMIT,
        analyze_repository_intelligence,
    )

    with _cloned_repository(
        normalized_url, clone_depth=DEFAULT_COMMIT_LIMIT + 1
    ) as repo:
        return analyze_repository_intelligence(
            repo, canonical_owner, canonical_repository
        )


def analyze_github_repository_dependencies(
    owner: str,
    repository: str,
    on_cloned: Callable[[], None] | None = None,
    expected_revision: str | None = None,
) -> dict:
    """Return repository intelligence and its dependency graph from one clone."""
    normalized_url = normalize_github_repository(owner, repository)
    parsed = urlparse(normalized_url)
    canonical_owner, canonical_repository = (
        parsed.path.strip("/").removesuffix(".git").split("/", 1)
    )

    from app.services.repository_dependencies import analyze_repository_dependencies
    from app.services.repository_intelligence import (
        DEFAULT_COMMIT_LIMIT,
        analyze_repository_intelligence,
    )

    try:
        with _cloned_repository(
            normalized_url, clone_depth=DEFAULT_COMMIT_LIMIT + 1
        ) as repo:
            if expected_revision:
                try:
                    cloned_revision = repo.git.rev_parse("HEAD").strip().lower()
                except GitCommandError as exc:
                    raise RepositoryAnalysisError(
                        "The repository revision could not be verified.",
                        status_code=503,
                    ) from exc
                if cloned_revision != expected_revision.lower():
                    raise RepositoryAnalysisError(
                        "The repository changed during analysis. Please retry.",
                        status_code=409,
                    )
            if on_cloned:
                on_cloned()
            intelligence = analyze_repository_intelligence(
                repo, canonical_owner, canonical_repository
            )
            result = analyze_repository_dependencies(
                repo, canonical_owner, canonical_repository
            )
            result["intelligence"] = intelligence
            return result
    except RepositoryAnalysisError:
        raise
    except RuntimeError as exc:
        logger.exception(
            "Repository dependency analysis failed for %s/%s",
            canonical_owner,
            canonical_repository,
        )
        raise RepositoryAnalysisError(
            "Repository dependency analysis could not complete.",
            status_code=503,
        ) from exc


@contextmanager
def _cloned_repository(
    normalized_url: str,
    timeline_mode: bool = False,
    clone_depth: int | None = None,
) -> Generator[Repo, None, None]:
    try:
        with tempfile.TemporaryDirectory(prefix="chronos_repo_") as temp_dir:
            clone_path = Path(temp_dir) / "repository"
            command = ["git", "clone", "--quiet", "--no-tags", "--no-recurse-submodules"]
            if timeline_mode:
                command.extend(
                    [
                        "--no-checkout",
                        "--no-single-branch",
                        "--depth",
                        str(MAX_TIMELINE_COMMITS + 1),
                        "--filter=blob:none",
                    ]
                )
            elif clone_depth is not None:
                command.extend(
                    [
                        "--no-checkout",
                        "--no-single-branch",
                        "--depth",
                        str(clone_depth),
                    ]
                )
            command.extend([normalized_url, str(clone_path)])

            try:
                return_code, not_found = _run_clone(command, clone_path)
            except FileNotFoundError as exc:
                logger.exception("Git is unavailable while cloning %s", normalized_url)
                raise RepositoryAnalysisError(
                    "Git was not found. Install Git and restart the service."
                ) from exc
            except subprocess.TimeoutExpired as exc:
                logger.warning("Git clone timed out for %s", normalized_url)
                raise RepositoryAnalysisError(
                    f"Cloning exceeded the {min(int(os.getenv('MAX_ANALYSIS_SECONDS', str(MAX_CLONE_SECONDS))), MAX_CLONE_SECONDS)}-second limit. Try a smaller repository.",
                    status_code=504,
                ) from exc

            if return_code != 0:
                logger.warning(
                    "Git clone failed for %s with exit code %d",
                    normalized_url,
                    return_code,
                )
                raise RepositoryAnalysisError(
                    (
                        "GitHub repository was not found or is not publicly accessible."
                        if not_found
                        else "GitHub repository could not be cloned. Check that it exists and is public."
                    ),
                    status_code=404 if not_found else 422,
                )

            try:
                repo = Repo(clone_path)
            except (InvalidGitRepositoryError, NoSuchPathError) as exc:
                logger.exception("Cloned repository could not be opened: %s", normalized_url)
                raise RepositoryAnalysisError(
                    "The repository could not be opened after cloning."
                ) from exc

            try:
                if timeline_mode:
                    try:
                        is_shallow = repo.git.rev_parse("--is-shallow-repository").strip() == "true"
                    except GitCommandError as exc:
                        logger.exception(
                            "Unable to verify repository history depth for %s",
                            normalized_url,
                        )
                        raise RepositoryAnalysisError(
                            "Repository history could not be verified."
                        ) from exc
                    if is_shallow:
                        raise RepositoryAnalysisError(
                            f"Repository history exceeds the {MAX_TIMELINE_COMMITS:,}-commit timeline limit.",
                            status_code=413,
                        )
                yield repo
            finally:
                repo.close()
    except OSError as exc:
        logger.exception("Filesystem error while analyzing repository %s", normalized_url)
        raise RepositoryAnalysisError(
            "Repository analysis could not complete because of a filesystem error.",
            status_code=503,
        ) from exc


def _analyze_open_repository(
    repo: Repo,
    owner: str,
    repository: str,
    include_timeline: bool = False,
) -> dict:
    try:
        if not repo.head.is_valid():
            commits_iter = iter(())
        elif include_timeline:
            commits_iter = repo.iter_commits(
                "--all", max_count=MAX_TIMELINE_COMMITS + 1
            )
        else:
            commits_iter = repo.iter_commits("--all")
        total_commits = 0
        contributor_commits: Counter[str] = Counter()
        contributor_names: dict[str, str] = {}
        recent_commit_objects = []
        first_commit_at = None
        latest_commit_at = None
        weekly_counts: Counter[date] = Counter()
        monthly_counts: Counter[date] = Counter()
        contributor_details: dict[str, dict] = {}
        commit_history = []

        for commit in commits_iter:
            total_commits += 1
            if include_timeline and total_commits > MAX_TIMELINE_COMMITS:
                raise RepositoryAnalysisError(
                    f"Repository history exceeds the {MAX_TIMELINE_COMMITS:,}-commit timeline limit.",
                    status_code=413,
                )
            author_email = (commit.author.email or "unknown").strip().lower()
            author_name = (commit.author.name or "Unknown contributor").strip()
            contributor_commits[author_email] += 1
            contributor_names.setdefault(author_email, author_name)
            if len(recent_commit_objects) < 100:
                recent_commit_objects.append(commit)

            if include_timeline:
                committed_at = _utc_datetime(commit.committed_datetime)
                if first_commit_at is None or committed_at < first_commit_at:
                    first_commit_at = committed_at
                if latest_commit_at is None or committed_at > latest_commit_at:
                    latest_commit_at = committed_at

                committed_date = committed_at.date()
                weekly_counts[_week_start(committed_date)] += 1
                month_start = date(committed_date.year, committed_date.month, 1)
                monthly_counts[month_start] += 1

                contributor_key = author_email or "unknown"
                contributor = contributor_details.get(contributor_key)
                if contributor is None:
                    contributor = {
                        "name": author_name or "Unknown contributor",
                        "commit_count": 0,
                        "first_commit_at": committed_at,
                        "latest_commit_at": committed_at,
                    }
                    contributor_details[contributor_key] = contributor
                contributor["commit_count"] += 1
                contributor["first_commit_at"] = min(
                    contributor["first_commit_at"], committed_at
                )
                contributor["latest_commit_at"] = max(
                    contributor["latest_commit_at"], committed_at
                )

                if len(commit_history) < MAX_TIMELINE_HISTORY:
                    message = (commit.message or "").strip().splitlines()
                    commit_history.append(
                        {
                            "sha": commit.hexsha[:12],
                            "message": message[0][:240] if message else "(no commit message)",
                            "author": author_name or "Unknown contributor",
                            "committed_at": committed_at,
                            "files_changed": None,
                        }
                    )

        recent_commits = []
        recent_files_changed: dict[str, int] = {}
        changed_file_counts: Counter[str] = Counter()
        changed_file_insertions: defaultdict[str, int] = defaultdict(int)
        changed_file_deletions: defaultdict[str, int] = defaultdict(int)

        for commit in recent_commit_objects[:30]:
            stats = commit.stats
            totals = stats.total
            recent_files_changed[commit.hexsha[:12]] = totals.get("files", 0)
            message = (commit.message or "").strip().splitlines()
            recent_commits.append(
                {
                    "sha": commit.hexsha[:12],
                    "author": (commit.author.name or "Unknown contributor").strip(),
                    "committed_at": commit.committed_datetime,
                    "message": message[0][:240] if message else "(no commit message)",
                    "files_changed": totals.get("files", 0),
                    "insertions": totals.get("insertions", 0),
                    "deletions": totals.get("deletions", 0),
                }
            )
            for file_path, file_stats in stats.files.items():
                changed_file_counts[file_path] += 1
                changed_file_insertions[file_path] += file_stats.get("insertions", 0)
                changed_file_deletions[file_path] += file_stats.get("deletions", 0)

        try:
            tracked_files = (
                repo.git.ls_tree("-r", "--name-only", "HEAD").splitlines()
                if repo.head.is_valid()
                else []
            )
        except GitCommandError:
            logger.warning("Unable to list tracked files for %s", repo.working_dir)
            tracked_files = []

        branches = (
            [ref for ref in repo.remotes.origin.refs if ref.name.rsplit("/", 1)[-1] != "HEAD"]
            if repo.remotes
            else []
        )
        if not branches and repo.head.is_valid():
            branch_count = 1
        else:
            branch_count = len(branches)

        top_contributors = [
            {"name": contributor_names[email], "commits": count}
            for email, count in contributor_commits.most_common(10)
        ]
        most_changed_files = [
            {
                "path": path,
                "changes": count,
                "insertions": changed_file_insertions[path],
                "deletions": changed_file_deletions[path],
            }
            for path, count in changed_file_counts.most_common(10)
        ]

        result = {
            "repository_url": f"https://github.com/{owner}/{repository}",
            "owner": owner,
            "repository": repository,
            "default_branch": _get_default_branch(repo),
            "total_commits": total_commits,
            "contributor_count": len(contributor_commits),
            "tracked_file_count": len(tracked_files),
            "branch_count": branch_count,
            "analyzed_at": datetime.now(timezone.utc),
            "recent_commits": recent_commits,
            "top_contributors": top_contributors,
            "most_changed_files": most_changed_files,
        }
        if include_timeline:
            for record in commit_history:
                record["files_changed"] = recent_files_changed.get(record["sha"])
            commit_history.sort(key=lambda item: item["committed_at"])
            contributor_activity = [
                {
                    **contributor,
                    "contribution_percentage": round(
                        contributor["commit_count"] * 100 / total_commits, 2
                    ),
                }
                for contributor in contributor_details.values()
            ]
            contributor_activity.sort(
                key=lambda item: (-item["commit_count"], item["name"].casefold())
            )
            first_date = first_commit_at.date() if first_commit_at else None
            latest_date = latest_commit_at.date() if latest_commit_at else None
            result.update(
                {
                    "first_commit_at": first_commit_at,
                    "latest_commit_at": latest_commit_at,
                    "weekly_activity": _weekly_periods(
                        weekly_counts, first_date, latest_date
                    ),
                    "monthly_activity": _monthly_periods(
                        monthly_counts, first_date, latest_date
                    ),
                    "contributor_activity": contributor_activity,
                    "commit_history": commit_history,
                }
            )
        return result
    except GitCommandError as exc:
        logger.exception("Git metadata analysis failed for %s", repo.working_dir)
        raise RepositoryAnalysisError("Git metadata could not be analyzed.") from exc

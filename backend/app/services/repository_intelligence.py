"""Bounded Git-history analytics for directory and file maintenance insights.

Generated/vendor directories are excluded when any path component matches:
.git, .next, .nuxt, .venv, venv, __pycache__, build, coverage, dist,
node_modules, out, target, third_party, third-party, or vendor.

History uses one ``git log --numstat`` stream. Merge changes are compared with
the first parent; rename detection is disabled, so a rename is represented as
the old path's deletion and the new path's addition. Binary line statistics
remain unavailable rather than being presented as zero.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import logging
import re
import subprocess
import tempfile
import threading
from typing import Generator, IO, Iterator, Literal

from app.services.github_analyzer import (
    RepositoryAnalysisError,
    _get_default_branch,
    _monthly_periods,
    _utc_datetime,
    _week_start,
    _weekly_periods,
)

logger = logging.getLogger(__name__)

DEFAULT_COMMIT_LIMIT = 5_000
MAX_COMMIT_LIMIT = 10_000
DEFAULT_FILE_LIMIT = 20_000
MAX_FILE_LIMIT = 50_000
DEFAULT_TREE_LIMIT = 2_500
MAX_TREE_LIMIT = 5_000
DEFAULT_RESULT_LIMIT = 10
MAX_CHANGE_ENTRIES = 100_000
MAX_DIFF_HISTORY = 50
MAX_WEEKLY_PERIODS = 520
MAX_MONTHLY_PERIODS = 240
GIT_COMMAND_TIMEOUT_SECONDS = 180

_EXCLUDED_COMPONENTS = frozenset(
    {
        ".git",
        ".next",
        ".nuxt",
        ".venv",
        "venv",
        "__pycache__",
        "build",
        "coverage",
        "dist",
        "node_modules",
        "out",
        "target",
        "third_party",
        "third-party",
        "vendor",
    }
)
_SHA_TOKEN = re.compile(rb"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_EMAIL_TOKEN = re.compile(r"[^\s<>]+@[^\s<>]+\.[^\s<>]+")


@dataclass
class _GitStream:
    process: subprocess.Popen[bytes]
    stopped_early: bool = False
    timed_out: bool = False

    @property
    def stdout(self) -> IO[bytes]:
        if self.process.stdout is None:
            raise RuntimeError("Git output stream was not created.")
        return self.process.stdout

    def stop(self) -> None:
        self.stopped_early = True
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()


@dataclass
class _Commit:
    sha: str
    author_name: str
    author_email: str
    committed_at: datetime | None
    message: str
    files_changed: int = 0
    changes: dict[str, tuple[int, int, bool]] = field(default_factory=dict)


@dataclass
class _FileStats:
    commits: int = 0
    additions: int = 0
    deletions: int = 0
    binary: bool = False
    statistics_available: bool = True
    last_modified: datetime | None = None


@dataclass
class _DirectoryStats:
    commits: int = 0
    files: set[str] = field(default_factory=set)
    additions: int = 0
    deletions: int = 0
    last_modified: datetime | None = None
    statistics_available: bool = True


@dataclass
class _ContributorStats:
    name: str
    commits: int = 0
    files: set[str] = field(default_factory=set)
    directories: set[str] = field(default_factory=set)
    first_commit_at: datetime | None = None
    latest_commit_at: datetime | None = None


class _StopGitStream(Exception):
    """Internal sentinel used to stop a bounded Git stream."""


def _normalize_relative_path(raw_path: bytes | str) -> str | None:
    path = raw_path.decode("utf-8", errors="replace") if isinstance(raw_path, bytes) else raw_path
    path = path.replace("\\", "/")
    if path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        return None

    components = [component for component in path.split("/") if component not in {"", "."}]
    if not components or any(component == ".." for component in components):
        return None
    if any(component.casefold() in _EXCLUDED_COMPONENTS for component in components):
        return None
    return "/".join(components)


def _directory_paths(file_path: str) -> list[str]:
    parent = file_path.rpartition("/")[0]
    if not parent:
        return ["."]
    components = parent.split("/")
    return ["/".join(components[:index]) for index in range(1, len(components) + 1)] + ["."]


def _safe_author_name(name: str) -> str:
    clean_name = _EMAIL_TOKEN.sub("", name).strip()
    return clean_name or "Unknown contributor"


def _read_nul_tokens(stream: IO[bytes]) -> Iterator[bytes]:
    buffer = bytearray()
    while True:
        chunk = stream.read(65536)
        if not chunk:
            if buffer:
                yield bytes(buffer)
            return
        buffer.extend(chunk)
        start = 0
        while True:
            separator = buffer.find(0, start)
            if separator < 0:
                break
            yield bytes(buffer[start:separator])
            start = separator + 1
        if start:
            del buffer[:start]


@contextmanager
def _git_stream(repo, arguments: list[str]) -> Generator[_GitStream, None, None]:
    with tempfile.TemporaryFile() as stderr_file:
        try:
            process = subprocess.Popen(
                ["git", "-C", repo.working_dir, *arguments],
                stdout=subprocess.PIPE,
                stderr=stderr_file,
            )
        except OSError as exc:
            logger.exception("Unable to start a Git metadata command.")
            raise RepositoryAnalysisError(
                "Git metadata could not be analyzed.", status_code=503
            ) from exc

        stream = _GitStream(process)

        def terminate_timed_out_process() -> None:
            stream.timed_out = True
            if process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    logger.exception("Unable to stop a timed-out Git metadata command.")

        timeout = threading.Timer(
            GIT_COMMAND_TIMEOUT_SECONDS, terminate_timed_out_process
        )
        timeout.daemon = True
        timeout.start()
        try:
            yield stream
        except _StopGitStream:
            stream.stop()
        except BaseException as exc:
            if process.poll() is None:
                process.kill()
            process.wait()
            if stream.timed_out:
                raise RepositoryAnalysisError(
                    f"Git metadata analysis exceeded the {GIT_COMMAND_TIMEOUT_SECONDS}-second limit.",
                    status_code=504,
                ) from exc
            raise
        finally:
            timeout.cancel()
            if process.poll() is None:
                process.kill()
            process.wait()
            if process.stdout is not None:
                process.stdout.close()

        if process.returncode != 0 and not stream.stopped_early:
            if stream.timed_out:
                logger.warning("Git metadata command exceeded its time limit.")
                raise RepositoryAnalysisError(
                    f"Git metadata analysis exceeded the {GIT_COMMAND_TIMEOUT_SECONDS}-second limit.",
                    status_code=504,
                )
            logger.error("Git metadata command failed with exit code %s.", process.returncode)
            raise RepositoryAnalysisError(
                "Git metadata could not be analyzed.", status_code=503
            )


def _parse_timestamp(value: bytes) -> datetime | None:
    try:
        return _utc_datetime(datetime.fromisoformat(value.decode("ascii")))
    except (UnicodeDecodeError, ValueError):
        return None


def _bounded_weekly_activity(
    counts: Counter[date],
    first: datetime | None,
    latest: datetime | None,
) -> tuple[list[dict], bool]:
    if first is None or latest is None:
        return [], False
    first_week = _week_start(first.date())
    latest_week = _week_start(latest.date())
    period_count = (latest_week - first_week).days // 7 + 1
    limited = period_count > MAX_WEEKLY_PERIODS
    window_start = (
        latest_week - timedelta(weeks=MAX_WEEKLY_PERIODS - 1)
        if limited
        else first_week
    )
    return _weekly_periods(counts, window_start, latest.date()), limited


def _bounded_monthly_activity(
    counts: Counter[date],
    first: datetime | None,
    latest: datetime | None,
) -> tuple[list[dict], bool]:
    if first is None or latest is None:
        return [], False
    first_month = date(first.year, first.month, 1)
    latest_month = date(latest.year, latest.month, 1)
    period_count = (
        (latest_month.year - first_month.year) * 12
        + latest_month.month
        - first_month.month
        + 1
    )
    limited = period_count > MAX_MONTHLY_PERIODS
    start_index = (
        latest_month.year * 12 + latest_month.month - MAX_MONTHLY_PERIODS
        if limited
        else first_month.year * 12 + first_month.month - 1
    )
    window_start = date(start_index // 12, start_index % 12 + 1, 1)
    return _monthly_periods(counts, window_start, latest.date()), limited


def _decode_header(token: bytes) -> str:
    return token.decode("utf-8", errors="replace")


def _parse_numstat(
    tokens: Iterator[bytes],
    token: bytes,
) -> tuple[str | None, int, int, bool, bool]:
    value = token.lstrip(b"\r\n")
    if not value:
        return None, 0, 0, False, False
    fields = value.split(b"\t", 2)
    if len(fields) != 3:
        raise RepositoryAnalysisError(
            "Git change statistics could not be parsed.", status_code=503
        )
    additions_token, deletions_token, path_token = fields
    if not path_token:
        try:
            path_token = next(tokens)
        except StopIteration as exc:
            raise RepositoryAnalysisError(
                "Git change statistics were incomplete.", status_code=503
            ) from exc

    normalized_path = _normalize_relative_path(path_token)
    try:
        additions = int(additions_token)
        deletions = int(deletions_token)
        binary = False
    except ValueError:
        additions = 0
        deletions = 0
        binary = True
    return normalized_path, additions, deletions, binary, True


def _apply_commit(
    commit: _Commit,
    file_stats: dict[str, _FileStats],
    directory_stats: dict[str, _DirectoryStats],
    contributors: dict[str, _ContributorStats],
    weekly_counts: Counter[date],
    monthly_counts: Counter[date],
) -> None:
    contributor_key = commit.author_email.strip().casefold() or "unknown"
    contributor = contributors.get(contributor_key)
    if contributor is None:
        contributor = _ContributorStats(name=_safe_author_name(commit.author_name))
        contributors[contributor_key] = contributor
    contributor.commits += 1
    if commit.committed_at is not None:
        if (
            contributor.first_commit_at is None
            or commit.committed_at < contributor.first_commit_at
        ):
            contributor.first_commit_at = commit.committed_at
        if (
            contributor.latest_commit_at is None
            or commit.committed_at > contributor.latest_commit_at
        ):
            contributor.latest_commit_at = commit.committed_at

    touched_directories: set[str] = set()
    for path, (additions, deletions, binary) in commit.changes.items():
        file_stat = file_stats.setdefault(path, _FileStats())
        file_stat.commits += 1
        file_stat.binary = file_stat.binary or binary
        if binary:
            file_stat.statistics_available = False
        else:
            file_stat.additions += additions
            file_stat.deletions += deletions
        if commit.committed_at is not None:
            if file_stat.last_modified is None or commit.committed_at > file_stat.last_modified:
                file_stat.last_modified = commit.committed_at

        contributor.files.add(path)
        directories = _directory_paths(path)
        contributor.directories.update(directory for directory in directories if directory != ".")
        touched_directories.update(directories)

        for directory in directories:
            directory_stat = directory_stats.setdefault(directory, _DirectoryStats())
            directory_stat.files.add(path)
            if binary:
                directory_stat.statistics_available = False
            else:
                directory_stat.additions += additions
                directory_stat.deletions += deletions
            if commit.committed_at is not None:
                if (
                    directory_stat.last_modified is None
                    or commit.committed_at > directory_stat.last_modified
                ):
                    directory_stat.last_modified = commit.committed_at

    contributor.directories.update(
        directory for directory in touched_directories if directory != "."
    )
    for directory in touched_directories:
        directory_stats[directory].commits += 1
    if commit.committed_at is not None:
        committed_date = commit.committed_at.date()
        weekly_counts[_week_start(committed_date)] += 1
        month_start = date(committed_date.year, committed_date.month, 1)
        monthly_counts[month_start] += 1


def _scan_history(
    repo,
    commit_limit: int,
    file_limit: int,
) -> tuple[dict, bool, list[dict]]:
    file_stats: dict[str, _FileStats] = {}
    directory_stats: dict[str, _DirectoryStats] = {}
    contributors: dict[str, _ContributorStats] = {}
    weekly_counts: Counter[date] = Counter()
    monthly_counts: Counter[date] = Counter()
    history: list[dict] = []
    commits_analyzed = 0
    change_entries = 0
    is_truncated = False
    truncation_reasons: set[str] = set()
    current: _Commit | None = None
    pending_new_paths: set[str] = set()

    if not repo.head.is_valid():
        return (
            {
                "commits_analyzed": 0,
                "files": file_stats,
                "directories": directory_stats,
                "contributors": contributors,
                "weekly_counts": weekly_counts,
                "monthly_counts": monthly_counts,
                "first_commit_at": None,
                "latest_commit_at": None,
                "truncation_reasons": set(),
            },
            False,
            history,
        )

    arguments = [
        "log",
        "--all",
        "--root",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--numstat",
        "-z",
        "--diff-merges=first-parent",
        "--format=%H%x00%<(240,trunc)%an%x00%ae%x00%aI%x00%<(240,trunc)%s",
        f"--max-count={commit_limit + 1}",
    ]
    first_commit_at: datetime | None = None
    latest_commit_at: datetime | None = None

    def finish_commit(item: _Commit) -> None:
        nonlocal commits_analyzed, first_commit_at, latest_commit_at, pending_new_paths
        _apply_commit(
            item,
            file_stats,
            directory_stats,
            contributors,
            weekly_counts,
            monthly_counts,
        )
        commits_analyzed += 1
        if item.committed_at is not None:
            if first_commit_at is None or item.committed_at < first_commit_at:
                first_commit_at = item.committed_at
            if latest_commit_at is None or item.committed_at > latest_commit_at:
                latest_commit_at = item.committed_at
        if len(history) < MAX_DIFF_HISTORY:
            history.append(
                {
                    "sha": item.sha[:12],
                    "author": _safe_author_name(item.author_name),
                    "committed_at": item.committed_at,
                    "files_changed": item.files_changed,
                    "message": item.message.splitlines()[0][:240] if item.message else "(no commit message)",
                }
            )

    with _git_stream(repo, arguments) as git:
        tokens = iter(_read_nul_tokens(git.stdout))
        try:
            for token in tokens:
                if _SHA_TOKEN.fullmatch(token):
                    if current is not None:
                        finish_commit(current)
                        current = None
                    if commits_analyzed >= commit_limit:
                        is_truncated = True
                        truncation_reasons.add("history")
                        raise _StopGitStream
                    try:
                        author_name = _decode_header(next(tokens))
                        author_email = _decode_header(next(tokens))
                        committed_at = _parse_timestamp(next(tokens))
                        message = _decode_header(next(tokens)).strip()
                    except StopIteration as exc:
                        raise RepositoryAnalysisError(
                            "Git commit metadata was incomplete.", status_code=503
                        ) from exc
                    current = _Commit(
                        sha=token.decode("ascii"),
                        author_name=author_name,
                        author_email=author_email,
                        committed_at=committed_at,
                        message=message,
                    )
                    pending_new_paths = set()
                    continue

                if current is None:
                    if token.strip(b"\r\n"):
                        raise RepositoryAnalysisError(
                            "Git commit history could not be parsed.", status_code=503
                        )
                    continue

                path, additions, deletions, binary, has_entry = _parse_numstat(tokens, token)
                if not has_entry:
                    continue
                current.files_changed += 1
                change_entries += 1
                if change_entries > MAX_CHANGE_ENTRIES:
                    is_truncated = True
                    truncation_reasons.add("change-entries")
                    raise _StopGitStream
                if path is None:
                    continue
                if (
                    path not in file_stats
                    and path not in current.changes
                    and len(file_stats) + len(pending_new_paths) >= file_limit
                ):
                    is_truncated = True
                    truncation_reasons.add("files")
                    raise _StopGitStream
                if path not in file_stats and path not in current.changes:
                    pending_new_paths.add(path)
                previous = current.changes.get(path)
                if previous is None:
                    current.changes[path] = (additions, deletions, binary)
                else:
                    current.changes[path] = (
                        previous[0] + additions,
                        previous[1] + deletions,
                        previous[2] or binary,
                    )
        except _StopGitStream:
            git.stop()

        if current is not None and not git.stopped_early:
            finish_commit(current)

    result = {
        "commits_analyzed": commits_analyzed,
        "files": file_stats,
        "directories": directory_stats,
        "contributors": contributors,
        "weekly_counts": weekly_counts,
        "monthly_counts": monthly_counts,
        "first_commit_at": first_commit_at,
        "latest_commit_at": latest_commit_at,
        "truncation_reasons": truncation_reasons,
    }
    return result, is_truncated, history


def _tree_data(
    repo,
    directory_stats: dict[str, _DirectoryStats],
    file_stats: dict[str, _FileStats],
    tree_limit: int,
) -> tuple[list[dict], bool, int]:
    root = {
        "id": "dir:.",
        "name": "Repository root",
        "path": ".",
        "type": "directory",
        "parent_id": None,
        "children_count": 0,
        "commits": 0,
        "files_modified": 0,
        "additions": 0,
        "deletions": 0,
        "churn": 0,
        "last_modified": None,
        "statistics_available": True,
    }
    nodes: dict[str, dict] = {".": root}
    tree_truncated = False
    tracked_file_count = 0
    if not repo.head.is_valid():
        return [root], False, 0

    with _git_stream(repo, ["ls-tree", "-r", "-z", "--name-only", "HEAD"]) as git:
        for raw_path in _read_nul_tokens(git.stdout):
            if raw_path:
                tracked_file_count += 1
            path = _normalize_relative_path(raw_path)
            if path is None:
                continue
            is_new_file = path not in nodes
            ancestors = _directory_paths(path)[:-1]
            missing_directories = [
                directory for directory in ancestors if directory not in nodes
            ]
            required = int(is_new_file) + len(missing_directories)
            if len(nodes) + required > tree_limit:
                tree_truncated = True
                continue

            for directory in missing_directories:
                parent_path = directory.rpartition("/")[0] or "."
                node_id = f"dir:{directory}"
                nodes[directory] = {
                    "id": node_id,
                    "name": directory.rpartition("/")[2] or directory,
                    "path": directory,
                    "type": "directory",
                    "parent_id": f"dir:{parent_path}",
                    "children_count": 0,
                    "commits": 0,
                    "files_modified": 0,
                    "additions": 0,
                    "deletions": 0,
                    "churn": 0,
                    "last_modified": None,
                    "statistics_available": True,
                }
                nodes[parent_path]["children_count"] += 1

            parent_path = path.rpartition("/")[0] or "."
            stat = file_stats.get(path)
            statistics_available = stat is None or stat.statistics_available
            additions = stat.additions if stat and statistics_available else 0
            deletions = stat.deletions if stat and statistics_available else 0
            nodes[path] = {
                "id": f"file:{path}",
                "name": path.rpartition("/")[2],
                "path": path,
                "type": "file",
                "parent_id": f"dir:{parent_path}",
                "children_count": 0,
                "commits": stat.commits if stat else 0,
                "files_modified": 0,
                "additions": additions if statistics_available else None,
                "deletions": deletions if statistics_available else None,
                "churn": additions + deletions if statistics_available else None,
                "last_modified": stat.last_modified if stat else None,
                "statistics_available": statistics_available,
            }
            nodes[parent_path]["children_count"] += 1

    for path, node in nodes.items():
        if node["type"] != "directory":
            continue
        stat = directory_stats.get(path)
        if stat is not None:
            node["commits"] = stat.commits
            node["files_modified"] = len(stat.files)
            node["additions"] = stat.additions if stat.statistics_available else None
            node["deletions"] = stat.deletions if stat.statistics_available else None
            node["churn"] = (
                stat.additions + stat.deletions
                if stat.statistics_available
                else None
            )
            node["last_modified"] = stat.last_modified
            node["statistics_available"] = stat.statistics_available

    result = sorted(
        nodes.values(),
        key=lambda node: (
            node["path"].count("/"),
            node["path"].casefold(),
            0 if node["type"] == "directory" else 1,
        ),
    )
    return result, tree_truncated, tracked_file_count


def _file_payload(path: str, stat: _FileStats) -> dict:
    available = stat.statistics_available and not stat.binary
    additions = stat.additions if available else None
    deletions = stat.deletions if available else None
    churn = stat.additions + stat.deletions if available else None
    return {
        "file_path": path,
        "commits": stat.commits,
        "additions": additions,
        "deletions": deletions,
        "churn": churn,
        "last_modified": stat.last_modified,
        "binary": stat.binary,
        "statistics_available": available,
    }


def _directory_payload(path: str, stat: _DirectoryStats) -> dict:
    available = stat.statistics_available
    return {
        "directory_path": path,
        "commits": stat.commits,
        "files_modified": len(stat.files),
        "additions": stat.additions if available else None,
        "deletions": stat.deletions if available else None,
        "churn": stat.additions + stat.deletions if available else None,
        "last_modified": stat.last_modified,
    }


def _add_insight(
    insights: list[dict],
    insight_id: str,
    category: str,
    title: str,
    description: str,
    priority: Literal["info", "attention", "warning"],
    evidence: dict[str, int | float | str],
    related_path: str | None,
    truncated: bool,
    confidence: Literal["low", "medium", "high"] | None = None,
) -> None:
    insights.append(
        {
            "id": insight_id,
            "category": category,
            "title": title,
            "description": description,
            "priority": priority,
            "evidence": evidence,
            "related_path": related_path,
            "confidence": confidence or ("medium" if truncated else "high"),
        }
    )


def _repository_insights(
    directories: list[dict],
    files: list[dict],
    contributors: list[dict],
    weekly_counts: Counter[date],
    first_commit_at: datetime | None,
    latest_commit_at: datetime | None,
    truncated: bool,
) -> list[dict]:
    insights: list[dict] = []

    active_directories = [item for item in directories if item["commits"] > 0]
    total_directory_touches = sum(item["commits"] for item in active_directories)
    if active_directories:
        most_active = min(
            active_directories,
            key=lambda item: (-item["commits"], item["directory_path"].casefold()),
        )
        _add_insight(
            insights,
            "most-active-directory",
            "MOST ACTIVE DIRECTORY",
            "Most active directory",
            f"{most_active['directory_path']} was touched by {most_active['commits']} distinct commits in the analyzed history.",
            "info",
            {"commits": most_active["commits"], "files_modified": most_active["files_modified"]},
            most_active["directory_path"],
            truncated,
        )
    else:
        _add_insight(
            insights,
            "most-active-directory",
            "MOST ACTIVE DIRECTORY",
            "Directory activity unavailable",
            "No directory changes were observed in the analyzed history.",
            "info",
            {"commits": 0, "files_modified": 0},
            None,
            truncated,
            confidence="low",
        )

    if len(active_directories) >= 3 and total_directory_touches:
        hotspot = max(
            active_directories,
            key=lambda item: (item["commits"], item["directory_path"]),
        )
        share = hotspot["commits"] / total_directory_touches
        if hotspot["commits"] >= 3 and share >= 0.4:
            _add_insight(
                insights,
                "directory-hotspot",
                "DIRECTORY HOTSPOT",
                "Changes are concentrated in one directory",
                f"{hotspot['directory_path']} accounts for {share:.0%} of directory commit touches in the analyzed history.",
                "attention",
                {"commits": hotspot["commits"], "directory_touches": total_directory_touches, "share": round(share, 3)},
                hotspot["directory_path"],
                truncated,
            )

    if len(files) >= 5:
        ordered_counts = sorted(item["commits"] for item in files)
        median_commits = ordered_counts[len(ordered_counts) // 2]
        repeated = max(files, key=lambda item: (item["commits"], item["file_path"]))
        if repeated["commits"] >= max(5, median_commits * 2):
            _add_insight(
                insights,
                "repeated-file-modifications",
                "REPEATED FILE MODIFICATIONS",
                "One file has repeated changes",
                f"{repeated['file_path']} changed in {repeated['commits']} distinct commits; the median among analyzed files is {median_commits}.",
                "attention",
                {"commits": repeated["commits"], "median_file_commits": median_commits},
                repeated["file_path"],
                truncated,
            )

    measurable_files = [
        item for item in files if item["statistics_available"] and item["churn"] is not None
    ]
    if len(measurable_files) >= 5:
        churns = sorted(item["churn"] for item in measurable_files)
        median_churn = churns[len(churns) // 2]
        high_churn = max(measurable_files, key=lambda item: (item["churn"], item["file_path"]))
        if high_churn["churn"] >= max(100, median_churn * 2):
            _add_insight(
                insights,
                "high-code-churn",
                "HIGH CODE CHURN",
                "One file has comparatively high line churn",
                f"{high_churn['file_path']} has {high_churn['churn']} line changes; the median among files with available line statistics is {median_churn}. This is a change-volume signal, not a quality assessment.",
                "attention",
                {"churn": high_churn["churn"], "median_file_churn": median_churn},
                high_churn["file_path"],
                truncated,
            )

        deletion = max(
            measurable_files,
            key=lambda item: (item["deletions"] or 0, item["file_path"]),
        )
        deletion_share = (
            deletion["deletions"] / deletion["churn"]
            if deletion["churn"]
            else 0.0
        )
        if deletion["deletions"] >= 100 and deletion_share >= 0.5:
            _add_insight(
                insights,
                "deletion-activity",
                "DELETION ACTIVITY",
                "A file has substantial deletion activity",
                f"{deletion['file_path']} has {deletion['deletions']} deleted lines, {deletion_share:.0%} of its measured churn.",
                "attention",
                {"deletions": deletion["deletions"], "churn": deletion["churn"], "deletion_share": round(deletion_share, 3)},
                deletion["file_path"],
                truncated,
            )

    if contributors:
        leader = contributors[0]
        _add_insight(
            insights,
            "contributor-distribution",
            "CONTRIBUTOR DISTRIBUTION",
            "Contributor commit share",
            f"{leader['name']} authored {leader['commits']} of {sum(item['commits'] for item in contributors)} analyzed commits ({leader['contribution_share']:.1f}%). Commit counts do not measure productivity or code quality.",
            "info",
            {
                "commits": leader["commits"],
                "contributors": len(contributors),
                "share": round(leader["contribution_share"], 2),
            },
            None,
            truncated,
        )
    else:
        _add_insight(
            insights,
            "contributor-distribution",
            "CONTRIBUTOR DISTRIBUTION",
            "Contributor activity unavailable",
            "No commit author activity was observed in the analyzed history.",
            "info",
            {"commits": 0, "contributors": 0},
            None,
            truncated,
            confidence="low",
        )

    activity_trend_added = False
    if first_commit_at is not None and latest_commit_at is not None:
        latest_week = _week_start(latest_commit_at.date())
        current_start = latest_week - timedelta(weeks=11)
        previous_start = current_start - timedelta(weeks=12)
        if _week_start(first_commit_at.date()) <= previous_start:
            current_total = sum(
                weekly_counts[previous_start + timedelta(weeks=index)]
                for index in range(12, 24)
            )
            previous_total = sum(
                weekly_counts[previous_start + timedelta(weeks=index)]
                for index in range(12)
            )
            if previous_total:
                change = ((current_total - previous_total) / previous_total) * 100
                direction = "increased" if change > 0 else "decreased" if change < 0 else "remained unchanged"
                _add_insight(
                    insights,
                    "activity-trend",
                    "ACTIVITY TREND",
                    "Recent commit activity compared with the prior period",
                    f"Commit count {direction} by {abs(change):.0f}% across the latest 12 weeks versus the previous 12 weeks.",
                    "info",
                    {"latest_12_weeks": current_total, "previous_12_weeks": previous_total, "change_percent": round(change, 2)},
                    None,
                    truncated,
                )
                activity_trend_added = True
            else:
                _add_insight(
                    insights,
                    "activity-trend",
                    "ACTIVITY TREND",
                    "Activity trend needs more history",
                    "The prior 12-week window contains no commits, so a percentage comparison is not calculated.",
                    "info",
                    {"latest_12_weeks": current_total, "previous_12_weeks": 0},
                    None,
                    truncated,
                    confidence="low",
                )
                activity_trend_added = True
    if not activity_trend_added:
        _add_insight(
            insights,
            "activity-trend",
            "ACTIVITY TREND",
            "Activity trend needs more history",
            "At least 24 weeks of dated commit history are needed for a comparable activity trend.",
            "info",
            {"latest_12_weeks": 0, "previous_12_weeks": 0},
            None,
            truncated,
            confidence="low",
        )
    initial_insight_order = {
        "activity-trend": 0,
        "contributor-distribution": 1,
        "most-active-directory": 2,
    }
    insights.sort(
        key=lambda item: (
            initial_insight_order.get(item["id"], len(initial_insight_order)),
            item["id"],
        )
    )
    return insights


def analyze_repository_intelligence(
    repo,
    owner: str,
    repository: str,
    *,
    commit_limit: int = DEFAULT_COMMIT_LIMIT,
    file_limit: int = DEFAULT_FILE_LIMIT,
    tree_limit: int = DEFAULT_TREE_LIMIT,
    result_limit: int = DEFAULT_RESULT_LIMIT,
) -> dict:
    """Analyze a cloned repository once and return bounded intelligence data."""
    if not 1 <= commit_limit <= MAX_COMMIT_LIMIT:
        raise ValueError(f"commit_limit must be between 1 and {MAX_COMMIT_LIMIT}.")
    if not 1 <= file_limit <= MAX_FILE_LIMIT:
        raise ValueError(f"file_limit must be between 1 and {MAX_FILE_LIMIT}.")
    if not 1 <= tree_limit <= MAX_TREE_LIMIT:
        raise ValueError(f"tree_limit must be between 1 and {MAX_TREE_LIMIT}.")
    if not 1 <= result_limit <= DEFAULT_RESULT_LIMIT:
        raise ValueError(f"result_limit must be between 1 and {DEFAULT_RESULT_LIMIT}.")

    scanned, history_truncated, history = _scan_history(repo, commit_limit, file_limit)
    files: dict[str, _FileStats] = scanned["files"]
    directory_stats: dict[str, _DirectoryStats] = scanned["directories"]
    contributor_stats: dict[str, _ContributorStats] = scanned["contributors"]
    is_shallow = False
    if repo.head.is_valid():
        try:
            is_shallow = repo.git.rev_parse("--is-shallow-repository").strip() == "true"
        except Exception as exc:
            logger.exception("Unable to verify intelligence history depth.")
            raise RepositoryAnalysisError(
                "Repository history could not be verified.", status_code=503
            ) from exc

    file_payloads = [_file_payload(path, stat) for path, stat in files.items()]
    directory_payloads = [
        _directory_payload(path, stat)
        for path, stat in directory_stats.items()
        if path != "."
    ]
    directories_by_activity = sorted(
        directory_payloads,
        key=lambda item: (-item["commits"], item["directory_path"].casefold()),
    )[:result_limit]
    directories_by_churn = sorted(
        directory_payloads,
        key=lambda item: (-(item["churn"] or 0), -item["commits"], item["directory_path"].casefold()),
    )[:result_limit]
    files_by_frequency = sorted(
        file_payloads,
        key=lambda item: (-item["commits"], -(item["churn"] or 0), item["file_path"].casefold()),
    )[:result_limit]
    measurable_files = [
        item for item in file_payloads
        if item["statistics_available"] and item["churn"] is not None
    ]
    files_by_churn = sorted(
        measurable_files,
        key=lambda item: (-item["churn"], -item["commits"], item["file_path"].casefold()),
    )[:result_limit]
    files_by_deletions = sorted(
        measurable_files,
        key=lambda item: (-(item["deletions"] or 0), -item["commits"], item["file_path"].casefold()),
    )[:result_limit]

    commits_analyzed = scanned["commits_analyzed"]
    all_contributors = [
        {
            "name": contributor.name,
            "commits": contributor.commits,
            "files_modified": len(contributor.files),
            "directories_modified": len(contributor.directories),
            "contribution_share": round(contributor.commits * 100 / commits_analyzed, 2)
            if commits_analyzed
            else 0.0,
            "first_commit_at": contributor.first_commit_at,
            "latest_commit_at": contributor.latest_commit_at,
        }
        for contributor in contributor_stats.values()
    ]
    all_contributors.sort(key=lambda item: (-item["commits"], item["name"].casefold()))
    contributors = all_contributors[:result_limit]

    tree, tree_truncated, tracked_file_count = _tree_data(
        repo, directory_stats, files, tree_limit
    )
    truncation_reasons = scanned["truncation_reasons"]
    if is_shallow:
        truncation_reasons.add("history")
    if tree_truncated:
        truncation_reasons.add("tree")

    shallow = is_shallow or history_truncated
    limitations = [
        "Commit and file statistics cover the analyzed history only; generated/vendor paths are excluded.",
        "Merge commits are compared with their first parent; rename detection is disabled and renames appear as old-path deletions and new-path additions.",
        "Binary file line statistics are unavailable and are excluded from churn rankings.",
    ]
    if shallow:
        limitations.append(f"History analysis was limited to at most {commit_limit:,} commits.")
    if "files" in truncation_reasons:
        limitations.append(f"Changed-file analysis stopped at the {file_limit:,}-file limit.")
    if "change-entries" in truncation_reasons:
        limitations.append(f"Change processing was bounded to {MAX_CHANGE_ENTRIES:,} file-change entries.")
    if tree_truncated:
        limitations.append(f"Repository tree output was limited to {tree_limit:,} nodes.")

    is_truncated = bool(truncation_reasons)
    first_commit_at = scanned["first_commit_at"]
    latest_commit_at = scanned["latest_commit_at"]
    weekly_activity, weekly_activity_limited = _bounded_weekly_activity(
        scanned["weekly_counts"], first_commit_at, latest_commit_at
    )
    monthly_activity, monthly_activity_limited = _bounded_monthly_activity(
        scanned["monthly_counts"], first_commit_at, latest_commit_at
    )
    if weekly_activity_limited or monthly_activity_limited:
        limitations.append(
            "Activity periods are capped to the latest "
            f"{MAX_WEEKLY_PERIODS} weeks and {MAX_MONTHLY_PERIODS} months."
        )
        is_truncated = True
    if sum(scanned["weekly_counts"].values()) < commits_analyzed:
        limitations.append(
            "Activity periods exclude commits whose timestamps could not be parsed."
        )
    if len(all_contributors) > result_limit:
        limitations.append(
            f"Contributor lists are limited to the top {result_limit} contributors."
        )
    if len(file_payloads) > result_limit or len(directory_payloads) > result_limit:
        limitations.append(
            f"Ranked file and directory lists show at most {result_limit} entries each."
        )
    if commits_analyzed > MAX_DIFF_HISTORY:
        limitations.append(
            f"Recent commit history includes at most {MAX_DIFF_HISTORY} records."
        )

    total_additions = sum(
        stat.additions for stat in files.values() if stat.statistics_available
    )
    total_deletions = sum(
        stat.deletions for stat in files.values() if stat.statistics_available
    )
    insights = _repository_insights(
        directory_payloads,
        file_payloads,
        all_contributors,
        scanned["weekly_counts"],
        scanned["first_commit_at"],
        scanned["latest_commit_at"],
        is_truncated,
    )
    timeline_contributors = [
        {
            "name": item["name"],
            "commit_count": item["commits"],
            "first_commit_at": item["first_commit_at"],
            "latest_commit_at": item["latest_commit_at"],
            "contribution_percentage": item["contribution_share"],
        }
        for item in all_contributors
        if item["first_commit_at"] is not None and item["latest_commit_at"] is not None
    ]
    timeline_history = sorted(
        (
            {
                "sha": item["sha"],
                "message": item["message"],
                "author": item["author"],
                "committed_at": item["committed_at"],
                "files_changed": item["files_changed"],
            }
            for item in history
            if item["committed_at"] is not None
        ),
        key=lambda item: item["committed_at"],
    )
    branch_refs = (
        [
            ref
            for ref in repo.remotes.origin.refs
            if ref.name.rsplit("/", 1)[-1] != "HEAD"
        ]
        if repo.remotes
        else []
    )
    branch_count = len(branch_refs) if branch_refs else int(repo.head.is_valid())
    return {
        "owner": owner,
        "repository": repository,
        "analyzed_at": datetime.now(timezone.utc),
        "analysis": {
            "commits_analyzed": commits_analyzed,
            "files_analyzed": len(files),
            "directories_analyzed": len(directory_payloads),
            "is_truncated": is_truncated,
            "limitations": limitations,
        },
        "summary": {
            "total_additions": total_additions,
            "total_deletions": total_deletions,
            "total_churn": total_additions + total_deletions,
            "modified_files": len(files),
            "active_directories": len(directory_payloads),
        },
        "directories": directories_by_activity,
        "directories_by_churn": directories_by_churn,
        "files_by_frequency": files_by_frequency,
        "files_by_churn": files_by_churn,
        "files_by_deletions": files_by_deletions,
        "contributors": contributors,
        "repository_tree": tree,
        "insights": insights,
        "timeline": {
            "default_branch": _get_default_branch(repo),
            "total_commits": commits_analyzed,
            "contributor_count": len(all_contributors),
            "tracked_file_count": tracked_file_count,
            "branch_count": branch_count,
            "first_commit_at": first_commit_at,
            "latest_commit_at": latest_commit_at,
            "weekly_activity": weekly_activity,
            "monthly_activity": monthly_activity,
            "contributor_activity": timeline_contributors[:result_limit],
            "commit_history": timeline_history,
        },
    }

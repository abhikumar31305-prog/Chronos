from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.main as main
import app.services.github_analyzer as github_analyzer


def _stub_clone_process(monkeypatch, returncode: int = 0, diagnostic: bytes = b"") -> None:
    def start_process(*_args, **kwargs):
        if diagnostic:
            kwargs["stderr"].write(diagnostic)
        return SimpleNamespace(returncode=returncode, poll=lambda: returncode)

    monkeypatch.setattr(github_analyzer.subprocess, "Popen", start_process)


class FakeCommit:
    def __init__(self, sha, name, email, committed_at, message="change") -> None:
        self.hexsha = sha * 40
        self.author = SimpleNamespace(name=name, email=email)
        self.committed_datetime = committed_at
        self.message = message
        self.stats = SimpleNamespace(
            total={"files": 1, "insertions": 2, "deletions": 0},
            files={},
        )


class FakeRepo:
    def __init__(self, commits) -> None:
        self.commits = commits
        self.head = SimpleNamespace(is_valid=lambda: bool(commits))
        self.git = SimpleNamespace(
            symbolic_ref=lambda _ref: "refs/remotes/origin/main",
            ls_tree=lambda *_args: "src/main.py",
            rev_parse=lambda *_args: "false",
        )
        self.remotes = []
        self.closed = False

    def iter_commits(self, *_args, **_kwargs):
        return iter(self.commits)

    def close(self) -> None:
        self.closed = True

def _commit(sha, name, email, year, month, day, hour=12):
    return FakeCommit(
        sha,
        name,
        email,
        datetime(year, month, day, hour, tzinfo=timezone.utc),
        f"Commit {sha}",
    )


def test_weekly_and_monthly_activity_fill_missing_periods_and_sort_history() -> None:
    repo = FakeRepo(
        [
            _commit("c", "Bob", "bob@example.com", 2024, 3, 1),
            _commit("b", "Alice Updated", "alice@example.COM", 2024, 1, 15),
            _commit("a", "Alice", "Alice@Example.com", 2024, 1, 1),
        ]
    )

    result = github_analyzer._analyze_open_repository(
        repo, "octocat", "Hello-World", include_timeline=True
    )

    assert [item["commit_count"] for item in result["weekly_activity"]] == [
        1, 0, 1, 0, 0, 0, 0, 0, 1
    ]
    assert [item["commit_count"] for item in result["monthly_activity"]] == [2, 0, 1]
    assert [item["sha"] for item in result["commit_history"]] == ["aaaaaaaaaaaa", "bbbbbbbbbbbb", "cccccccccccc"]
    assert result["total_commits"] == 3
    assert result["first_commit_at"] == datetime(2024, 1, 1, 12, tzinfo=timezone.utc)
    assert result["latest_commit_at"] == datetime(2024, 3, 1, 12, tzinfo=timezone.utc)


def test_contributors_group_case_insensitive_emails_without_exposing_emails() -> None:
    repo = FakeRepo(
        [
            _commit("b", "Alice Updated", "ALICE@example.com", 2024, 1, 2),
            _commit("a", "Alice", "alice@Example.COM", 2024, 1, 1),
            _commit("c", "Bob", "bob@example.com", 2024, 1, 3),
        ]
    )

    result = github_analyzer._analyze_open_repository(
        repo, "octocat", "Hello-World", include_timeline=True
    )
    contributors = result["contributor_activity"]

    assert [item["commit_count"] for item in contributors] == [2, 1]
    assert contributors[0]["contribution_percentage"] == 66.67
    assert contributors[1]["contribution_percentage"] == 33.33
    assert contributors[0]["name"] == "Alice Updated"
    assert "alice@example.com" not in str(contributors).casefold()


def test_empty_repository_has_empty_activity_and_null_commit_dates() -> None:
    result = github_analyzer._analyze_open_repository(
        FakeRepo([]), "octocat", "empty", include_timeline=True
    )

    assert result["total_commits"] == 0
    assert result["first_commit_at"] is None
    assert result["latest_commit_at"] is None
    assert result["weekly_activity"] == []
    assert result["monthly_activity"] == []
    assert result["contributor_activity"] == []
    assert result["commit_history"] == []


def test_single_commit_has_one_week_month_and_full_contributor_share() -> None:
    result = github_analyzer._analyze_open_repository(
        FakeRepo([_commit("a", "Ada", "ada@example.com", 2024, 2, 29)]),
        "octocat",
        "single",
        include_timeline=True,
    )

    assert len(result["weekly_activity"]) == 1
    assert len(result["monthly_activity"]) == 1
    assert result["contributor_activity"][0]["contribution_percentage"] == 100.0
    assert result["commit_history"][0]["files_changed"] == 1


def test_commit_times_are_normalized_to_utc_before_aggregation() -> None:
    non_utc_time = datetime(2024, 1, 8, 2, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    result = github_analyzer._analyze_open_repository(
        FakeRepo([FakeCommit("a", "Ada", "ada@example.com", non_utc_time)]),
        "octocat",
        "timezone",
        include_timeline=True,
    )

    assert result["first_commit_at"] == datetime(2024, 1, 7, 20, 30, tzinfo=timezone.utc)
    assert result["weekly_activity"][0]["period_start"].isoformat() == "2024-01-01"


def test_timeline_rejects_histories_over_the_configured_commit_limit(monkeypatch) -> None:
    monkeypatch.setattr(github_analyzer, "MAX_TIMELINE_COMMITS", 1)
    repo = FakeRepo(
        [
            _commit("b", "Ada", "ada@example.com", 2024, 1, 2),
            _commit("a", "Ada", "ada@example.com", 2024, 1, 1),
        ]
    )

    with pytest.raises(github_analyzer.RepositoryAnalysisError) as error:
        github_analyzer._analyze_open_repository(
            repo, "octocat", "large", include_timeline=True
        )

    assert error.value.status_code == 413


def test_timeline_api_returns_utc_analytics_without_author_emails(monkeypatch) -> None:
    result = github_analyzer._analyze_open_repository(
        FakeRepo(
            [
                _commit("b", "Ada", "ada@example.com", 2024, 1, 2),
                _commit("a", "Ada", "ada@example.com", 2024, 1, 1),
            ]
        ),
        "octocat",
        "Hello-World",
        include_timeline=True,
    )
    monkeypatch.setattr(main, "analyze_github_repository_timeline", lambda *_args: result)

    response = TestClient(main.app).get(
        "/api/v1/repositories/octocat/Hello-World/timeline"
    )

    assert response.status_code == 200
    data = response.json()
    assert data["total_commits"] == 2
    assert data["weekly_activity"][0]["period_start"] == "2024-01-01"
    assert data["contributor_activity"][0]["commit_count"] == 2
    assert data["commit_history"][0]["sha"] == "aaaaaaaaaaaa"
    assert "ada@example.com" not in response.text


def test_timeline_closes_repo_before_removing_temporary_directory(monkeypatch) -> None:
    original_factory = github_analyzer.tempfile.TemporaryDirectory
    repo = FakeRepo([])
    temp_paths = []

    class TrackedDirectory:
        def __init__(self) -> None:
            self.directory = original_factory(prefix="chronos_repo_")
            self.path = None

        def __enter__(self) -> str:
            self.path = self.directory.__enter__()
            temp_paths.append(self.path)
            return self.path

        def __exit__(self, *exc_info) -> bool:
            assert repo.closed
            return self.directory.__exit__(*exc_info)

    monkeypatch.setattr(
        github_analyzer.tempfile, "TemporaryDirectory", lambda **_kwargs: TrackedDirectory()
    )
    _stub_clone_process(monkeypatch)
    monkeypatch.setattr(github_analyzer, "Repo", lambda _path: repo)

    result = github_analyzer.analyze_github_repository_timeline("octocat", "empty")

    assert result["total_commits"] == 0
    assert repo.closed
    assert temp_paths and not Path(temp_paths[0]).exists()


def test_timeline_route_rejects_invalid_identifiers_before_cloning(monkeypatch) -> None:
    def unexpected_clone(*args, **kwargs):
        raise AssertionError("Invalid identifiers must not trigger cloning")

    monkeypatch.setattr(github_analyzer.subprocess, "Popen", unexpected_clone)
    response = TestClient(main.app).get(
        "/api/v1/repositories/invalid%20owner/repository/timeline"
    )

    assert response.status_code == 422
    assert "string_pattern_mismatch" in response.text


def test_nonexistent_repository_returns_safe_not_found_and_preserves_analysis_api(monkeypatch) -> None:
    original_factory = github_analyzer.tempfile.TemporaryDirectory
    temp_paths = []

    class TrackedDirectory:
        def __init__(self) -> None:
            self.directory = original_factory(prefix="chronos_repo_")
            self.path = None

        def __enter__(self) -> str:
            self.path = self.directory.__enter__()
            temp_paths.append(self.path)
            return self.path

        def __exit__(self, *exc_info) -> bool:
            return self.directory.__exit__(*exc_info)

    monkeypatch.setattr(
        github_analyzer.tempfile, "TemporaryDirectory", lambda **_kwargs: TrackedDirectory()
    )
    _stub_clone_process(
        monkeypatch,
        returncode=128,
        diagnostic=b"fatal: repository not found at C:\\private\\server",
    )
    response = TestClient(main.app).get(
        "/api/v1/repositories/octocat/not-a-real-repository/timeline"
    )

    assert response.status_code == 404
    assert "not publicly accessible" in response.json()["detail"]
    assert "C:\\private\\server" not in response.text
    assert temp_paths and not Path(temp_paths[0]).exists()


def test_existing_analysis_endpoint_keeps_its_response_shape(monkeypatch) -> None:
    base_result = {
        "repository_url": "https://github.com/octocat/Hello-World",
        "owner": "octocat",
        "repository": "Hello-World",
        "default_branch": "master",
        "total_commits": 1,
        "contributor_count": 1,
        "tracked_file_count": 1,
        "branch_count": 1,
        "analyzed_at": datetime(2024, 1, 1, tzinfo=timezone.utc),
        "recent_commits": [],
        "top_contributors": [],
        "most_changed_files": [],
        "weekly_activity": [{"period_start": "2024-01-01", "commit_count": 1}],
    }
    monkeypatch.setattr(main, "analyze_github_repository", lambda _url: base_result)

    response = TestClient(main.app).post(
        "/api/v1/repositories/analyze",
        json={"repo_url": "https://github.com/octocat/Hello-World"},
    )

    assert response.status_code == 200
    assert set(response.json()) == {
        "repository_url",
        "owner",
        "repository",
        "default_branch",
        "total_commits",
        "contributor_count",
        "tracked_file_count",
        "branch_count",
        "analyzed_at",
        "recent_commits",
        "top_contributors",
        "most_changed_files",
    }

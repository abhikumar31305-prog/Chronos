import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient
from git import Repo

import app.main as main
import app.services.github_analyzer as github_analyzer
from app.services import repository_intelligence as intelligence


def _git(root: Path, *arguments: str, env: dict | None = None) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *arguments],
        capture_output=True,
        check=True,
        text=True,
        env=env,
    )
    return result.stdout.strip()


def _stub_clone_process(monkeypatch, returncode: int = 0, diagnostic: bytes = b"") -> None:
    def start_process(*_args, **kwargs):
        if diagnostic:
            kwargs["stderr"].write(diagnostic)
        return SimpleNamespace(returncode=returncode, poll=lambda: returncode)

    monkeypatch.setattr(github_analyzer.subprocess, "Popen", start_process)


def _commit(
    root: Path,
    files: dict[str, str | bytes],
    *,
    name: str,
    email: str,
    timestamp: str,
    message: str,
) -> None:
    for path, content in files.items():
        file_path = root / path
        file_path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            file_path.write_bytes(content)
        else:
            file_path.write_text(content, encoding="utf-8")
    _git(root, "add", "-A")
    env = os.environ.copy()
    env["GIT_AUTHOR_DATE"] = timestamp
    env["GIT_COMMITTER_DATE"] = timestamp
    _git(
        root,
        "-c",
        "user.name=Chronos Test",
        "-c",
        "user.email=chronos-test@example.com",
        "commit",
        "--quiet",
        "--allow-empty",
        "--author",
        f"{name} <{email}>",
        "-m",
        message,
        env=env,
    )


def _repository(root: Path) -> Repo:
    _git(root, "init", "--quiet")
    return Repo(root)


def test_intelligence_aggregates_nested_directories_and_casefolded_contributors(tmp_path) -> None:
    repo = _repository(tmp_path)
    _commit(
        tmp_path,
        {"src/core/main.py": "one\ntwo\n"},
        name="Alice",
        email="Alice@Example.com",
        timestamp="2024-01-02T12:00:00+00:00",
        message="initial implementation",
    )
    _commit(
        tmp_path,
        {"src/core/main.py": "one\ntwo\nthree\n"},
        name="Alice Updated",
        email="alice@example.COM",
        timestamp="2024-01-16T12:00:00+00:00",
        message="extend implementation",
    )
    _commit(
        tmp_path,
        {"docs/readme.md": "documentation\n"},
        name="Bob",
        email="bob@example.com",
        timestamp="2024-03-05T12:00:00+00:00",
        message="add documentation",
    )

    result = intelligence.analyze_repository_intelligence(
        repo, "octocat", "Hello-World"
    )

    assert result["analysis"]["commits_analyzed"] == 3
    assert result["timeline"]["weekly_activity"][0]["period_start"].isoformat() == "2024-01-01"
    assert result["timeline"]["monthly_activity"][1]["commit_count"] == 0
    assert result["timeline"]["monthly_activity"][2]["period_start"].isoformat() == "2024-03-01"
    assert [item["sha"] for item in result["timeline"]["commit_history"]] == [
        item["sha"] for item in sorted(
            result["timeline"]["commit_history"],
            key=lambda item: item["committed_at"],
        )
    ]
    assert result["timeline"]["contributor_count"] == 2
    insight_ids = {item["id"] for item in result["insights"]}
    assert {
        "activity-trend",
        "contributor-distribution",
        "most-active-directory",
    }.issubset(insight_ids)
    assert [item["id"] for item in result["insights"][:3]] == [
        "activity-trend",
        "contributor-distribution",
        "most-active-directory",
    ]
    alice = next(item for item in result["contributors"] if item["name"] == "Alice Updated")
    assert alice["commits"] == 2
    assert alice["contribution_share"] == 66.67
    assert "alice@example.com" not in str(result).casefold()
    assert result["summary"]["total_additions"] == 4

    nodes = {item["path"]: item for item in result["repository_tree"]}
    assert nodes["src"]["children_count"] == 1
    assert nodes["src/core"]["children_count"] == 1
    assert nodes["src/core/main.py"]["commits"] == 2
    assert nodes["src/core"]["commits"] == 2
    assert result["timeline"]["tracked_file_count"] == 2
    repo.close()


def test_intelligence_handles_empty_and_single_commit_repositories(tmp_path) -> None:
    empty_path = tmp_path / "empty"
    empty_path.mkdir()
    empty_repo = _repository(empty_path)

    empty = intelligence.analyze_repository_intelligence(
        empty_repo, "octocat", "empty"
    )
    assert empty["analysis"]["commits_analyzed"] == 0
    assert empty["timeline"]["weekly_activity"] == []
    assert empty["timeline"]["monthly_activity"] == []
    assert empty["timeline"]["commit_history"] == []
    assert len(empty["repository_tree"]) == 1
    empty_repo.close()

    single_path = tmp_path / "single"
    single_path.mkdir()
    single_repo = _repository(single_path)
    _commit(
        single_path,
        {"main.py": "print('hello')\n"},
        name="Ada",
        email="ada@example.com",
        timestamp="2024-02-29T12:00:00+00:00",
        message="first commit",
    )

    single = intelligence.analyze_repository_intelligence(
        single_repo, "octocat", "single"
    )
    assert single["timeline"]["total_commits"] == 1
    assert len(single["timeline"]["weekly_activity"]) == 1
    assert single["timeline"]["contributor_activity"][0]["contribution_percentage"] == 100
    assert single["timeline"]["commit_history"][0]["message"] == "first commit"
    single_repo.close()


def test_intelligence_handles_binary_and_renamed_files_without_false_churn(tmp_path) -> None:
    repo = _repository(tmp_path)
    _commit(
        tmp_path,
        {"assets/image.bin": b"\x00\x01\x02", "src/old.py": "a\nb\n"},
        name="Ada",
        email="ada@example.com",
        timestamp="2024-01-01T12:00:00+00:00",
        message="add assets",
    )
    (tmp_path / "src" / "old.py").rename(tmp_path / "src" / "new.py")
    _commit(
        tmp_path,
        {},
        name="Ada",
        email="ada@example.com",
        timestamp="2024-01-02T12:00:00+00:00",
        message="rename source file",
    )

    result = intelligence.analyze_repository_intelligence(
        repo, "octocat", "binary-renamed"
    )
    files = {item["file_path"]: item for item in result["files_by_frequency"]}

    assert files["assets/image.bin"]["binary"] is True
    assert files["assets/image.bin"]["churn"] is None
    assert "src/new.py" in files
    assert "src/old.py" in files
    assert files["src/old.py"]["deletions"] == 2
    assert files["src/new.py"]["additions"] == 2
    repo.close()


def test_limits_are_reported_and_tree_contains_only_bounded_nodes(tmp_path) -> None:
    repo = _repository(tmp_path)
    _commit(
        tmp_path,
        {"a/one.py": "one\n", "b/two.py": "two\n", "root.py": "root\n"},
        name="Ada",
        email="ada@example.com",
        timestamp="2024-01-01T12:00:00+00:00",
        message="add files",
    )
    _commit(
        tmp_path,
        {"root.py": "root changed\n"},
        name="Ada",
        email="ada@example.com",
        timestamp="2024-01-02T12:00:00+00:00",
        message="change root",
    )

    history_limited = intelligence.analyze_repository_intelligence(
        repo,
        "octocat",
        "bounded",
        commit_limit=1,
        file_limit=10,
        tree_limit=2,
    )

    assert history_limited["analysis"]["commits_analyzed"] == 1
    assert history_limited["analysis"]["is_truncated"] is True
    assert len(history_limited["repository_tree"]) <= 2
    assert any("History analysis" in item for item in history_limited["analysis"]["limitations"])
    assert any("tree output" in item for item in history_limited["analysis"]["limitations"])

    file_limited = intelligence.analyze_repository_intelligence(
        repo, "octocat", "bounded", file_limit=1
    )
    assert any("Changed-file analysis" in item for item in file_limited["analysis"]["limitations"])
    repo.close()


def test_activity_periods_are_zero_filled_and_bounded_for_extreme_dates() -> None:
    first = datetime(1, 1, 1, tzinfo=timezone.utc)
    latest = datetime(2024, 3, 5, tzinfo=timezone.utc)
    weekly, weekly_limited = intelligence._bounded_weekly_activity(
        intelligence.Counter({date(2024, 3, 4): 2}), first, latest
    )
    monthly, monthly_limited = intelligence._bounded_monthly_activity(
        intelligence.Counter({date(2024, 3, 1): 2}), first, latest
    )

    assert weekly_limited and len(weekly) == intelligence.MAX_WEEKLY_PERIODS
    assert weekly[-1]["commit_count"] == 2
    assert weekly[0]["commit_count"] == 0
    assert monthly_limited and len(monthly) == intelligence.MAX_MONTHLY_PERIODS
    assert monthly[-1]["commit_count"] == 2
    assert monthly[0]["commit_count"] == 0


def test_intelligence_endpoint_validates_identifiers_and_serializes_response(monkeypatch, tmp_path) -> None:
    repo = _repository(tmp_path)
    _commit(
        tmp_path,
        {"src/main.py": "line\n"},
        name="Ada",
        email="ada@example.com",
        timestamp="2024-01-01T12:00:00+00:00",
        message="initial",
    )
    result = intelligence.analyze_repository_intelligence(
        repo, "octocat", "Hello-World"
    )
    repo.close()
    monkeypatch.setattr(
        main, "analyze_github_repository_intelligence", lambda *_args: result
    )

    client = TestClient(main.app)
    invalid = client.get(
        "/api/v1/repositories/invalid%20owner/repository/intelligence"
    )
    response = client.get(
        "/api/v1/repositories/octocat/Hello-World/intelligence"
    )

    assert invalid.status_code == 422
    assert response.status_code == 200, response.text
    assert response.json()["timeline"]["total_commits"] == 1
    assert response.json()["repository_tree"][1]["path"] == "src"
    assert "ada@example.com" not in response.text


def test_nonexistent_intelligence_repository_returns_safe_not_found(monkeypatch) -> None:
    def missing_repository(*_args):
        raise github_analyzer.RepositoryAnalysisError(
            "GitHub repository was not found or is not publicly accessible.",
            status_code=404,
        )

    monkeypatch.setattr(main, "analyze_github_repository_intelligence", missing_repository)
    response = TestClient(main.app).get(
        "/api/v1/repositories/octocat/does-not-exist/intelligence"
    )

    assert response.status_code == 404
    assert "not publicly accessible" in response.json()["detail"]
    assert "C:\\" not in response.text


def test_nonexistent_clone_cleans_temp_directory_and_hides_git_output(monkeypatch) -> None:
    original_factory = github_analyzer.tempfile.TemporaryDirectory
    temp_paths = []

    class TrackedDirectory:
        def __init__(self, **kwargs) -> None:
            self.directory = original_factory(**kwargs)

        def __enter__(self) -> str:
            path = self.directory.__enter__()
            temp_paths.append(path)
            return path

        def __exit__(self, *exc_info) -> bool | None:
            return self.directory.__exit__(*exc_info)

    monkeypatch.setattr(
        github_analyzer.tempfile,
        "TemporaryDirectory",
        lambda **kwargs: TrackedDirectory(**kwargs),
    )
    _stub_clone_process(
        monkeypatch,
        returncode=128,
        diagnostic=b"fatal: repository not found at C:\\private\\server",
    )

    with pytest.raises(github_analyzer.RepositoryAnalysisError) as error:
        github_analyzer.analyze_github_repository_intelligence(
            "octocat", "does-not-exist"
        )

    assert error.value.status_code == 404
    assert "C:\\private\\server" not in str(error.value)
    assert temp_paths and not Path(temp_paths[0]).exists()


@pytest.mark.parametrize("fail_analysis", [False, True])
def test_intelligence_clone_closes_repository_before_temporary_cleanup(
    monkeypatch, tmp_path, fail_analysis
) -> None:
    class TrackedDirectory:
        def __init__(self, **_kwargs) -> None:
            self.path = tmp_path / "clone"
            self.path.mkdir()

        def __enter__(self) -> str:
            return str(self.path)

        def __exit__(self, *_exc_info) -> bool:
            assert repo.closed
            for child in self.path.iterdir():
                child.unlink()
            self.path.rmdir()
            return False

    class ClosableRepo:
        closed = False

        def close(self) -> None:
            self.closed = True

    repo = ClosableRepo()
    monkeypatch.setattr(
        github_analyzer.tempfile, "TemporaryDirectory", TrackedDirectory
    )
    _stub_clone_process(monkeypatch)
    monkeypatch.setattr(github_analyzer, "Repo", lambda _path: repo)
    if fail_analysis:
        monkeypatch.setattr(
            intelligence,
            "analyze_repository_intelligence",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("analysis failed")),
        )
    else:
        monkeypatch.setattr(
            intelligence,
            "analyze_repository_intelligence",
            lambda *_args, **_kwargs: {"ok": True},
        )

    if fail_analysis:
        with pytest.raises(RuntimeError, match="analysis failed"):
            github_analyzer.analyze_github_repository_intelligence(
                "octocat", "Hello-World"
            )
    else:
        assert github_analyzer.analyze_github_repository_intelligence(
            "octocat", "Hello-World"
        ) == {"ok": True}
    assert repo.closed
    assert not (tmp_path / "clone").exists()

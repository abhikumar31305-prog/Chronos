import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app.services.github_analyzer as github_analyzer
from app.main import app
from app.services.github_analyzer import RepositoryAnalysisError


class StubRepo:
    def __init__(self, path: Path) -> None:
        self.head = SimpleNamespace(is_valid=lambda: False)
        self.git = SimpleNamespace(
            symbolic_ref=lambda _ref: "refs/remotes/origin/main",
        )
        self.remotes = []
        self.working_dir = str(path)
        self.closed = False

    def close(self) -> None:
        self.closed = True


class TrackingTemporaryDirectory:
    def __init__(
        self,
        original_factory,
        repo_provider=None,
        path_sink=None,
        fail_cleanup: bool = False,
    ) -> None:
        self._directory = original_factory(prefix="chronos_repo_")
        self._repo_provider = repo_provider
        self._path_sink = path_sink
        self._fail_cleanup = fail_cleanup
        self.path = None

    def __enter__(self) -> str:
        self.path = self._directory.__enter__()
        if self._path_sink is not None:
            self._path_sink.append(self.path)
        return self.path

    def __exit__(self, *exc_info) -> bool:
        if self._repo_provider is not None:
            assert self._repo_provider().closed
        result = self._directory.__exit__(*exc_info)
        if self._fail_cleanup:
            raise PermissionError(5, "Access is denied", self.path)
        return result


class StubProcess:
    def __init__(self, returncode=0) -> None:
        self.returncode = returncode

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        self.returncode = 1

    def kill(self):
        self.returncode = 1


def _stub_clone(monkeypatch) -> None:
    monkeypatch.setattr(
        github_analyzer.subprocess,
        "Popen",
        lambda *args, **kwargs: StubProcess(),
    )


def test_repository_is_closed_before_successful_temporary_directory_cleanup(monkeypatch) -> None:
    original_factory = github_analyzer.tempfile.TemporaryDirectory
    repo_holder = []
    temp_directories = []

    def make_repo(path: Path) -> StubRepo:
        repo = StubRepo(path)
        repo_holder.append(repo)
        return repo

    def make_temp_directory(*args, **kwargs):
        directory = TrackingTemporaryDirectory(
            original_factory, repo_provider=lambda: repo_holder[0]
        )
        temp_directories.append(directory)
        return directory

    _stub_clone(monkeypatch)
    monkeypatch.setattr(github_analyzer, "Repo", make_repo)
    monkeypatch.setattr(github_analyzer.tempfile, "TemporaryDirectory", make_temp_directory)
    original_cwd = os.getcwd()

    result = github_analyzer.analyze_github_repository("https://github.com/octocat/Hello-World")

    assert result["total_commits"] == 0
    assert result["repository_url"] == "https://github.com/octocat/Hello-World"
    assert repo_holder[0].closed
    assert not Path(temp_directories[0].path).exists()
    assert os.getcwd() == original_cwd


def test_repository_is_closed_and_temp_directory_removed_after_analysis_failure(monkeypatch) -> None:
    original_factory = github_analyzer.tempfile.TemporaryDirectory
    repo_holder = []
    temp_paths = []

    def make_repo(path: Path) -> StubRepo:
        repo = StubRepo(path)
        repo_holder.append(repo)
        return repo

    def fail_analysis(*args):
        raise OSError("analysis read failed")

    _stub_clone(monkeypatch)
    monkeypatch.setattr(github_analyzer, "Repo", make_repo)
    monkeypatch.setattr(github_analyzer, "_analyze_open_repository", fail_analysis)
    monkeypatch.setattr(
        github_analyzer.tempfile,
        "TemporaryDirectory",
        lambda *args, **kwargs: TrackingTemporaryDirectory(
            original_factory,
            repo_provider=lambda: repo_holder[0],
            path_sink=temp_paths,
        ),
    )

    with pytest.raises(RepositoryAnalysisError) as error:
        github_analyzer.analyze_github_repository("https://github.com/octocat/Hello-World")

    assert error.value.status_code == 503
    assert repo_holder[0].closed
    assert temp_paths and not Path(temp_paths[0]).exists()


def test_clone_failure_does_not_expose_raw_git_output_or_leave_temp_directory(monkeypatch) -> None:
    original_factory = github_analyzer.tempfile.TemporaryDirectory
    temp_paths = []

    def make_temp_directory(*args, **kwargs):
        return TrackingTemporaryDirectory(original_factory, path_sink=temp_paths)

    monkeypatch.setattr(github_analyzer.tempfile, "TemporaryDirectory", make_temp_directory)
    monkeypatch.setattr(
        github_analyzer.subprocess,
        "Popen",
        lambda *args, **kwargs: StubProcess(returncode=128),
    )

    try:
        github_analyzer.analyze_github_repository("https://github.com/octocat/not-a-repository")
    except RepositoryAnalysisError as exc:
        assert "C:\\private\\server" not in str(exc)
        assert "could not be cloned" in str(exc)
    else:
        raise AssertionError("Expected a failed clone to raise RepositoryAnalysisError")

    assert temp_paths
    assert not Path(temp_paths[0]).exists()


def test_clone_size_limit_is_checked_after_git_exits(monkeypatch, tmp_path) -> None:
    clone_path = tmp_path / "repository"
    pack_directory = clone_path / ".git" / "objects" / "pack"
    pack_directory.mkdir(parents=True)
    (pack_directory / "pack-large.pack").write_bytes(b"x" * (1024 * 1024 + 1))
    monkeypatch.setenv("MAX_REPOSITORY_SIZE_MB", "1")
    monkeypatch.setattr(
        github_analyzer.subprocess,
        "Popen",
        lambda *args, **kwargs: StubProcess(returncode=0),
    )

    with pytest.raises(RepositoryAnalysisError) as error:
        github_analyzer._run_clone(["git", "clone"], clone_path)

    assert error.value.status_code == 413
    assert "clone-size limit" in str(error.value)


def test_cleanup_failure_returns_safe_503_instead_of_500(monkeypatch) -> None:
    original_factory = github_analyzer.tempfile.TemporaryDirectory
    repo_holder = []

    def make_repo(path: Path) -> StubRepo:
        repo = StubRepo(path)
        repo_holder.append(repo)
        return repo

    _stub_clone(monkeypatch)
    monkeypatch.setattr(github_analyzer, "Repo", make_repo)
    monkeypatch.setattr(
        github_analyzer.tempfile,
        "TemporaryDirectory",
        lambda *args, **kwargs: TrackingTemporaryDirectory(
            original_factory,
            repo_provider=lambda: repo_holder[0],
            fail_cleanup=True,
        ),
    )

    response = TestClient(app).post(
        "/api/v1/repositories/analyze",
        json={"repo_url": "https://github.com/octocat/Hello-World"},
    )

    assert response.status_code == 503
    assert "C:\\Users" not in response.text
    assert "filesystem error" in response.json()["detail"]
    assert repo_holder[0].closed


def test_empty_and_invalid_urls_are_rejected_without_cloning(monkeypatch) -> None:
    def unexpected_clone(*args, **kwargs):
        raise AssertionError("Invalid URLs must be rejected before cloning")

    monkeypatch.setattr(github_analyzer.subprocess, "Popen", unexpected_clone)
    client = TestClient(app)

    for repo_url in ("", "https://github.com.evil.test/octocat/Hello-World"):
        response = client.post(
            "/api/v1/repositories/analyze",
            json={"repo_url": repo_url},
        )
        assert response.status_code == 422

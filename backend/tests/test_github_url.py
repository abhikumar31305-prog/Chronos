import pytest

from app.services.github_analyzer import normalize_github_url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://github.com/octocat/Hello-World",
            "https://github.com/octocat/Hello-World.git",
        ),
        (
            "https://github.com/psf/requests.git",
            "https://github.com/psf/requests.git",
        ),
    ],
)
def test_normalize_github_url(url: str, expected: str) -> None:
    assert normalize_github_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "http://github.com/octocat/Hello-World",
        "https://github.com.evil.test/octocat/Hello-World",
        "https://github.com/octocat/Hello-World/tree/main",
        "https://username:password@github.com/octocat/Hello-World",
        "https://github.com/octocat/Hello-World?token=secret",
        "https://gitlab.com/octocat/Hello-World",
        "file:///etc/passwd",
        "",
    ],
)
def test_reject_unsupported_repository_urls(url: str) -> None:
    with pytest.raises(ValueError):
        normalize_github_url(url)

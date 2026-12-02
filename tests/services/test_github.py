import io
import json
import urllib.error

import pytest

from services.common.github import GitHubError, send_dispatch


class FakeResponse:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def recording_opener(status=204):
    calls = []

    def opener(request, timeout=None):
        calls.append((request, timeout))
        if status >= 400:
            raise urllib.error.HTTPError(request.full_url, status, "err", {}, io.BytesIO(b"{}"))
        return FakeResponse(status)

    return opener, calls


def test_posts_expected_url_headers_body():
    opener, calls = recording_opener()

    send_dispatch("o/r", "model-shadow", {"a": 1}, "test-token", opener=opener)

    request, timeout = calls[0]
    assert request.full_url == "https://api.github.com/repos/o/r/dispatches"
    assert request.get_method() == "POST"
    assert json.loads(request.data) == {"event_type": "model-shadow", "client_payload": {"a": 1}}
    assert request.get_header("Authorization") == "Bearer test-token"
    assert request.get_header("Accept") == "application/vnd.github+json"
    assert request.get_header("X-github-api-version") == "2022-11-28"
    assert timeout == 10.0


def test_custom_api_url_used():
    opener, calls = recording_opener()

    send_dispatch("o/r", "e", {}, "test-token", api_url="http://stub:8765/", opener=opener)

    assert calls[0][0].full_url == "http://stub:8765/repos/o/r/dispatches"


def test_http_204_succeeds():
    opener, _ = recording_opener(204)
    send_dispatch("o/r", "e", {}, "test-token", opener=opener)


def test_unexpected_2xx_raises():
    opener, _ = recording_opener(200)
    with pytest.raises(GitHubError, match="HTTP 200"):
        send_dispatch("o/r", "e", {}, "test-token", opener=opener)


def test_http_401_raises_GitHubError_with_status():
    opener, _ = recording_opener(401)
    with pytest.raises(GitHubError, match="HTTP 401"):
        send_dispatch("o/r", "e", {}, "test-token", opener=opener)


def test_url_error_raises_GitHubError():
    def opener(request, timeout=None):
        raise urllib.error.URLError("connection refused")

    with pytest.raises(GitHubError, match="connection refused"):
        send_dispatch("o/r", "e", {}, "test-token", opener=opener)


def test_timeout_raises_GitHubError():
    def opener(request, timeout=None):
        raise TimeoutError("timed out")

    with pytest.raises(GitHubError, match="timed out"):
        send_dispatch("o/r", "e", {}, "test-token", opener=opener)


@pytest.mark.parametrize("failure", ["http", "url"])
def test_error_message_excludes_token(failure):
    def opener(request, timeout=None):
        if failure == "http":
            raise urllib.error.HTTPError(request.full_url, 401, "Bad test-token", {}, io.BytesIO(b""))
        raise urllib.error.URLError("refused for test-token")

    with pytest.raises(GitHubError) as info:
        send_dispatch("o/r", "e", {}, "test-token", opener=opener)
    assert "test-token" not in str(info.value)


@pytest.mark.parametrize("repo", ["o/r/../x", "o", "", "o/r?x=1"])
def test_bad_repo_raises_ValueError(repo):
    with pytest.raises(ValueError):
        send_dispatch(repo, "e", {}, "test-token", opener=recording_opener()[0])

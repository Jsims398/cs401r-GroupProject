"""Minimal GitHub `repository_dispatch` client (stdlib only, runs inside Lambda)."""
import json
import re
import urllib.error
import urllib.request

DEFAULT_API_URL = "https://api.github.com"
_REPO = re.compile(r"^[\w.-]+/[\w.-]+$")
_SUCCESS = 204


class GitHubError(Exception):
    """Dispatch failed. The message never contains the token."""


def send_dispatch(
    repo: str,
    event_type: str,
    payload: dict,
    token: str,
    api_url: str = DEFAULT_API_URL,
    timeout_s: float = 10.0,
    opener=urllib.request.urlopen,
) -> None:
    """POST a repository_dispatch event; raises GitHubError unless GitHub answers 204."""
    if not _REPO.match(repo or "") or ".." in repo:
        raise ValueError(f"repo must look like owner/name, got {repo!r}")
    request = urllib.request.Request(
        f"{api_url.rstrip('/')}/repos/{repo}/dispatches",
        data=json.dumps({"event_type": event_type, "client_payload": payload}).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-for-life-model-release",
            "Content-Type": "application/json",
        },
    )
    try:
        with opener(request, timeout=timeout_s) as response:
            status = response.status
    except urllib.error.HTTPError as e:
        raise GitHubError(f"GitHub dispatch failed: HTTP {e.code}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise GitHubError(f"GitHub dispatch failed: {_scrub(str(reason), token)}") from None
    if status != _SUCCESS:
        raise GitHubError(f"GitHub dispatch failed: HTTP {status}")


def _scrub(text: str, token: str) -> str:
    return text.replace(token, "***") if token else text

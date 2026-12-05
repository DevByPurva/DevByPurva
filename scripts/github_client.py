"""Shared GitHub REST API client, rate-limit handling, and atomic SVG helpers."""

from __future__ import annotations

import html
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

API_BASE = "https://api.github.com"
MAX_RATE_LIMIT_WAIT_SECONDS = 60


class GitHubAPIError(RuntimeError):
    """Raised when a GitHub API request fails or returns unusable data."""


def xml_escape(value: Any) -> str:
    """Escape text safely for inclusion in SVG/XML attributes and text nodes."""
    return html.escape(str(value), quote=True)


def build_headers(username: str) -> dict[str, str]:
    """Build GitHub REST API headers using GITHUB_TOKEN from environment if set."""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"{username}-profile-stats",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def compute_rate_limit_wait(
    headers: dict[str, str], max_wait: int = MAX_RATE_LIMIT_WAIT_SECONDS
) -> int | None:
    """
    Determine wait duration in seconds from GitHub rate-limit headers.
    Returns None if no explicit wait duration is indicated.
    Raises GitHubAPIError if the required wait exceeds max_wait.
    """
    retry_after = headers.get("retry-after")
    if retry_after and retry_after.strip().isdigit():
        wait_s = max(1, int(retry_after.strip()))
    else:
        remaining = headers.get("x-ratelimit-remaining")
        reset_ts = headers.get("x-ratelimit-reset")
        if remaining == "0" and reset_ts and reset_ts.strip().isdigit():
            wait_s = max(1, int(reset_ts.strip()) - int(time.time()) + 1)
        else:
            return None

    if wait_s > max_wait:
        raise GitHubAPIError(
            f"GitHub API rate limit wait ({wait_s}s) exceeds maximum allowed "
            f"({max_wait}s)"
        )
    return wait_s


def request_json(
    url: str,
    username: str,
    max_retries: int = 3,
    max_wait: int = MAX_RATE_LIMIT_WAIT_SECONDS,
) -> tuple[Any, dict[str, str]]:
    """Perform a GET request with rate-limit awareness and retries."""
    headers = build_headers(username)
    for attempt in range(max_retries):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return body, resp_headers
        except urllib.error.HTTPError as exc:
            resp_headers = (
                {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            )
            status = exc.code

            if status in (403, 429) and attempt < max_retries - 1:
                rate_wait = compute_rate_limit_wait(resp_headers, max_wait=max_wait)
                wait_s = rate_wait if rate_wait is not None else 2 ** (attempt + 1)
                time.sleep(wait_s)
                continue

            if status in (403, 429):
                compute_rate_limit_wait(resp_headers, max_wait=max_wait)

            raise GitHubAPIError(f"GitHub API HTTP {status} for {url}") from None
        except urllib.error.URLError as exc:
            if attempt < max_retries - 1:
                time.sleep(2 ** (attempt + 1))
                continue
            raise GitHubAPIError(
                f"Network error contacting GitHub API: {exc.reason}"
            ) from None

    raise GitHubAPIError(f"Exhausted retries for {url}")


def parse_next_link(link_header: str | None) -> str | None:
    """Extract the next-page URL from an HTTP Link header, if present."""
    if not link_header:
        return None
    for part in link_header.split(","):
        sections = [s.strip() for s in part.split(";")]
        if len(sections) >= 2 and sections[1] == 'rel="next"':
            return sections[0].lstrip("<").rstrip(">")
    return None


def atomic_write_text(path: Path, content: str) -> None:
    """Atomically write UTF-8 text to path via a temporary sibling file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f"{path.suffix}.tmp")
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(path)

#!/usr/bin/env python3
"""
Fetch public, external open-source contribution statistics for DevByPurva from
the GitHub REST API and render a dark-purple/lavender SVG dashboard to
assets/oss-dashboard.svg.

Metric Scope:
  - Repositories Forked: currently existing public forks owned by DevByPurva.
  - Pull Requests Raised / Merged / Open & Issues Opened: public external
    repositories only (repositories owned by DevByPurva are excluded).
  - External Projects: unique public external repositories where DevByPurva
    authored at least one PR or issue.
  - PR Merge Rate: merged PRs divided by all raised PRs (in public external
    repositories).

Preserves any existing valid dashboard if an API request fails or returns
incomplete results.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

USERNAME = os.environ.get("GITHUB_USERNAME", "DevByPurva")
API_BASE = "https://api.github.com"
REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_PATH = REPO_ROOT / "assets" / "oss-dashboard.svg"
MAX_RATE_LIMIT_WAIT_SECONDS = 60
SEARCH_MAX_PAGES = 10  # GitHub Search API caps results at 1,000 (10 x 100)
SEARCH_MAX_RESULTS = 1000


class GitHubAPIError(RuntimeError):
    """Raised when a GitHub API request fails or returns unusable data."""


def _build_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"{USERNAME}-oss-dashboard",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _compute_rate_limit_wait(headers: dict[str, str]) -> int | None:
    """
    Determine wait duration in seconds from GitHub rate-limit headers.
    Returns None if no explicit wait duration is indicated.
    Raises GitHubAPIError if the required wait exceeds MAX_RATE_LIMIT_WAIT_SECONDS.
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

    if wait_s > MAX_RATE_LIMIT_WAIT_SECONDS:
        raise GitHubAPIError(
            f"GitHub API rate limit wait ({wait_s}s) exceeds maximum allowed "
            f"({MAX_RATE_LIMIT_WAIT_SECONDS}s)"
        )
    return wait_s


def _request_json(url: str, max_retries: int = 3) -> tuple[Any, dict[str, str]]:
    """Perform a GET request with rate-limit awareness and retries."""
    headers = _build_headers()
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
                rate_wait = _compute_rate_limit_wait(resp_headers)
                wait_s = rate_wait if rate_wait is not None else 2 ** (attempt + 1)
                time.sleep(wait_s)
                continue

            if status in (403, 429):
                # Check if rate limit wait is excessive even on last attempt
                _compute_rate_limit_wait(resp_headers)

            raise GitHubAPIError(f"GitHub API HTTP {status} for {url}") from None
        except urllib.error.URLError as exc:
            if attempt < max_retries - 1:
                time.sleep(2 ** (attempt + 1))
                continue
            raise GitHubAPIError(
                f"Network error contacting GitHub API: {exc.reason}"
            ) from None

    raise GitHubAPIError(f"Exhausted retries for {url}")


def _parse_next_link(link_header: str | None) -> str | None:
    if not link_header:
        return None
    for part in link_header.split(","):
        sections = [s.strip() for s in part.split(";")]
        if len(sections) >= 2 and sections[1] == 'rel="next"':
            return sections[0].lstrip("<").rstrip(">")
    return None


def fetch_forked_repos_count(username: str) -> int:
    """Count currently existing public repositories forked by the user."""
    count = 0
    url: str | None = (
        f"{API_BASE}/users/{urllib.parse.quote(username)}/repos"
        "?type=owner&per_page=100&page=1"
    )
    while url:
        data, headers = _request_json(url)
        if not isinstance(data, list):
            raise GitHubAPIError("Unexpected response format for user repos")
        for repo in data:
            if repo.get("fork") is True and repo.get("private") is not True:
                count += 1
        url = _parse_next_link(headers.get("link"))
    return count


def _extract_external_repo(item: dict[str, Any], username: str) -> str | None:
    """Return 'owner/repo' if the item belongs to a repo not owned by username."""
    repo_url = item.get("repository_url", "")
    marker = "/repos/"
    idx = repo_url.find(marker)
    if idx == -1:
        return None
    full_name = repo_url[idx + len(marker):].strip("/")
    parts = full_name.split("/")
    if len(parts) != 2:
        return None
    owner = parts[0]
    if owner.lower() == username.lower():
        return None
    return full_name


def _fetch_search_page(
    url: str, max_incomplete_retries: int = 3
) -> tuple[dict[str, Any], dict[str, str]]:
    """Fetch a single search page, retrying if incomplete_results=true."""
    for attempt in range(max_incomplete_retries):
        data, headers = _request_json(url)
        if not isinstance(data, dict) or "items" not in data:
            raise GitHubAPIError("Unexpected response format for search/issues")

        if data.get("incomplete_results") is True:
            if attempt < max_incomplete_retries - 1:
                time.sleep(2 ** (attempt + 1))
                continue
            raise GitHubAPIError(
                "GitHub Search API returned incomplete_results=true after retries"
            )

        return data, headers

    raise GitHubAPIError("Failed to fetch complete GitHub Search API page")


def search_external_items(
    query: str, username: str
) -> tuple[int, set[str], bool]:
    """
    Query GitHub Search Issues API with pagination.

    Returns (filtered_count, external_repos, truncated_by_api_limit).
    - Counts only items whose repository_url is not owned by `username`.
    - Detects `incomplete_results=true` and raises GitHubAPIError if persistent.
    - Detects GitHub's 1,000-result search cap explicitly (`truncated=True`).
    """
    repos: set[str] = set()
    filtered_count = 0
    total_reported = 0
    truncated = False
    page = 1
    encoded_q = urllib.parse.quote(query, safe="")

    while page <= SEARCH_MAX_PAGES:
        url = f"{API_BASE}/search/issues?q={encoded_q}&per_page=100&page={page}"
        data, headers = _fetch_search_page(url)

        if page == 1:
            total_reported = int(data.get("total_count", 0))
            if total_reported > SEARCH_MAX_RESULTS:
                truncated = True

        items = data.get("items", [])
        if not items:
            break

        for item in items:
            ext_repo = _extract_external_repo(item, username)
            if ext_repo:
                filtered_count += 1
                repos.add(ext_repo)

        next_link = _parse_next_link(headers.get("link"))
        if page == SEARCH_MAX_PAGES and (
            next_link is not None or total_reported > SEARCH_MAX_RESULTS
        ):
            truncated = True
            break

        if len(items) < 100 or not next_link:
            break

        # Respect search API rate limit only when another page is needed
        rate_wait = _compute_rate_limit_wait(headers)
        if rate_wait is not None:
            time.sleep(rate_wait)

        page += 1

    return filtered_count, repos, truncated


def collect_metrics(username: str) -> dict[str, Any]:
    """Gather all public, external open-source contribution metrics for username."""
    forked_repos = fetch_forked_repos_count(username)

    pr_raised, pr_repos, pr_raised_trunc = search_external_items(
        f"is:public is:pr author:{username} -user:{username}", username
    )
    pr_merged, _, pr_merged_trunc = search_external_items(
        f"is:public is:pr is:merged author:{username} -user:{username}", username
    )
    pr_open, _, pr_open_trunc = search_external_items(
        f"is:public is:pr is:open author:{username} -user:{username}", username
    )
    issues_opened, issue_repos, issues_trunc = search_external_items(
        f"is:public is:issue author:{username} -user:{username}", username
    )

    unique_projects = len(pr_repos | issue_repos)
    projects_truncated = pr_raised_trunc or issues_trunc
    merge_rate_truncated = pr_raised_trunc or pr_merged_trunc
    if merge_rate_truncated:
        pr_merge_rate_str = "N/A"
    else:
        merge_rate = (pr_merged / pr_raised * 100.0) if pr_raised > 0 else 0.0
        pr_merge_rate_str = f"{merge_rate:.1f}%"

    def _fmt(count: int, is_truncated: bool) -> str:
        return f"{count}+" if is_truncated else str(count)

    return {
        "repositories_forked": str(forked_repos),
        "pull_requests_raised": _fmt(pr_raised, pr_raised_trunc),
        "pull_requests_merged": _fmt(pr_merged, pr_merged_trunc),
        "open_pull_requests": _fmt(pr_open, pr_open_trunc),
        "issues_opened": _fmt(issues_opened, issues_trunc),
        "unique_external_projects": _fmt(unique_projects, projects_truncated),
        "pr_merge_rate": pr_merge_rate_str,
        "results_truncated": (
            pr_raised_trunc or pr_merged_trunc or pr_open_trunc or issues_trunc
        ),
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
    }


def render_svg(metrics: dict[str, Any], username: str) -> str:
    """Render a symmetrical 7-card dark purple & lavender SVG dashboard."""
    cards = [
        (
            "repositories_forked",
            "Repositories Forked",
            "#A78BFA",
            '<path d="M5 3.25a.75.75 0 1 1-1.5 0 .75.75 0 0 1 1.5 0Zm0 2.122a2.25 2.25 0 1 0-1.5 0v.878A2.25 2.25 0 0 0 5.75 8.5h1.5v2.128a2.251 2.251 0 1 0 1.5 0V8.5h1.5a2.25 2.25 0 0 0 2.25-2.25v-.878a2.25 2.25 0 1 0-1.5 0v.878a.75.75 0 0 1-.75.75h-4.5A.75.75 0 0 1 5 6.25v-.878Zm3.75 7.378a.75.75 0 1 1-1.5 0 .75.75 0 0 1 1.5 0Zm3-8.75a.75.75 0 1 0 0-1.5.75.75 0 0 0 0 1.5Z"/>',
        ),
        (
            "pull_requests_raised",
            "Pull Requests Raised",
            "#C084FC",
            '<path d="M1.5 3.25a2.25 2.25 0 1 1 3 2.122v5.256a2.251 2.251 0 1 1-1.5 0V5.372A2.25 2.25 0 0 1 1.5 3.25Zm5.677-.177L9.573.677A.25.25 0 0 1 10 .854V2.5h1A2.5 2.5 0 0 1 13.5 5v5.628a2.251 2.251 0 1 1-1.5 0V5a1 1 0 0 0-1-1h-1v1.646a.25.25 0 0 1-.427.177L7.177 3.427a.25.25 0 0 1 0-.354ZM3.75 2.5a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5Zm0 9.5a.75.75 0 1 0 0 1.5.75.75 0 0 0 0-1.5Zm8.25.75a.75.75 0 1 0 1.5 0 .75.75 0 0 0-1.5 0Z"/>',
        ),
        (
            "pull_requests_merged",
            "Pull Requests Merged",
            "#34D399",
            '<path d="M5.45 5.154A4.25 4.25 0 0 0 9.25 7.5h1.378a2.251 2.251 0 1 1 0 1.5H9.25A5.734 5.734 0 0 1 5 7.123v3.505a2.25 2.25 0 1 1-1.5 0V5.372a2.25 2.25 0 1 1 1.95-.218ZM4.25 13.5a.75.75 0 1 0 0-1.5.75.75 0 0 0 0 1.5Zm8.5-4.5a.75.75 0 1 0 0-1.5.75.75 0 0 0 0 1.5ZM5 3.25a.75.75 0 1 0 0 .005V3.25Z"/>',
        ),
        (
            "open_pull_requests",
            "Open Pull Requests",
            "#FBBF24",
            '<path d="M8 9.5a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3Z"/><path d="M8 0a8 8 0 1 1 0 16A8 8 0 0 1 8 0ZM1.5 8a6.5 6.5 0 1 0 13 0 6.5 6.5 0 0 0-13 0Z"/>',
        ),
        (
            "issues_opened",
            "Issues Opened",
            "#F472B6",
            '<path d="M8 1.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13ZM0 8a8 8 0 1 1 16 0A8 8 0 0 1 0 8Zm9 3a1 1 0 1 1-2 0 1 1 0 0 1 2 0Zm-.25-6.25a.75.75 0 0 0-1.5 0v3.5a.75.75 0 0 0 1.5 0v-3.5Z"/>',
        ),
        (
            "unique_external_projects",
            "External Projects",
            "#38BDF8",
            '<path d="M2 2.5A2.5 2.5 0 0 1 4.5 0h8.75a.75.75 0 0 1 .75.75v12.5a.75.75 0 0 1-.75.75h-2.5a.75.75 0 0 1 0-1.5h1.75v-2h-8a1 1 0 0 0-.714 1.7.75.75 0 1 1-1.072 1.05A2.495 2.495 0 0 1 2 11.5Zm10.5-1h-8a1 1 0 0 0-1 1v6.708A2.486 2.486 0 0 1 4.5 9h8ZM5 12.25a.25.25 0 0 1 .25-.25h3.5a.25.25 0 0 1 .25.25v3.25a.25.25 0 0 1-.4.2l-1.45-1.087a.249.249 0 0 0-.3 0L5.4 15.7a.25.25 0 0 1-.4-.2Z"/>',
        ),
        (
            "pr_merge_rate",
            "PR Merge Rate",
            "#E879F9",
            '<path d="M8 .25a.75.75 0 0 1 .673.418l1.882 3.815 4.21.612a.75.75 0 0 1 .416 1.279l-3.046 2.97.719 4.192a.751.751 0 0 1-1.088.791L8 12.347l-3.766 1.98a.75.75 0 0 1-1.088-.79l.72-4.194L.818 6.374a.75.75 0 0 1 .416-1.28l4.21-.611L7.327.668A.75.75 0 0 1 8 .25Z"/>',
        ),
    ]

    card_elements: list[str] = []

    # Row 1 (4 cards)
    r1_w, r1_h, r1_gap, r1_x0, r1_y = 200, 96, 16, 26, 74
    for i in range(4):
        key, label, accent, icon_path = cards[i]
        x = r1_x0 + i * (r1_w + r1_gap)
        y = r1_y
        val = metrics[key]
        card_elements.append(
            _render_card(x, y, r1_w, r1_h, label, str(val), accent, icon_path, i)
        )

    # Row 2 (3 cards centered)
    r2_w, r2_h, r2_gap, r2_x0, r2_y = 272, 96, 16, 26, 186
    for j in range(3):
        idx = 4 + j
        key, label, accent, icon_path = cards[idx]
        x = r2_x0 + j * (r2_w + r2_gap)
        y = r2_y
        val = metrics[key]
        card_elements.append(
            _render_card(x, y, r2_w, r2_h, label, str(val), accent, icon_path, idx)
        )

    cards_svg = "\n".join(card_elements)
    updated_at = metrics["updated_at"]
    scope_note = (
        "Public external repositories only (1,000-result API cap reached)"
        if metrics.get("results_truncated")
        else "Public external repositories only (own repositories excluded)"
    )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 326" width="100%" height="326" role="img" aria-label="Open Source Contribution Dashboard for {username}">
  <defs>
    <linearGradient id="dash-bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#0D0014" />
      <stop offset="55%" stop-color="#17052B" />
      <stop offset="100%" stop-color="#28094A" />
    </linearGradient>
    <linearGradient id="card-bg" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#1E0B36" stop-opacity="0.92" />
      <stop offset="100%" stop-color="#130524" stop-opacity="0.96" />
    </linearGradient>
    <linearGradient id="header-line" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#7C3AED" stop-opacity="0.9" />
      <stop offset="60%" stop-color="#C4B5FD" stop-opacity="0.5" />
      <stop offset="100%" stop-color="#7C3AED" stop-opacity="0" />
    </linearGradient>
  </defs>

  <style>
    .dash-title {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      font-size: 18px;
      font-weight: 700;
      fill: #F5F3FF;
    }}
    .dash-sub {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 11px;
      fill: #A78BFA;
    }}
    .card-label {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      font-size: 12px;
      font-weight: 500;
      fill: #C4B5FD;
    }}
    .card-value {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      font-size: 28px;
      font-weight: 700;
      fill: #FAF5FF;
    }}
    .footer-text {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 11px;
      fill: #9CA3AF;
    }}
    .card-group {{
      opacity: 1;
    }}
    @media (prefers-reduced-motion: no-preference) {{
      .card-group {{
        animation: cardFadeIn 0.55s ease-out both;
      }}
      .pulse-dot {{
        animation: pulse 2.4s ease-in-out infinite;
      }}
    }}
    @media (prefers-reduced-motion: reduce) {{
      .card-group, .pulse-dot {{
        animation: none;
        opacity: 1;
      }}
    }}
    @keyframes cardFadeIn {{
      from {{ opacity: 0; transform: translateY(6px); }}
      to {{ opacity: 1; transform: translateY(0); }}
    }}
    @keyframes pulse {{
      0%, 100% {{ opacity: 1; }}
      50% {{ opacity: 0.4; }}
    }}
  </style>

  <!-- Main Container -->
  <rect x="1" y="1" width="898" height="324" rx="16" ry="16" fill="url(#dash-bg)" stroke="#7C3AED" stroke-opacity="0.5" stroke-width="1.5" />

  <!-- Header -->
  <circle cx="34" cy="34" r="5" fill="#A78BFA" class="pulse-dot" />
  <text x="50" y="39" class="dash-title">Open Source Contribution Dashboard</text>
  <text x="874" y="38" text-anchor="end" class="dash-sub">PUBLIC EXTERNAL REPOS · @{username.upper()}</text>
  <line x1="26" y1="56" x2="874" y2="56" stroke="url(#header-line)" stroke-width="1" />

  <!-- Metric Cards -->
{cards_svg}

  <!-- Footer -->
  <text x="26" y="306" class="footer-text">{scope_note}</text>
  <text x="874" y="306" text-anchor="end" class="footer-text">Last updated: {updated_at} UTC</text>
</svg>
"""


def _render_card(
    x: int,
    y: int,
    w: int,
    h: int,
    label: str,
    value: str,
    accent: str,
    icon_path: str,
    index: int,
) -> str:
    delay = f"{index * 0.08:.2f}s"
    return f"""  <g class="card-group" style="animation-delay: {delay};">
    <rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" ry="12" fill="url(#card-bg)" stroke="{accent}" stroke-opacity="0.35" stroke-width="1.2" />
    <rect x="{x}" y="{y + 14}" width="3" height="{h - 28}" rx="1.5" fill="{accent}" />
    <g transform="translate({x + 18}, {y + 18}) scale(1.1)" fill="{accent}">
      {icon_path}
    </g>
    <text x="{x + 44}" y="{y + 31}" class="card-label">{label}</text>
    <text x="{x + 18}" y="{y + 74}" class="card-value">{value}</text>
  </g>"""


def main() -> int:
    try:
        metrics = collect_metrics(USERNAME)
    except GitHubAPIError as exc:
        print(f"Error collecting GitHub metrics: {exc}", file=sys.stderr)
        if OUTPUT_PATH.exists():
            print("Preserving existing dashboard SVG.", file=sys.stderr)
        return 1

    svg_content = render_svg(metrics, USERNAME)
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = OUTPUT_PATH.with_suffix(".svg.tmp")
    tmp_path.write_text(svg_content, encoding="utf-8")
    tmp_path.replace(OUTPUT_PATH)

    print(
        "Updated OSS dashboard:",
        json.dumps(metrics, indent=2),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""
Fetch public repository statistics and language byte counts for DevByPurva
from the GitHub REST API and render two matching dark-purple/lavender SVG cards:
  - assets/github-stats.svg
  - assets/top-langs.svg

Metric Scope:
  - Public Repos: non-fork public repositories owned by DevByPurva.
  - Total Stars: sum of stargazers_count across non-fork public owned repos.
  - Total Forks: sum of forks_count across non-fork public owned repos.
  - Followers: public GitHub followers of DevByPurva.
  - Most Used Languages: aggregated repository language byte counts across
    non-fork public repositories owned by DevByPurva (top 6 by byte share).

Preserves any existing valid SVGs if an API request fails.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from github_client import (
    API_BASE,
    GitHubAPIError,
    atomic_write_text,
    parse_next_link,
    request_json,
    xml_escape,
)

USERNAME = os.environ.get("GITHUB_USERNAME", "DevByPurva")
REPO_ROOT = Path(__file__).resolve().parent.parent
STATS_OUTPUT_PATH = REPO_ROOT / "assets" / "github-stats.svg"
LANGS_OUTPUT_PATH = REPO_ROOT / "assets" / "top-langs.svg"

LANGUAGE_COLORS = [
    "#A78BFA",
    "#C084FC",
    "#38BDF8",
    "#34D399",
    "#F472B6",
    "#FBBF24",
]


def fetch_user_profile(username: str) -> dict[str, Any]:
    """Fetch public user profile metadata."""
    url = f"{API_BASE}/users/{urllib.parse.quote(username)}"
    data, _ = request_json(url, username=username)
    if not isinstance(data, dict):
        raise GitHubAPIError("Unexpected response format for user profile")
    return data


def fetch_public_original_repos(username: str) -> list[dict[str, Any]]:
    """Fetch all non-fork public repositories owned by username."""
    repos: list[dict[str, Any]] = []
    url: str | None = (
        f"{API_BASE}/users/{urllib.parse.quote(username)}/repos"
        "?type=owner&per_page=100&page=1"
    )
    while url:
        data, headers = request_json(url, username=username)
        if not isinstance(data, list):
            raise GitHubAPIError("Unexpected response format for user repos")
        for repo in data:
            if repo.get("private") is not True and repo.get("fork") is not True:
                repos.append(repo)
        url = parse_next_link(headers.get("link"))
    return repos


def fetch_repo_languages(
    repos: list[dict[str, Any]], username: str
) -> dict[str, int]:
    """Aggregate language byte counts across the given repositories."""
    totals: dict[str, int] = {}
    for repo in repos:
        full_name = repo.get("full_name")
        if not full_name:
            continue
        url = repo.get("languages_url") or f"{API_BASE}/repos/{full_name}/languages"
        data, _ = request_json(url, username=username)
        if not isinstance(data, dict):
            raise GitHubAPIError(
                f"Unexpected response format for languages of {full_name}"
            )
        for lang, byte_count in data.items():
            if isinstance(byte_count, int) and byte_count > 0:
                totals[lang] = totals.get(lang, 0) + byte_count
    return totals


def compute_top_languages(
    language_bytes: dict[str, int], limit: int = 6
) -> list[dict[str, Any]]:
    """Compute top N languages sorted by byte count descending."""
    total_bytes = sum(language_bytes.values())
    if total_bytes <= 0:
        return []

    sorted_langs = sorted(
        language_bytes.items(), key=lambda item: (-item[1], item[0].lower())
    )[:limit]

    result: list[dict[str, Any]] = []
    for idx, (name, byte_count) in enumerate(sorted_langs):
        pct = byte_count / total_bytes * 100.0
        result.append(
            {
                "name": name,
                "bytes": byte_count,
                "percent": pct,
                "color": LANGUAGE_COLORS[idx % len(LANGUAGE_COLORS)],
            }
        )
    return result


def collect_profile_stats(username: str) -> dict[str, Any]:
    """Collect public repo stats and aggregated language distribution."""
    user = fetch_user_profile(username)
    repos = fetch_public_original_repos(username)
    language_bytes = fetch_repo_languages(repos, username)
    top_languages = compute_top_languages(language_bytes, limit=6)

    return {
        "username": username,
        "public_repos": len(repos),
        "total_stars": sum(int(r.get("stargazers_count", 0)) for r in repos),
        "total_forks": sum(int(r.get("forks_count", 0)) for r in repos),
        "followers": int(user.get("followers", 0)),
        "top_languages": top_languages,
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
    }


def render_stats_svg(stats: dict[str, Any]) -> str:
    """Render the 440x195 GitHub Stats SVG card."""
    username = xml_escape(stats["username"])
    updated_at = xml_escape(stats["updated_at"])

    rows = [
        (
            "Public Repos",
            str(stats["public_repos"]),
            "#A78BFA",
            '<path d="M2 2.5A2.5 2.5 0 0 1 4.5 0h8.75a.75.75 0 0 1 .75.75v12.5a.75.75 0 0 1-.75.75h-2.5a.75.75 0 0 1 0-1.5h1.75v-2h-8a1 1 0 0 0-.714 1.7.75.75 0 1 1-1.072 1.05A2.495 2.495 0 0 1 2 11.5Zm10.5-1h-8a1 1 0 0 0-1 1v6.708A2.486 2.486 0 0 1 4.5 9h8Z"/>',
        ),
        (
            "Total Stars",
            str(stats["total_stars"]),
            "#FBBF24",
            '<path d="M8 .25a.75.75 0 0 1 .673.418l1.882 3.815 4.21.612a.75.75 0 0 1 .416 1.279l-3.046 2.97.719 4.192a.751.751 0 0 1-1.088.791L8 12.347l-3.766 1.98a.75.75 0 0 1-1.088-.79l.72-4.194L.818 6.374a.75.75 0 0 1 .416-1.28l4.21-.611L7.327.668A.75.75 0 0 1 8 .25Z"/>',
        ),
        (
            "Total Forks",
            str(stats["total_forks"]),
            "#C084FC",
            '<path d="M5 3.25a.75.75 0 1 1-1.5 0 .75.75 0 0 1 1.5 0Zm0 2.122a2.25 2.25 0 1 0-1.5 0v.878A2.25 2.25 0 0 0 5.75 8.5h1.5v2.128a2.251 2.251 0 1 0 1.5 0V8.5h1.5a2.25 2.25 0 0 0 2.25-2.25v-.878a2.25 2.25 0 1 0-1.5 0v.878a.75.75 0 0 1-.75.75h-4.5A.75.75 0 0 1 5 6.25v-.878Zm3.75 7.378a.75.75 0 1 1-1.5 0 .75.75 0 0 1 1.5 0Zm3-8.75a.75.75 0 1 0 0-1.5.75.75 0 0 0 0 1.5Z"/>',
        ),
        (
            "Followers",
            str(stats["followers"]),
            "#34D399",
            '<path d="M2 5.5a3.5 3.5 0 1 1 5.898 2.549 5.508 5.508 0 0 1 3.034 4.084.75.75 0 1 1-1.482.235 4 4 0 0 0-7.9 0 .75.75 0 0 1-1.482-.236A5.507 5.507 0 0 1 3.102 8.05 3.493 3.493 0 0 1 2 5.5ZM11 4a3.001 3.001 0 0 1 2.22 5.018 5.01 5.01 0 0 1 2.56 3.012.749.749 0 0 1-.885.954.752.752 0 0 1-.549-.514 3.507 3.507 0 0 0-2.522-2.372.75.75 0 0 1-.574-.73v-.352a.75.75 0 0 1 .416-.672A1.5 1.5 0 0 0 11 5.5.75.75 0 0 1 11 4Z"/>',
        ),
    ]

    row_svg_parts: list[str] = []
    for idx, (label, value, color, icon_path) in enumerate(rows):
        col = idx % 2
        row = idx // 2
        x = 20 + col * 204
        y = 58 + row * 54
        row_svg_parts.append(
            f"""  <g>
    <rect x="{x}" y="{y}" width="196" height="44" rx="10" fill="#1E0B36" stroke="{color}" stroke-opacity="0.35" stroke-width="1" />
    <g transform="translate({x + 12}, {y + 14})" fill="{color}">{icon_path}</g>
    <text x="{x + 36}" y="{y + 26}" class="label">{xml_escape(label)}</text>
    <text x="{x + 184}" y="{y + 27}" text-anchor="end" class="value">{xml_escape(value)}</text>
  </g>"""
        )

    rows_svg = "\n".join(row_svg_parts)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 440 195" width="100%" height="195" role="img" aria-label="GitHub Stats for {username}">
  <style>
    .title {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      font-size: 16px;
      font-weight: 700;
      fill: #F5F3FF;
    }}
    .sub {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 10px;
      fill: #A78BFA;
    }}
    .label {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      font-size: 12px;
      font-weight: 500;
      fill: #C4B5FD;
    }}
    .value {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      font-size: 15px;
      font-weight: 700;
      fill: #FAF5FF;
    }}
    .footer {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 10px;
      fill: #9CA3AF;
    }}
  </style>

  <rect x="1" y="1" width="438" height="193" rx="14" ry="14" fill="#160829" stroke="#7C3AED" stroke-opacity="0.55" stroke-width="1.5" />
  <text x="20" y="30" class="title">GitHub Stats</text>
  <text x="420" y="29" text-anchor="end" class="sub">@{username}</text>
  <line x1="20" y1="44" x2="420" y2="44" stroke="#7C3AED" stroke-opacity="0.4" stroke-width="1" />

{rows_svg}

  <text x="20" y="180" class="footer">Non-fork public repositories</text>
  <text x="420" y="180" text-anchor="end" class="footer">Updated {updated_at}</text>
</svg>
"""


def render_langs_svg(stats: dict[str, Any]) -> str:
    """Render the 440x195 Most Used Languages SVG card."""
    username = xml_escape(stats["username"])
    updated_at = xml_escape(stats["updated_at"])
    top_langs: list[dict[str, Any]] = stats["top_languages"]

    bar_width = 400.0
    bar_x = 20.0
    bar_y = 60.0

    if not top_langs:
        bar_svg = (
            f'  <rect x="{bar_x:.0f}" y="{bar_y:.0f}" width="{bar_width:.0f}" '
            'height="10" rx="5" fill="#2A124C" />'
        )
        legend_svg = (
            '  <text x="220" y="118" text-anchor="middle" class="label">'
            "No public language data available</text>"
        )
    else:
        total_top_pct = sum(lang["percent"] for lang in top_langs) or 100.0
        segments: list[str] = []
        cursor_x = bar_x
        for idx, lang in enumerate(top_langs):
            seg_w = (lang["percent"] / total_top_pct) * bar_width
            if idx == len(top_langs) - 1:
                seg_w = max(0.0, (bar_x + bar_width) - cursor_x)
            segments.append(
                f'    <rect x="{cursor_x:.2f}" y="{bar_y:.0f}" width="{seg_w:.2f}" '
                f'height="10" fill="{xml_escape(lang["color"])}" />'
            )
            cursor_x += seg_w

        bar_svg = (
            '  <clipPath id="lang-bar-clip">\n'
            f'    <rect x="{bar_x:.0f}" y="{bar_y:.0f}" width="{bar_width:.0f}" '
            'height="10" rx="5" ry="5" />\n'
            "  </clipPath>\n"
            '  <g clip-path="url(#lang-bar-clip)">\n'
            + "\n".join(segments)
            + "\n  </g>"
        )

        legend_items: list[str] = []
        for idx, lang in enumerate(top_langs):
            col = idx % 2
            row = idx // 2
            lx = 24 + col * 204
            ly = 96 + row * 24
            name = xml_escape(lang["name"])
            pct_str = f"{lang['percent']:.1f}%"
            color = xml_escape(lang["color"])
            legend_items.append(
                f'  <circle cx="{lx}" cy="{ly - 4}" r="4.5" fill="{color}" />\n'
                f'  <text x="{lx + 12}" y="{ly}" class="label">{name}</text>\n'
                f'  <text x="{lx + 186}" y="{ly}" text-anchor="end" class="pct">{pct_str}</text>'
            )
        legend_svg = "\n".join(legend_items)

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 440 195" width="100%" height="195" role="img" aria-label="Most Used Languages for {username}">
  <style>
    .title {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      font-size: 16px;
      font-weight: 700;
      fill: #F5F3FF;
    }}
    .sub {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 10px;
      fill: #A78BFA;
    }}
    .label {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      font-size: 12px;
      font-weight: 500;
      fill: #E9D5FF;
    }}
    .pct {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 11px;
      fill: #C4B5FD;
    }}
    .footer {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 10px;
      fill: #9CA3AF;
    }}
  </style>

  <rect x="1" y="1" width="438" height="193" rx="14" ry="14" fill="#160829" stroke="#7C3AED" stroke-opacity="0.55" stroke-width="1.5" />
  <text x="20" y="30" class="title">Most Used Languages</text>
  <text x="420" y="29" text-anchor="end" class="sub">BY CODE BYTES</text>
  <line x1="20" y1="44" x2="420" y2="44" stroke="#7C3AED" stroke-opacity="0.4" stroke-width="1" />

{bar_svg}

{legend_svg}

  <text x="20" y="180" class="footer">Non-fork public repositories</text>
  <text x="420" y="180" text-anchor="end" class="footer">Updated {updated_at}</text>
</svg>
"""


def main() -> int:
    try:
        stats = collect_profile_stats(USERNAME)
    except GitHubAPIError as exc:
        print(f"Error collecting profile stats: {exc}", file=sys.stderr)
        if STATS_OUTPUT_PATH.exists() or LANGS_OUTPUT_PATH.exists():
            print("Preserving existing profile stats SVGs.", file=sys.stderr)
        return 1

    atomic_write_text(STATS_OUTPUT_PATH, render_stats_svg(stats))
    atomic_write_text(LANGS_OUTPUT_PATH, render_langs_svg(stats))

    print("Updated profile stats SVGs:", json.dumps(stats, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Unit tests for scripts/update_oss_dashboard.py using mocked API responses."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
import urllib.error
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import update_oss_dashboard as dash  # noqa: E402


class TestUpdateOssDashboard(unittest.TestCase):
    def test_pagination_and_public_fork_filtering(self) -> None:
        page1 = [
            {"fork": True, "private": False},
            {"fork": False, "private": False},
            {"fork": True, "private": True},  # private fork must be excluded
        ]
        page2 = [
            {"fork": True, "private": False},
        ]
        responses = [
            (page1, {"link": '<https://api.github.com/users/DevByPurva/repos?page=2>; rel="next"'}),
            (page2, {}),
        ]
        with patch.object(dash, "_request_json", side_effect=responses):
            count = dash.fetch_forked_repos_count("DevByPurva")
        self.assertEqual(count, 2)

    def test_own_repository_exclusion_and_search_pagination(self) -> None:
        p1_items = [
            {"repository_url": "https://api.github.com/repos/DevByPurva/own-repo"},
            {"repository_url": "https://api.github.com/repos/devbypurva/case-insensitive"},
            {"repository_url": "https://api.github.com/repos/org-a/repo-1"},
        ] + [
            {"repository_url": "https://api.github.com/repos/org-a/repo-1"}
            for _ in range(97)
        ]
        p2_items = [
            {"repository_url": "https://api.github.com/repos/org-b/repo-2"},
        ]
        responses = [
            (
                {"total_count": 101, "incomplete_results": False, "items": p1_items},
                {"link": '<https://api.github.com/search/issues?page=2>; rel="next"'},
            ),
            (
                {"total_count": 101, "incomplete_results": False, "items": p2_items},
                {},
            ),
        ]
        with patch.object(dash, "_request_json", side_effect=responses):
            count, repos, truncated = dash.search_external_items(
                "is:public is:pr author:DevByPurva -user:DevByPurva", "DevByPurva"
            )
        self.assertEqual(count, 99)  # 101 total minus 2 own-repo items
        self.assertEqual(repos, {"org-a/repo-1", "org-b/repo-2"})
        self.assertFalse(truncated)

    def test_incomplete_results_retries_then_aborts(self) -> None:
        incomplete_resp = (
            {"total_count": 5, "incomplete_results": True, "items": []},
            {},
        )
        with (
            patch.object(dash, "_request_json", return_value=incomplete_resp) as mock_req,
            patch.object(dash.time, "sleep") as mock_sleep,
        ):
            with self.assertRaises(dash.GitHubAPIError):
                dash.search_external_items("is:public is:pr", "DevByPurva")
        self.assertEqual(mock_req.call_count, 3)
        self.assertEqual(mock_sleep.call_count, 2)

    def test_incomplete_results_recovers_on_retry(self) -> None:
        responses = [
            ({"total_count": 1, "incomplete_results": True, "items": []}, {}),
            (
                {
                    "total_count": 1,
                    "incomplete_results": False,
                    "items": [{"repository_url": "https://api.github.com/repos/ext/proj"}],
                },
                {},
            ),
        ]
        with (
            patch.object(dash, "_request_json", side_effect=responses),
            patch.object(dash.time, "sleep"),
        ):
            count, repos, truncated = dash.search_external_items("is:public is:pr", "DevByPurva")
        self.assertEqual(count, 1)
        self.assertEqual(repos, {"ext/proj"})
        self.assertFalse(truncated)

    def test_1000_result_limit_marks_truncated(self) -> None:
        full_page = [
            {"repository_url": "https://api.github.com/repos/ext/repo-a"}
            for _ in range(100)
        ]
        responses = [
            (
                {"total_count": 1250, "incomplete_results": False, "items": full_page},
                {"link": f'<https://api.github.com/search/issues?page={p + 1}>; rel="next"'},
            )
            for p in range(1, 11)
        ]
        with patch.object(dash, "_request_json", side_effect=responses):
            count, repos, truncated = dash.search_external_items("is:public is:pr", "DevByPurva")
        self.assertEqual(count, 1000)
        self.assertEqual(repos, {"ext/repo-a"})
        self.assertTrue(truncated)

    def test_rate_limit_excessive_wait_fails_safely(self) -> None:
        headers = {"retry-after": "3600"}
        with self.assertRaises(dash.GitHubAPIError):
            dash._compute_rate_limit_wait(headers)

        with patch.object(dash.time, "time", return_value=1000):
            headers_reset = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1500"}
            with self.assertRaises(dash.GitHubAPIError):
                dash._compute_rate_limit_wait(headers_reset)

    def test_rate_limit_respects_reasonable_retry_after(self) -> None:
        http_429 = urllib.error.HTTPError(
            url="https://api.github.com/users/DevByPurva/repos",
            code=429,
            msg="Too Many Requests",
            hdrs={"Retry-After": "3"},  # type: ignore[arg-type]
            fp=io.BytesIO(b"{}"),
        )
        ok_resp = unittest.mock.MagicMock()
        ok_resp.read.return_value = json.dumps([]).encode("utf-8")
        ok_resp.headers = {}
        ok_resp.__enter__.return_value = ok_resp
        ok_resp.__exit__.return_value = False

        with (
            patch.object(dash.urllib.request, "urlopen", side_effect=[http_429, ok_resp]),
            patch.object(dash.time, "sleep") as mock_sleep,
        ):
            data, _ = dash._request_json("https://api.github.com/users/DevByPurva/repos")
        self.assertEqual(data, [])
        mock_sleep.assert_called_once_with(3)

    def test_zero_pr_merge_rate_calculation(self) -> None:
        with (
            patch.object(dash, "fetch_forked_repos_count", return_value=2),
            patch.object(dash, "search_external_items", return_value=(0, set(), False)),
        ):
            metrics = dash.collect_metrics("DevByPurva")
        self.assertEqual(metrics["pull_requests_raised"], "0")
        self.assertEqual(metrics["pull_requests_merged"], "0")
        self.assertEqual(metrics["pr_merge_rate"], "0.0%")

    def test_truncated_pr_merge_rate_not_exact(self) -> None:
        with (
            patch.object(dash, "fetch_forked_repos_count", return_value=2),
            patch.object(
                dash,
                "search_external_items",
                side_effect=[
                    (1000, {"org/repo"}, True),
                    (500, set(), False),
                    (10, set(), False),
                    (0, set(), False),
                ],
            ),
        ):
            metrics = dash.collect_metrics("DevByPurva")
        self.assertEqual(metrics["pull_requests_raised"], "1000+")
        self.assertEqual(metrics["pr_merge_rate"], "N/A")

    def test_preserves_existing_svg_on_api_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            svg_path = Path(tmpdir) / "oss-dashboard.svg"
            original_content = "<svg>valid-previous-dashboard</svg>"
            svg_path.write_text(original_content, encoding="utf-8")

            with (
                patch.object(dash, "OUTPUT_PATH", svg_path),
                patch.object(
                    dash, "collect_metrics", side_effect=dash.GitHubAPIError("API down")
                ),
            ):
                exit_code = dash.main()

            self.assertEqual(exit_code, 1)
            self.assertEqual(svg_path.read_text(encoding="utf-8"), original_content)

    def test_valid_svg_generation_and_reduced_motion(self) -> None:
        metrics = {
            "repositories_forked": "4",
            "pull_requests_raised": "4",
            "pull_requests_merged": "3",
            "open_pull_requests": "1",
            "issues_opened": "0",
            "unique_external_projects": "3",
            "pr_merge_rate": "75.0%",
            "results_truncated": False,
            "updated_at": "2026-11-30",
        }
        svg = dash.render_svg(metrics, "DevByPurva")
        root = ET.fromstring(svg)
        self.assertTrue(root.tag.endswith("svg"))
        self.assertIn("opacity: 1;", svg)
        self.assertIn("prefers-reduced-motion: reduce", svg)
        self.assertIn("75.0%", svg)
        self.assertIn("Last updated: 2026-11-30 UTC", svg)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for scripts/update_profile_stats.py using mocked API responses."""

from __future__ import annotations

import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import update_profile_stats as ps  # noqa: E402
from github_client import GitHubAPIError  # noqa: E402


class TestUpdateProfileStats(unittest.TestCase):
    def test_collect_profile_stats_filters_forks_and_private_and_aggregates_langs(
        self,
    ) -> None:
        user_resp = ({"followers": 42}, {})
        repos_page1 = (
            [
                {
                    "full_name": "DevByPurva/repo-a",
                    "private": False,
                    "fork": False,
                    "stargazers_count": 5,
                    "forks_count": 2,
                    "languages_url": "https://api.github.com/repos/DevByPurva/repo-a/languages",
                },
                {
                    "full_name": "DevByPurva/forked-repo",
                    "private": False,
                    "fork": True,
                    "stargazers_count": 99,
                    "forks_count": 50,
                },
                {
                    "full_name": "DevByPurva/secret-repo",
                    "private": True,
                    "fork": False,
                    "stargazers_count": 10,
                    "forks_count": 3,
                },
            ],
            {"link": '<https://api.github.com/users/DevByPurva/repos?page=2>; rel="next"'},
        )
        repos_page2 = (
            [
                {
                    "full_name": "DevByPurva/repo-b",
                    "private": False,
                    "fork": False,
                    "stargazers_count": 3,
                    "forks_count": 1,
                    "languages_url": "https://api.github.com/repos/DevByPurva/repo-b/languages",
                },
            ],
            {},
        )
        lang_a = ({"Python": 3000, "JavaScript": 1000}, {})
        lang_b = ({"Python": 1000, "TypeScript": 5000}, {})

        with patch.object(
            ps,
            "request_json",
            side_effect=[user_resp, repos_page1, repos_page2, lang_a, lang_b],
        ):
            stats = ps.collect_profile_stats("DevByPurva")

        self.assertEqual(stats["public_repos"], 2)
        self.assertEqual(stats["total_stars"], 8)
        self.assertEqual(stats["total_forks"], 3)
        self.assertEqual(stats["followers"], 42)

        top_langs = stats["top_languages"]
        self.assertEqual([l["name"] for l in top_langs], ["TypeScript", "Python", "JavaScript"])
        self.assertAlmostEqual(top_langs[0]["percent"], 50.0)
        self.assertAlmostEqual(top_langs[1]["percent"], 40.0)
        self.assertAlmostEqual(top_langs[2]["percent"], 10.0)

    def test_empty_language_data_renders_valid_svg(self) -> None:
        self.assertEqual(ps.compute_top_languages({}), [])
        stats = {
            "username": "DevByPurva",
            "public_repos": 0,
            "total_stars": 0,
            "total_forks": 0,
            "followers": 0,
            "top_languages": [],
            "updated_at": "2026-12-05",
        }
        stats_svg = ps.render_stats_svg(stats)
        langs_svg = ps.render_langs_svg(stats)
        ET.fromstring(stats_svg)
        ET.fromstring(langs_svg)
        self.assertIn("No public language data available", langs_svg)

    def test_svg_xml_escaping(self) -> None:
        stats = {
            "username": 'Dev&"Purva"<1>',
            "public_repos": 1,
            "total_stars": 0,
            "total_forks": 0,
            "followers": 0,
            "top_languages": [
                {"name": "C++ & <XML>", "bytes": 100, "percent": 100.0, "color": "#A78BFA"}
            ],
            "updated_at": "2026-12-05",
        }
        stats_svg = ps.render_stats_svg(stats)
        langs_svg = ps.render_langs_svg(stats)
        ET.fromstring(stats_svg)
        ET.fromstring(langs_svg)
        self.assertIn("C++ &amp; &lt;XML&gt;", langs_svg)

    def test_preserves_existing_svgs_on_api_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            stats_path = Path(tmpdir) / "github-stats.svg"
            langs_path = Path(tmpdir) / "top-langs.svg"
            stats_path.write_text("<svg>old-stats</svg>", encoding="utf-8")
            langs_path.write_text("<svg>old-langs</svg>", encoding="utf-8")

            with (
                patch.object(ps, "STATS_OUTPUT_PATH", stats_path),
                patch.object(ps, "LANGS_OUTPUT_PATH", langs_path),
                patch.object(
                    ps, "collect_profile_stats", side_effect=GitHubAPIError("HTTP 503")
                ),
            ):
                exit_code = ps.main()

            self.assertEqual(exit_code, 1)
            self.assertEqual(stats_path.read_text(encoding="utf-8"), "<svg>old-stats</svg>")
            self.assertEqual(langs_path.read_text(encoding="utf-8"), "<svg>old-langs</svg>")

    def test_top_languages_limits_to_six_and_sorts_deterministically(self) -> None:
        raw_bytes = {
            "Python": 400,
            "TypeScript": 200,
            "Java": 150,
            "CSS": 100,
            "HTML": 50,
            "Shell": 50,
            "Dockerfile": 50,
        }
        top = ps.compute_top_languages(raw_bytes, limit=6)
        self.assertEqual(len(top), 6)
        self.assertEqual(
            [item["name"] for item in top],
            ["Python", "TypeScript", "Java", "CSS", "Dockerfile", "HTML"],
        )
        self.assertAlmostEqual(top[0]["percent"], 40.0)

    def test_main_writes_both_svgs_atomically_without_tmp_leftover(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            stats_path = Path(tmpdir) / "github-stats.svg"
            langs_path = Path(tmpdir) / "top-langs.svg"
            mock_stats = {
                "username": "DevByPurva",
                "public_repos": 12,
                "total_stars": 25,
                "total_forks": 4,
                "followers": 18,
                "top_languages": [
                    {"name": "Python", "bytes": 600, "percent": 60.0, "color": "#A78BFA"},
                    {"name": "TypeScript", "bytes": 400, "percent": 40.0, "color": "#C084FC"},
                ],
                "updated_at": "2026-12-05",
            }
            with (
                patch.object(ps, "STATS_OUTPUT_PATH", stats_path),
                patch.object(ps, "LANGS_OUTPUT_PATH", langs_path),
                patch.object(ps, "collect_profile_stats", return_value=mock_stats),
            ):
                exit_code = ps.main()

            self.assertEqual(exit_code, 0)
            self.assertTrue(stats_path.exists())
            self.assertTrue(langs_path.exists())
            self.assertEqual(list(Path(tmpdir).glob("*.tmp")), [])
            ET.fromstring(stats_path.read_text(encoding="utf-8"))
            ET.fromstring(langs_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()

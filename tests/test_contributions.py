import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import sync_contributions as sync


def pull(
    repository, number, *, title="A fix", body="", visibility="PUBLIC", stars=13
):
    return {
        "number": number,
        "title": title,
        "body": body,
        "url": f"https://github.com/{repository}/pull/{number}",
        "mergedAt": "2026-11-26T10:41:24Z",
        "repository": {
            "nameWithOwner": repository,
            "stargazerCount": stars,
            "visibility": visibility,
        },
    }


def connection(nodes, count=None, next_cursor=None):
    return {
        "nodes": nodes,
        "totalCount": len(nodes) if count is None else count,
        "pageInfo": {"hasNextPage": next_cursor is not None, "endCursor": next_cursor},
    }


class ContributionsTests(unittest.TestCase):
    def test_public_external_merges_include_new_projects_and_only_linked_tickets(self):
        django = pull(
            "django/django",
            123,
            title="Fixed #72, #73 -- Preserved flags (see PR #91).",
            body="#### Trac ticket number\n\n<!-- ticket-1 -->\nticket-72\n"
            "https://code.djangoproject.com/ticket/74\n\n"
            "#### Branch description\nSee ticket-89 and #93.",
        )
        excluded = [
            pull("CLEISSON-LABS/tool", 1),
            pull("Cleissonom/fork", 2),
            pull("AuditStream/demo", 3),
            pull("owner/private", 4, visibility="PRIVATE"),
            pull("solrachix/ask-me-bro", 1),
            pull("django/django", 22332),
            pull("django/django", 22333),
        ]
        selected = [
            django,
            pull("future/repository", 5, title="Fixed #102 -- A fix"),
            pull("solrachix/ask-me-bro", 2),
        ]
        levels = {72: "Normal", 73: "Release blocker", 74: "Low"}
        with (
            patch.object(
                sync,
                "github_page",
                side_effect=[
                    connection(excluded, 10, "page-two"),
                    connection(selected, 10),
                ],
            ) as github,
            patch.object(
                sync, "ticket_severity", side_effect=levels.__getitem__
            ) as trac,
        ):
            repos = sync.collect()
        self.assertEqual(
            [args.args[0] for args in github.call_args_list], [None, "page-two"]
        )
        self.assertEqual(trac.call_count, 3)
        by_name = {repo["name"]: repo["pullRequests"] for repo in repos}
        self.assertEqual(
            set(by_name), {"django/django", "future/repository", "solrachix/ask-me-bro"}
        )
        self.assertEqual([pr["number"] for pr in by_name["django/django"]], [123])
        self.assertEqual(
            by_name["django/django"][0]["tickets"],
            [{"number": n, "severity": levels[n]} for n in levels],
        )
        self.assertEqual(by_name["future/repository"][0]["tickets"], [])

    def test_only_public_upstream_details_are_requested(self):
        upstream = {**pull("new/project", 11), "id": "public-id"}
        private = {**pull("my/private", 5, visibility="PRIVATE"), "id": "private-id"}
        page = {"user": {"pullRequests": connection([upstream, private])}}
        with patch.object(
            sync, "graphql", side_effect=[page, {"nodes": [upstream]}]
        ) as graphql:
            sync.github_page(None)
        self.assertEqual(graphql.call_args_list[-1].args[1], {"ids": ["public-id"]})
        with (
            patch.object(sync, "graphql", side_effect=[page, {"nodes": [None]}]),
            self.assertRaises(ValueError),
        ):
            sync.github_page(None)

    def test_unlinked_pr_is_not_assigned_a_ticket_or_a_severity(self):
        self.assertEqual(
            sync.ticket_numbers(
                "Revert PR #123",
                "#### Trac ticket number\nNone\n"
                "#### Branch description\nSee https://code.djangoproject.com/ticket/72",
            ),
            [],
        )

    def test_refuses_incomplete_discovery_and_wrong_ticket_data(self):
        with (
            patch.object(sync, "github_page", return_value=connection([], 2)),
            self.assertRaises(ValueError),
        ):
            sync.collect()
        with self.assertRaises(ValueError):
            sync.parse_severity("id,severity\n74,Low\n", 72)
        self.assertEqual(
            sync.parse_severity('id,summary,severity\n72,"a,b",Normal\n', 72), "Normal"
        )

    def test_refresh_preserves_unmanaged_text_and_running_twice_keeps_outputs(self):
        readme = Path(__file__).resolve().parents[1].joinpath("README.md").read_text()
        pr = pull("django/django", 1)
        entry = {k: pr[k] for k in ("number", "title", "url", "mergedAt")}
        entry["tickets"] = [{"number": 72, "severity": "Normal"}]
        repos = [{"name": "django/django", "stars": 10, "pullRequests": [entry]}]
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(sync, "collect", return_value=repos),
        ):
            root = Path(tmp)
            profile = root / "README.md"
            feed = root / "contributions.json"
            profile.write_text("User prefix\n" + readme + "\nUser suffix\n")
            sync.refresh(root, "2026-11-01")
            generated = profile.read_text()
            self.assertTrue(generated.startswith("User prefix\n"))
            self.assertTrue(generated.endswith("\nUser suffix\n"))
            self.assertIn("1 merged fix", generated)
            summary = generated.split("<!-- upstream-work:start -->")[1].split(
                "<!-- upstream-work:end -->"
            )[0]
            self.assertIn("[django/django]", summary)
            self.assertNotIn("Django ticket severities", summary)
            self.assertNotIn("https://code.djangoproject.com/ticket/72", summary)
            self.assertNotIn("Normal", summary)
            first = feed.read_bytes()
            self.assertEqual(json.loads(first)["repositories"], repos)
            sync.refresh(root, "2026-11-02")
            self.assertEqual(feed.read_bytes(), first)
            self.assertEqual(profile.read_text(), generated)
            with (
                patch.object(sync, "collect", side_effect=OSError("Trac unavailable")),
                self.assertRaises(OSError),
            ):
                sync.refresh(root, "2026-11-03")
            self.assertEqual(feed.read_bytes(), first)
            self.assertEqual(profile.read_text(), generated)

    def test_profile_logos_include_nodejs_zed_and_pytest_and_reference_existing_assets(
        self,
    ):
        root = Path(__file__).resolve().parents[1]
        summary = sync.profile_summary(
            [
                {
                    "name": "nodejs/node",
                    "stars": 123700,
                    "pullRequests": [pull("nodejs/node", 67760)],
                },
                {
                    "name": "zed-industries/zed",
                    "stars": 96000,
                    "pullRequests": [pull("zed-industries/zed", 67428)],
                },
                {
                    "name": "pytest-dev/pytest",
                    "stars": 14900,
                    "pullRequests": [pull("pytest-dev/pytest", 15418)],
                },
            ]
        )
        self.assertIn('src="assets/node.webp#gh-light-mode-only"', summary)
        self.assertIn('src="assets/node-dark.webp#gh-dark-mode-only"', summary)
        self.assertIn('src="assets/zed.webp#gh-light-mode-only"', summary)
        self.assertIn('src="assets/zed-dark.webp#gh-dark-mode-only"', summary)
        self.assertIn('src="assets/pytest.webp"', summary)
        for repo, markup in sync.LOGOS.items():
            for src in sync.re.findall(r'src="([^"#]+)', markup):
                self.assertTrue(
                    (root / src).is_file(), f"Missing logo asset {src} for {repo}"
                )

    def test_repositories_are_sorted_by_stars_descending(self):
        nodes = [
            pull("low/many-prs", 1, stars=100),
            pull("low/many-prs", 2, stars=100),
            pull("mid/repo", 1, stars=5000),
            pull("high/single-pr", 1, stars=96000),
            pull("tie/beta", 1, stars=5000),
        ]
        with patch.object(sync, "github_page", return_value=connection(nodes)):
            repos = sync.collect()
        self.assertEqual(
            [repo["name"] for repo in repos],
            ["high/single-pr", "mid/repo", "tie/beta", "low/many-prs"],
        )

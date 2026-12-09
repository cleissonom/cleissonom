"""Refresh the public contribution feed and its GitHub profile summary."""

import csv
import io
import json
import os
import re
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from urllib.request import Request, urlopen

AUTHOR = "cleissonom"
OWNERS = {AUTHOR, "cleisson-labs", "auditstream"}
EXCLUDED = {
    ("solrachix/ask-me-bro", 1),
    # Django reverted this change in c2478276 (main) and 9f7d4fe (stable/6.1.x).
    ("django/django", 22332),
    # Django reverted this change in 2f3b1ef1 (main) and ec33fea (stable/6.1.x).
    ("django/django", 22333),
}
DJANGO = "django/django"
TRAC = "https://code.djangoproject.com/ticket/"

PULL_REQUESTS = """
query($author: String!, $cursor: String) {
  user(login: $author) {
    pullRequests(states: MERGED, first: 100, after: $cursor,
                 orderBy: {field: CREATED_AT, direction: ASC}) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes { id number repository { nameWithOwner visibility } }
    }
  }
}
"""

PUBLIC_DETAILS = """
query($ids: [ID!]!) {
  nodes(ids: $ids) {
    ... on PullRequest {
      id number title body url mergedAt
      repository { nameWithOwner visibility stargazerCount }
    }
  }
}
"""

# Artwork maintained by this profile. New repositories only need their name.
LOGOS = {
    DJANGO: (
        '<img src="assets/django.webp#gh-light-mode-only" alt="Django" width="60">'
        '<img src="assets/django-dark.webp#gh-dark-mode-only" alt="Django" width="60">'
    ),
    "aws-powertools/powertools-lambda-python": (
        '<img src="assets/aws.webp#gh-light-mode-only" alt="AWS" width="45">'
        '<img src="assets/aws-dark.webp#gh-dark-mode-only" alt="AWS" width="45">'
    ),
    "netflix-skunkworks/service-capacity-modeling": '<img src="assets/netflix.webp" alt="Netflix" width="20">',
    "zed-industries/zed": (
        '<img src="assets/zed.webp#gh-light-mode-only" alt="Zed" width="60">'
        '<img src="assets/zed-dark.webp#gh-dark-mode-only" alt="Zed" width="60">'
    ),
    "pytest-dev/pytest": '<img src="assets/pytest.webp" alt="pytest" width="40">',
    "nodejs/node": (
        '<img src="assets/node.webp#gh-light-mode-only" alt="Node.js" width="60">'
        '<img src="assets/node-dark.webp#gh-dark-mode-only" alt="Node.js" width="60">'
    ),
}
TITLE_TICKETS = re.compile(
    r"^(?:\[[^\]\n]+\]\s*)?(?:Fixed|Fixes|Refs)\s+"
    r"(#\d+(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+)#\d+)*)\s*(?:--|—|$)",
    re.IGNORECASE,
)


def graphql(query, variables):
    payload = {"query": query, "variables": variables}
    request = Request(
        "https://api.github.com/graphql",
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}",
            "Content-Type": "application/json",
            "User-Agent": "cleissonom-profile",
        },
    )
    with urlopen(request, timeout=30) as response:
        result = json.load(response)
    if result.get("errors"):
        raise ValueError(
            "GitHub returned GraphQL errors; refusing a partial contribution feed"
        )
    return result["data"]


def is_upstream(pull):
    repo = pull["repository"]
    name = repo["nameWithOwner"].lower()
    return (
        repo["visibility"] == "PUBLIC"
        and name.split("/")[0] not in OWNERS
        and (name, pull["number"]) not in EXCLUDED
    )


def github_page(cursor):
    data = graphql(PULL_REQUESTS, {"author": AUTHOR, "cursor": cursor})
    page = data["user"]["pullRequests"]
    # Only request titles and descriptions of public, eligible contributions.
    ids = [node["id"] for node in page["nodes"] if is_upstream(node)]
    if ids:
        details = graphql(PUBLIC_DETAILS, {"ids": ids})["nodes"]
        if [node and node["id"] for node in details] != ids:
            raise ValueError("GitHub returned incomplete public pull request details")
        by_id = {node["id"]: node for node in details}
        page["nodes"] = [by_id.get(node["id"], node) for node in page["nodes"]]
    return page


def ticket_numbers(title: str, body: str) -> list[int]:
    prefix = TITLE_TICKETS.match(title)
    numbers = re.findall(r"#(\d+)", prefix[1]) if prefix else []
    body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    heading = re.search(r"(?im)^#{1,6}[ \t]+Trac ticket number[ \t]*\r?$", body)
    if heading:
        section = re.split(r"(?m)^#{1,6}[ \t]+", body[heading.end() :], maxsplit=1)[0]
        numbers.extend(
            re.findall(
                r"(?:(?<![\w/-])ticket-|https://code\.djangoproject\.com/ticket/)(\d+)\b",
                section,
                re.IGNORECASE,
            )
        )
        for line in section.splitlines():
            if re.fullmatch(r"\s*#?\d+(?:\s*,\s*#?\d+)*\s*", line):
                numbers.extend(re.findall(r"\d+", line))
    return list(dict.fromkeys(map(int, numbers)))


def parse_severity(text: str, number: int) -> str:
    rows = list(csv.DictReader(io.StringIO(text)))
    if (
        len(rows) != 1
        or rows[0].get("id") != str(number)
        or not (rows[0].get("severity") or "").strip()
    ):
        raise ValueError(f"Trac returned no valid severity for ticket {number}")
    return rows[0]["severity"].strip()


def ticket_severity(number: int) -> str:
    with urlopen(f"{TRAC}{number}?format=csv", timeout=20) as response:
        return parse_severity(response.read().decode("utf-8-sig"), number)


def merged_pulls():
    cursor = None
    cursors = set()
    seen = set()
    expected = None
    while True:
        page = github_page(cursor)
        if expected is not None and page["totalCount"] != expected:
            raise ValueError(
                "Merged pull requests changed during pagination; retry the sync"
            )
        expected = page["totalCount"]
        for pull in page["nodes"]:
            key = (pull["repository"]["nameWithOwner"].lower(), pull["number"])
            if key in seen:
                raise ValueError(
                    "GitHub returned a duplicate pull request during pagination"
                )
            seen.add(key)
            yield pull
        if not page["pageInfo"]["hasNextPage"]:
            if len(seen) != page["totalCount"]:
                raise ValueError(
                    "GitHub returned an incomplete list of merged pull requests"
                )
            return
        cursor = page["pageInfo"]["endCursor"]
        if not cursor or cursor in cursors:
            raise ValueError("GitHub pagination did not advance")
        cursors.add(cursor)


def contribution(pull, name, severity):
    number = pull["number"]
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", name, re.ASCII) or number < 1:
        raise ValueError("Unexpected GitHub repository or pull request number")
    if (
        not pull["mergedAt"]
        or pull["url"] != f"https://github.com/{name}/pull/{number}"
    ):
        raise ValueError(f"Invalid merged pull request for {name}#{number}")
    entry = {field: pull[field] for field in ("number", "title", "url", "mergedAt")}
    tickets = (
        ticket_numbers(pull["title"], pull["body"]) if name.lower() == DJANGO else []
    )
    entry["tickets"] = [{"number": n, "severity": severity(n)} for n in tickets]
    return entry


def collect():
    repositories = {}
    severity = cache(ticket_severity)
    for pull in merged_pulls():
        if not is_upstream(pull):
            continue
        source = pull["repository"]
        name = source["nameWithOwner"]
        entry = contribution(pull, name, severity)
        repo = repositories.setdefault(
            name, {"name": name, "stars": source["stargazerCount"], "pullRequests": []}
        )
        repo["pullRequests"].append(entry)
    for repo in repositories.values():
        repo["pullRequests"].sort(
            key=lambda pr: (pr["mergedAt"], pr["number"]), reverse=True
        )
    return sorted(
        repositories.values(),
        key=lambda repo: (
            -repo["stars"],
            -len(repo["pullRequests"]),
            repo["name"].lower(),
        ),
    )


def profile_summary(repositories):
    rows = ["| | Repository | Merged PRs | Stars |", "| :---: | --- | :---: | :---: |"]
    for repo in repositories:
        name = repo["name"]
        url = f"https://github.com/{name}"
        merged = f"{url}/pulls?q=is%3Apr+is%3Amerged+author%3A{AUTHOR}"
        count = len(repo["pullRequests"])
        rows.append(
            f"| {LOGOS.get(name.lower(), '')} | [{name}]({url}) | [{count}]({merged}) "
            f"| ![{name} stars](https://img.shields.io/github/stars/{name}?style=social) |"
        )
    return "\n".join(rows)


def replace_section(text: str, name: str, content: str) -> str:
    begin, end = f"<!-- {name}:start -->", f"<!-- {name}:end -->"
    if text.count(begin) != 1 or text.count(end) != 1:
        raise ValueError(f"README must contain one pair of {name} markers")
    prefix, tail = text.split(begin)
    if end not in tail:
        raise ValueError(f"README markers for {name} are out of order")
    return prefix + begin + content + end + tail.split(end, 1)[1]


def refresh(root: Path, today: str) -> None:
    feed = root / "contributions.json"
    readme = root / "README.md"
    previous = json.loads(feed.read_text()) if feed.exists() else {}
    repositories = collect()
    if previous.get("repositories") and not repositories:
        raise ValueError(
            "Refusing to replace the published contributions with an empty result"
        )
    checked = (
        previous["starsCheckedAt"]
        if repositories == previous.get("repositories")
        else today
    )
    data = {"version": 1, "starsCheckedAt": checked, "repositories": repositories}
    count = sum(len(repo["pullRequests"]) for repo in repositories)
    label = f"**{count} merged {'fix' if count == 1 else 'fixes'}**"
    markdown = replace_section(readme.read_text(), "upstream-count", label)
    markdown = replace_section(
        markdown, "upstream-work", f"\n\n{profile_summary(repositories)}\n\n"
    )
    # Finish fetching and rendering both files before changing the working tree.
    feed.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    readme.write_text(markdown)


if __name__ == "__main__":
    refresh(Path(__file__).resolve().parents[1], datetime.now(UTC).date().isoformat())

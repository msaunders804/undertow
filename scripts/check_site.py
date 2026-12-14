"""Fetch the pages that matter on a running Undertow site and fail loudly if any is wrong.

Run by `.github/workflows/post-deploy.yml` after every merge to `main`, and by hand:

    python scripts/check_site.py https://undertowsports.com
    python scripts/check_site.py https://undertowsports.com --commit <sha> --wait 900

Standard library only, so it runs anywhere with Python and never needs the app installed.
With `--commit` it first waits until `/healthz` reports that commit, so it tests the new release
and not the one it replaced.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

USER_AGENT = "UndertowSiteCheck/1.0"
TIMEOUT = 30


@dataclass(frozen=True)
class Reply:
    status: int
    location: str
    content_type: str
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


@dataclass(frozen=True)
class Check:
    """One page and what must be true of it. `redirect_to` is a path; `contains` is page text."""

    path: str
    status: int = 200
    contains: str = ""
    redirect_to: str = ""
    content_type: str = "text/html"


# Every public section, one old address per kind of redirect, and the files pages depend on.
CHECKS = (
    Check("/", contains="Undertow"),
    Check("/pwhl/games", contains="/pwhl/games/"),
    Check("/pwhl/basics", contains="Words you"),
    Check("/pwhl/teams", contains="/pwhl/teams/"),
    Check("/pwhl/stats"),
    Check("/pwhl/records"),
    Check("/pwhl/predictions"),
    Check("/pwhl/playoff-race"),
    Check("/pwhl/track-record"),
    Check("/how-predictions-work"),
    Check("/share", contains="/share/"),
    Check("/login"),
    Check("/static/tokens.css", content_type="text/css"),
    Check("/share/og/site.png", content_type="image/png"),
    Check("/games", status=308, redirect_to="/pwhl/games"),
    Check("/teams/tor", status=308, redirect_to="/pwhl/teams/tor"),
    Check("/pwhl/games/0", status=404),
)

# Pages whose address changes with the data: take the first one each list page links to.
FOLLOW = (
    ("/pwhl/games", r'href="(/pwhl/games/\d+)"', "text/html"),
    ("/pwhl/teams", r'href="(/pwhl/teams/[a-z]+)"', "text/html"),
    ("/share", r'src="(/share/[^"]+\.png[^"]*)"', "image/png"),
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def fetch(base: str, path: str) -> Reply:
    request = urllib.request.Request(base.rstrip("/") + path, headers={"User-Agent": USER_AGENT})
    try:
        with _OPENER.open(request, timeout=TIMEOUT) as response:
            return _reply(response.status, response.headers, response.read())
    except urllib.error.HTTPError as error:
        return _reply(error.code, error.headers, error.read())


def _reply(status: int, headers, body: bytes) -> Reply:
    return Reply(status, headers.get("Location", ""), headers.get("Content-Type", ""), body)


def problem(check: Check, reply: Reply, base: str = "") -> str:
    """What is wrong with this reply, in one line, or "" when it is as expected. Pure."""
    if reply.status != check.status:
        return f"{check.path}: expected status {check.status}, got {reply.status}"
    if check.redirect_to:
        target = reply.location.removeprefix(base.rstrip("/")) if base else reply.location
        if target != check.redirect_to:
            return (
                f"{check.path}: expected a redirect to {check.redirect_to}, got {target or 'none'}"
            )
        return ""
    if check.status != 200:
        return ""
    if not reply.content_type.startswith(check.content_type):
        return f"{check.path}: expected {check.content_type}, got {reply.content_type or 'none'}"
    if not reply.body:
        return f"{check.path}: the page is empty"
    if check.contains and check.contains not in reply.text:
        return f"{check.path}: the page does not contain {check.contains!r}"
    return ""


def first_link(page: str, pattern: str) -> str:
    """The first address in `page` matching `pattern`, with HTML's `&amp;` undone. Pure."""
    found = re.search(pattern, page)
    return found.group(1).replace("&amp;", "&") if found else ""


def run(base: str, get=fetch) -> list[str]:
    """Every problem found on the site at `base`; an empty list means all is well."""
    problems = []
    pages: dict[str, Reply] = {}
    for check in CHECKS:
        try:
            reply = get(base, check.path)
        except OSError as error:
            problems.append(f"{check.path}: could not be fetched ({error})")
            continue
        pages[check.path] = reply
        found = problem(check, reply, base)
        if found:
            problems.append(found)
    for source, pattern, content_type in FOLLOW:
        if source not in pages or pages[source].status != 200:
            continue  # already reported above
        path = first_link(pages[source].text, pattern)
        if not path:
            continue  # nothing to follow yet, for example no finished games
        try:
            found = problem(Check(path, content_type=content_type), get(base, path), base)
        except OSError as error:
            found = f"{path}: could not be fetched ({error})"
        if found:
            problems.append(found)
    return problems


def live_commit(base: str, get=fetch) -> str:
    try:
        reply = get(base, "/healthz")
        return str(json.loads(reply.text).get("commit", "")) if reply.status == 200 else ""
    except (OSError, ValueError):
        return ""


def wait_for(base: str, commit: str, seconds: int, get=fetch, sleep=time.sleep) -> bool:
    """Wait until the site reports `commit`. The site shows 12 characters, so compare a prefix."""
    waited = 0
    while True:
        live = live_commit(base, get)
        if live and commit.startswith(live):
            return True
        if waited >= seconds:
            return False
        sleep(15)
        waited += 15


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("base", help="the site's address, for example https://undertowsports.com")
    parser.add_argument("--commit", default="", help="wait until the site is running this commit")
    parser.add_argument("--wait", type=int, default=900, help="how long to wait for it, in seconds")
    args = parser.parse_args(argv)

    if args.commit and not wait_for(args.base, args.commit, args.wait):
        live = live_commit(args.base) or "unknown"
        wanted = args.commit[:12]
        print(f"FAILED: after {args.wait}s the site is on commit {live}, not {wanted}.")
        print("The deploy may have failed or still be running: look at the web service in Railway.")
        return 1

    problems = run(args.base)
    for line in problems:
        print(f"FAILED: {line}")
    checked = len(CHECKS) + len(FOLLOW)
    print(f"{checked - len(problems)} of {checked} checks passed on {args.base}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

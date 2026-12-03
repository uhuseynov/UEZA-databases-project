#!/usr/bin/env python3
"""The article list of the scaled corpus: the 262 articles plus the pages they link to most.

Distractors that are easy to tell apart prove little, so the added pages are the neighbours of
the corpus: every title the 262 articles link to (article_links) is ranked by how many of them
link to it, and the most-linked pages are added until the list reaches --target articles.
A question about "Q-learning" then competes with "Markov decision process", "Reward function"
and the like, not with random Wikipedia pages.

Each candidate is resolved through the MediaWiki API, 50 titles per request and one request per
second (a 429 answer is retried after the wait the server asks for): redirects are
followed, and missing pages, disambiguation pages, pages outside the article namespace, lists
("List of ...", the same rule as data/build_article_list.py), pages shorter than 3,000 bytes
and pages already in the corpus are left out. The added pages are loaded at their revision of
the snapshot's newest edit date (2026-10-04T19:29:16Z), so the scaled corpus is a snapshot of
the same moment. It also prints the corpus articles whose page no longer exists on Wikipedia
(a fresh ingest fails on those; the snapshot still holds them).

Writes experiments/scale/articles_scaled.csv in the format of data/articles.csv: the 262 rows
unchanged, then the added pages with root_category "Linked neighbour" and, as category, how many
corpus articles link to them. Needs the compose database with the 262 articles (for their
links) and access to en.wikipedia.org:

    uv run python experiments/scale/build_list.py --target 2620
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT_CSV = ROOT / "data" / "articles.csv"
OUTPUT = Path(__file__).resolve().parent / "articles_scaled.csv"
API = "https://en.wikipedia.org/w/api.php"
ROOT_CATEGORY = "Linked neighbour"
BAD_STARTS = ("List of", "Outline of", "Index of", "Timeline of", "Glossary of")
MIN_LENGTH = 3000
PAUSE = 1.0  # seconds between two API requests
COLUMNS = ["title", "pageid", "length", "last_edit", "root_category", "category"]


@dataclass(slots=True, frozen=True)
class Page:
    title: str
    page_id: int
    length: int
    links: int  # how many corpus articles link to it


def rank_candidates(link_counts: dict[str, int], corpus_titles: set[str]) -> list[str]:
    """Linked titles that are not corpus articles, most-linked first, ties by title."""
    candidates = [title for title in link_counts if title not in corpus_titles]
    return sorted(candidates, key=lambda title: (-link_counts[title], title))


def resolve_batch(response: dict, titles: Iterable[str]) -> dict[str, Page | None]:
    """Map each requested title to the page it resolves to, or None if it is left out."""

    query = response.get("query", {})
    renamed = {
        step["from"]: step["to"]
        for step in (*query.get("normalized", []), *query.get("redirects", []))
    }
    pages = {page["title"]: page for page in query.get("pages", [])}

    def final(title: str) -> str:
        seen: set[str] = set()
        while title in renamed and title not in seen:
            seen.add(title)
            title = renamed[title]
        return title

    resolved: dict[str, Page | None] = {}
    for title in titles:
        page = pages.get(final(title))
        if (
            page is None
            or page.get("missing")
            or page.get("invalid")
            or page.get("ns") != 0
            or "disambiguation" in page.get("pageprops", {})
            or page["title"].startswith(BAD_STARTS)
            or page.get("length", 0) < MIN_LENGTH
        ):
            resolved[title] = None
        else:
            resolved[title] = Page(page["title"], int(page["pageid"]), int(page["length"]), 0)
    return resolved


def select_pages(
    ranked: list[str],
    link_counts: dict[str, int],
    resolutions: Iterable[dict[str, Page | None]],
    *,
    corpus_ids: set[int],
    wanted: int,
) -> list[Page]:
    """The first ``wanted`` distinct pages, in the order of ``ranked``; a page reached through
    several titles (redirects) counts the links of all of them."""

    resolved: dict[str, Page | None] = {}
    for batch in resolutions:
        resolved.update(batch)

    by_id: dict[int, Page] = {}
    order: list[int] = []
    for title in ranked:
        page = resolved.get(title)
        if page is None or page.page_id in corpus_ids:
            continue
        if page.page_id in by_id:
            known = by_id[page.page_id]
            by_id[page.page_id] = Page(
                known.title, known.page_id, known.length, known.links + link_counts[title]
            )
            continue
        by_id[page.page_id] = Page(page.title, page.page_id, page.length, link_counts[title])
        order.append(page.page_id)
    return [by_id[page_id] for page_id in order[:wanted]]


def missing_page_ids(response: dict) -> set[int]:
    """The page ids of a ``pageids=`` query that no longer exist on Wikipedia."""
    pages = response.get("query", {}).get("pages", [])
    return {int(page["pageid"]) for page in pages if page.get("missing")}


def batched(items: list, size: int) -> Iterator[list]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


# ------------------------------------------------------------------ I/O


def read_link_counts() -> dict[str, int]:
    import pymysql

    from src.config import settings

    conn = pymysql.connect(
        host=settings.mariadb_host,
        port=settings.mariadb_port,
        user=settings.mariadb_user,
        password=settings.mariadb_password,
        database=settings.mariadb_database,
    )
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT linked_title, COUNT(DISTINCT article_id) FROM article_links "
                "GROUP BY linked_title"
            )
            return {title: int(count) for title, count in cursor.fetchall()}
    finally:
        conn.close()


def fetch(titles: list[str], client) -> dict:
    return query(
        {
            "redirects": "1",
            "prop": "info|pageprops",
            "ppprop": "disambiguation",
            "titles": "|".join(titles),
        },
        client,
    )


def retry_after(value: str | None, attempt: int) -> float:
    """Seconds to wait before the next attempt: the server's Retry-After (seconds or an HTTP
    date) if it sent one, else 15 s more per attempt; never more than 5 minutes."""
    wait = 15.0 * attempt
    if value:
        try:
            wait = float(value)
        except ValueError:
            try:
                when = parsedate_to_datetime(value)
                wait = (when - datetime.now(when.tzinfo)).total_seconds()
            except TypeError, ValueError:
                pass
    return min(max(wait, 1.0), 300.0)


_last_request = 0.0


def query(extra: dict[str, str], client, *, attempts: int = 8) -> dict:
    """One API query, at most one per PAUSE seconds. A 429 or 5xx answer and a maxlag error
    are retried after the wait the server asks for."""
    global _last_request
    params = {"action": "query", "format": "json", "formatversion": "2", "maxlag": "5", **extra}
    for attempt in range(1, attempts + 1):
        time.sleep(max(0.0, _last_request + PAUSE - time.monotonic()))
        _last_request = time.monotonic()
        response = client.get(API, params=params)
        if response.status_code == 200:
            data = response.json()
            error = data.get("error")
            if not error:
                return data
            if error.get("code") != "maxlag":
                raise RuntimeError(f"MediaWiki error: {error}")
        elif response.status_code not in (429, 502, 503, 504):
            response.raise_for_status()
        wait = retry_after(response.headers.get("Retry-After"), attempt)
        print(
            f"  HTTP {response.status_code}: waiting {wait:.0f} s (attempt {attempt} of {attempts})"
        )
        time.sleep(wait)
    raise RuntimeError("MediaWiki kept refusing the requests; run the script again later")


def main() -> None:
    import httpx

    from src.config import settings

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--target", type=int, default=2620, help="articles in the list")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()

    with SNAPSHOT_CSV.open(encoding="utf-8", newline="") as handle:
        corpus = list(csv.DictReader(handle))
    corpus_titles = {row["title"] for row in corpus}
    corpus_ids = {int(row["pageid"]) for row in corpus}
    as_of = max(row["last_edit"] for row in corpus)
    wanted = args.target - len(corpus)
    if wanted < 1:
        sys.exit(f"--target must be larger than the {len(corpus)} corpus articles")

    link_counts = read_link_counts()
    ranked = rank_candidates(link_counts, corpus_titles)
    print(f"{len(link_counts)} linked titles, {len(ranked)} outside the corpus; want {wanted}")

    resolutions: list[dict[str, Page | None]] = []
    found = 0
    headers = {"User-Agent": settings.mediawiki_user_agent}
    with httpx.Client(headers=headers, timeout=30) as client:
        gone: set[int] = set()
        for ids in batched(sorted(corpus_ids), 50):
            gone |= missing_page_ids(query({"pageids": "|".join(map(str, ids))}, client))
        for row in corpus:
            if int(row["pageid"]) in gone:
                print(f"no longer on Wikipedia: {row['title']} (page id {row['pageid']})")

        for number, titles in enumerate(batched(ranked, 50), start=1):
            batch = resolve_batch(fetch(titles, client), titles)
            resolutions.append(batch)
            found += sum(page is not None for page in batch.values())
            if number % 10 == 0:
                print(f"  {number * 50} titles checked, {found} usable so far")
            # Generous margin: the list can lose a few pages to duplicates (redirects).
            if found >= wanted * 1.05 + 50:
                break

    pages = select_pages(ranked, link_counts, resolutions, corpus_ids=corpus_ids, wanted=wanted)
    if len(pages) < wanted:
        print(f"warning: only {len(pages)} usable pages for {wanted} wanted")

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, lineterminator="\n")
        writer.writeheader()
        for row in corpus:
            writer.writerow({column: row[column] for column in COLUMNS})
        for page in pages:
            writer.writerow(
                {
                    "title": page.title,
                    "pageid": page.page_id,
                    "length": page.length,
                    "last_edit": as_of,
                    "root_category": ROOT_CATEGORY,
                    "category": f"linked from {page.links} corpus articles",
                }
            )
    print(f"Wrote {args.output}: {len(corpus)} corpus articles + {len(pages)} linked neighbours")


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    main()

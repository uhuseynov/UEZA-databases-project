"""The scaled corpus list: ranking the linked titles and resolving them through MediaWiki."""

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location(
    "build_list", ROOT / "experiments" / "scale" / "build_list.py"
)
build_list = importlib.util.module_from_spec(spec)
# The dataclass in the script looks its module up while the class is created.
sys.modules["build_list"] = build_list
spec.loader.exec_module(build_list)
Page = build_list.Page


def test_candidates_are_ranked_by_links_then_title():
    counts = {"Q-learning": 9, "Reward function": 4, "Markov decision process": 4, "SARSA": 1}

    ranked = build_list.rank_candidates(counts, corpus_titles={"Q-learning"})

    assert ranked == ["Markov decision process", "Reward function", "SARSA"]


def api(pages, redirects=(), normalized=()):
    return {
        "query": {
            "pages": pages,
            "redirects": [{"from": a, "to": b} for a, b in redirects],
            "normalized": [{"from": a, "to": b} for a, b in normalized],
        }
    }


def page(title, pageid, length=5000, **extra):
    return {"title": title, "pageid": pageid, "ns": 0, "length": length, **extra}


def test_resolve_follows_normalisation_and_redirects_and_leaves_out_the_rest():
    response = api(
        [
            page("Markov decision process", 1),
            page("Mercury", 2, pageprops={"disambiguation": ""}),
            page("List of algorithms", 3),
            page("Stub", 4, length=900),
            page("Category:Robots", 5, ns=14),
            {"title": "Gone", "missing": True, "ns": 0},
        ],
        redirects=[("MDP", "Markov decision process")],
        normalized=[("mDP", "MDP")],
    )
    titles = ["mDP", "Mercury", "List of algorithms", "Stub", "Category:Robots", "Gone", "Absent"]

    resolved = build_list.resolve_batch(response, titles)

    assert resolved["mDP"] == Page("Markov decision process", 1, 5000, 0)
    assert all(resolved[title] is None for title in titles[1:])


def test_select_merges_redirects_skips_the_corpus_and_keeps_the_ranking():
    counts = {"MDP": 5, "Markov decision process": 3, "Reward": 2, "Q-learning": 2, "Agent": 1}
    resolutions = [
        {
            "MDP": Page("Markov decision process", 1, 5000, 0),
            "Markov decision process": Page("Markov decision process", 1, 5000, 0),
            "Reward": Page("Reward function", 2, 4000, 0),
            "Q-learning": Page("Q-learning", 99, 8000, 0),
            "Agent": None,
        }
    ]
    ranked = ["MDP", "Markov decision process", "Q-learning", "Reward", "Agent"]

    pages = build_list.select_pages(ranked, counts, resolutions, corpus_ids={99}, wanted=5)

    assert pages == [
        Page("Markov decision process", 1, 5000, 8),
        Page("Reward function", 2, 4000, 2),
    ]


def test_select_stops_at_the_wanted_number():
    counts = {"A": 3, "B": 2, "C": 1}
    resolutions = [{t: Page(t, i, 5000, 0) for i, t in enumerate("ABC", start=1)}]

    pages = build_list.select_pages(
        ["A", "B", "C"], counts, resolutions, corpus_ids=set(), wanted=2
    )

    assert [p.title for p in pages] == ["A", "B"]


def test_missing_page_ids_names_the_deleted_pages():
    response = {"query": {"pages": [page("Q-learning", 7), {"pageid": 12, "missing": True}]}}

    assert build_list.missing_page_ids(response) == {12}


def test_retry_after_uses_the_server_value_and_falls_back_per_attempt():
    assert build_list.retry_after("20", attempt=1) == 20.0
    assert build_list.retry_after(None, attempt=2) == 30.0
    assert build_list.retry_after("Wed, 21 Oct 2015 07:28:00 GMT", attempt=1) == 1.0  # past
    assert build_list.retry_after("3600", attempt=1) == 300.0
    assert build_list.retry_after("soon", attempt=3) == 45.0

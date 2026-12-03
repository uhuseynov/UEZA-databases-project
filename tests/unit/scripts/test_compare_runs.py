"""Comparing runs question by question: index recall per group and the questions that differ."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("compare_runs", ROOT / "scripts" / "compare_runs.py")
compare_runs = importlib.util.module_from_spec(spec)
# The dataclasses in the script look their module up while the classes are created.
sys.modules["compare_runs"] = compare_runs
spec.loader.exec_module(compare_runs)


def question(qid, chunk_ids, distance, *, answerable=True, filtered=False, error=None):
    return {
        "id": qid,
        "answerable": answerable,
        "filtered": filtered,
        "chunk_ids": chunk_ids,
        "top_distance": distance,
        "error": error,
    }


def run(label, questions, chunks=100):
    return {
        "kind": "evaluation",
        "label": label,
        "created_at": "2026-12-02T17:02:25+00:00",
        "environment": {"chunks": chunks},
        "metrics": {
            "retrieval": {"all": {"recall@10": 0.95, "mrr": 0.733}},
            "latency": {"all": {"mean_ms": 7.58}, "run_to_run": {"std_ms": 0.49}},
        },
        "questions": questions,
    }


EXACT = run(
    "exact",
    [
        question("1", list(range(10)), 0.2),
        question("2", list(range(10, 20)), 0.3, filtered=True),
        question("3", list(range(20, 30)), 0.45, answerable=False),
    ],
)


def test_recall_per_group_and_the_questions_that_differ():
    index = run(
        "final-2",
        [
            question("1", [9, 8, 7, 6, 5, 4, 3, 2, 1, 0], 0.2),  # same set, other order
            question("2", list(range(10, 20)), 0.3, filtered=True),
            question("3", [*range(20, 25), *range(90, 95)], 0.49, answerable=False),
        ],
    )

    comparison = compare_runs.compare(EXACT, index)

    assert comparison.recall == {
        "all": round((1 + 1 + 0.5) / 3, 4),
        "answerable": 1.0,
        "unanswerable": 0.5,
        "plain": 0.75,
        "filtered": 1.0,
    }
    assert comparison.differences == [compare_runs.Difference("3", False, False, 0.5, 0.45, 0.49)]


def test_questions_with_an_error_are_left_out():
    index = run(
        "broken",
        [
            question("1", [], None, error="OperationalError: lost connection"),
            question("2", list(range(10, 20)), 0.3, filtered=True),
            question("3", list(range(20, 30)), 0.45, answerable=False),
        ],
    )

    comparison = compare_runs.compare(EXACT, index)

    assert comparison.recall["answerable"] == 1.0
    assert comparison.differences == []


def test_runs_on_other_rows_are_refused():
    with pytest.raises(ValueError, match="not the same rows"):
        compare_runs.compare(EXACT, run("other", EXACT["questions"], chunks=6127))


def test_the_report_has_a_row_per_run_and_lists_the_differences():
    index = run(
        "final-2", [question("3", [*range(20, 25), *range(90, 95)], 0.49, answerable=False)]
    )

    text = compare_runs.report(EXACT, [index])

    assert (
        "| final-2 | 2026-12-02 | 0.500 | – | 0.500 | 0.500 | – | 0.950 | 0.733 | 7.58 | 0.49 |"
        in text
    )
    assert "## final-2: 1 question with another top 10" in text
    assert "| 3 | no | no | 0.5 | 0.4500 | 0.4900 |" in text

#!/usr/bin/env python3
"""Compare evaluation runs question by question, against a reference run.

The reference is usually a run with ``--exact`` (the full scan). For every other run this
prints its index recall@10 (the share of the reference's top-10 chunks it returned, as in
`ef-sweep`) per group of questions, its Recall@10, MRR and run-to-run latency, and the
questions whose top 10 differ from the reference, with the closest distance in both.

Chunks are compared by id, so the runs must be on the same rows: one load of the database,
or restores of the same snapshot (src/ingestion/snapshot.py). A re-ingest of an article gives
its chunks new ids. The script stops when the runs report different chunk counts, but it
cannot tell a re-ingest that kept the count.

    uv run python scripts/compare_runs.py eval/results/<exact>.json eval/results/<run>.json ...
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.evaluation.metrics import overlap_at_k  # noqa: E402

K = 10
GROUPS = {
    "all": lambda q: True,
    "answerable": lambda q: q["answerable"],
    "unanswerable": lambda q: not q["answerable"],
    "plain": lambda q: not q["filtered"],
    "filtered": lambda q: q["filtered"],
}


@dataclass(slots=True, frozen=True)
class Difference:
    id: str
    answerable: bool
    filtered: bool
    overlap: float
    reference_distance: float | None
    distance: float | None


@dataclass(slots=True, frozen=True)
class Comparison:
    label: str
    recall: dict[str, float | None]
    differences: list[Difference]


def load(path: Path) -> dict:
    run = json.loads(path.read_text(encoding="utf-8"))
    if run.get("kind") != "evaluation" or "questions" not in run:
        raise SystemExit(f"{path} is not an evaluation run")
    run["_file"] = path.name
    return run


def compare(reference: dict, run: dict) -> Comparison:
    ref_chunks = reference["environment"].get("chunks")
    run_chunks = run["environment"].get("chunks")
    if ref_chunks != run_chunks:
        raise ValueError(f"the runs are on {ref_chunks} and {run_chunks} chunks: not the same rows")

    expected = {q["id"]: q for q in reference["questions"] if not q.get("error")}
    pairs = [(expected[q["id"]], q) for q in run["questions"] if q["id"] in expected]
    pairs = [(e, q) for e, q in pairs if not q.get("error") and e["chunk_ids"]]

    recall: dict[str, float | None] = {}
    for group, member in GROUPS.items():
        values = [overlap_at_k(q["chunk_ids"], e["chunk_ids"], K) for e, q in pairs if member(e)]
        recall[group] = round(sum(values) / len(values), 4) if values else None

    differences = [
        Difference(
            id=e["id"],
            answerable=e["answerable"],
            filtered=e["filtered"],
            overlap=overlap_at_k(q["chunk_ids"], e["chunk_ids"], K),
            reference_distance=e["top_distance"],
            distance=q["top_distance"],
        )
        for e, q in pairs
        if set(q["chunk_ids"][:K]) != set(e["chunk_ids"][:K])
    ]
    return Comparison(run.get("label") or "run", recall, differences)


def _number(value: float | None, digits: int = 3) -> str:
    return "–" if value is None else f"{value:.{digits}f}"


def report(reference: dict, runs: list[dict]) -> str:
    comparisons = [compare(reference, run) for run in runs]
    lines = [
        f"# Runs compared with {reference.get('label')}",
        "",
        f"Index recall@{K}: the share of the top-{K} chunks of `{reference.get('label')}` "
        "that a run returned, averaged over the questions. Written by scripts/compare_runs.py.",
        "",
    ]
    if "_file" in reference:
        files = ", ".join(f"`{run.get('_file')}`" for run in runs)
        lines += [f"Reference: `{reference['_file']}`. Runs: {files}.", ""]
    lines += [
        "| run | created | "
        + " | ".join(f"index recall {g}" for g in GROUPS)
        + " | Recall@10 | MRR | mean ms | run-to-run std ms |",
        "|---|---|" + "---|" * (len(GROUPS) + 4),
    ]
    for run, comparison in zip(runs, comparisons, strict=True):
        retrieval = run["metrics"]["retrieval"]["all"]
        latency = run["metrics"]["latency"]
        lines.append(
            f"| {comparison.label} | {run.get('created_at', '')[:10]} | "
            + " | ".join(_number(comparison.recall[g]) for g in GROUPS)
            + f" | {_number(retrieval.get('recall@10'))} | {_number(retrieval.get('mrr'))}"
            f" | {_number(latency['all']['mean_ms'], 2)}"
            f" | {_number(latency['run_to_run']['std_ms'], 2)} |"
        )
    for comparison in comparisons:
        count = len(comparison.differences)
        lines += [
            "",
            f"## {comparison.label}: {count} question{'' if count == 1 else 's'} "
            f"with another top {K}",
        ]
        if not comparison.differences:
            continue
        lines += [
            "",
            "| question | answerable | filtered | overlap | closest distance, reference | this run |",
            "|---|---|---|---|---|---|",
        ]
        for d in comparison.differences:
            lines.append(
                f"| {d.id} | {'yes' if d.answerable else 'no'} | {'yes' if d.filtered else 'no'}"
                f" | {d.overlap:.1f} | {_number(d.reference_distance, 4)}"
                f" | {_number(d.distance, 4)} |"
            )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("reference", type=Path, help="the run to compare with, usually --exact")
    parser.add_argument("runs", type=Path, nargs="+")
    parser.add_argument("--out", type=Path, help="also write the report to this file")
    args = parser.parse_args()

    try:
        text = report(load(args.reference), [load(path) for path in args.runs])
    except ValueError as exc:
        sys.exit(str(exc))
    sys.stdout.write(text)
    if args.out:
        args.out.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()

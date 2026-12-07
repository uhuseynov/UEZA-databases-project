"""Compare chunk configurations and embedding models on the ground-truth questions.

Each variant gets its own database in the compose MariaDB, so ``ueza_db`` is not touched.
The corpus is ingested from data/articles.csv with the application's own pipeline and the
questions are run with exact search, so the index cannot change the result. The baseline is
ingested the same way, so every variant sees the same articles. The article cache is shared:
only the first ingest downloads from Wikipedia.

    docker compose up -d --wait db
    uv run python experiments/choices/run.py
"""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "eval" / "results"

# label: (chunk config, embedding model, dimension)
VARIANTS = {
    "a-base": ("A", "BAAI/bge-base-en-v1.5", 768),
    "b-base": ("B", "BAAI/bge-base-en-v1.5", 768),
    "c-base": ("C", "BAAI/bge-base-en-v1.5", 768),
    "a-small": ("A", "BAAI/bge-small-en-v1.5", 384),
}


def root_sql(sql: str, database: str = "") -> None:
    """SQL as root in the db container. The variables are the container's own."""
    command = f'exec mariadb -uroot -p"$MARIADB_ROOT_PASSWORD" {database}'.strip()
    subprocess.run(
        ["docker", "compose", "exec", "-T", "db", "sh", "-c", command],
        input=sql,
        text=True,
        check=True,
        cwd=ROOT,
    )


def create_database(name: str, dimension: int) -> None:
    user = os.environ.get("MARIADB_USER", "ueza")
    root_sql(
        f"DROP DATABASE IF EXISTS {name}; CREATE DATABASE {name}; "
        f"GRANT ALL PRIVILEGES ON {name}.* TO '{user}'@'%';"
    )
    schema = (ROOT / "schema.sql").read_text(encoding="utf-8")
    root_sql(schema.replace("VECTOR(768)", f"VECTOR({dimension})"), name)


def run_variant(label: str, config: str, model: str, dimension: int) -> dict:
    database = "ueza_choice_" + label.replace("-", "_")
    create_database(database, dimension)
    env = os.environ | {
        "MARIADB_DATABASE": database,
        "EMBEDDING_MODEL_NAME": model,
        "EMBEDDING_DIMENSION": str(dimension),
    }
    # The ingest exits non-zero when a page of the list no longer exists on Wikipedia. The
    # report records how many articles were loaded, so a short corpus does not go unnoticed.
    subprocess.run(
        [sys.executable, "-m", "src.ingestion", "ingest", "--config", config],
        env=env,
        cwd=ROOT,
    )
    subprocess.run(
        [sys.executable, "-m", "src.evaluation", "run", "--exact", "--runs", "1"]
        + ["--label", f"choice-{label}"],
        env=env,
        cwd=ROOT,
        check=True,
    )
    report = sorted(RESULTS.glob(f"*_choice-{label}.json"))[-1]
    return json.loads(report.read_text(encoding="utf-8"))


def main() -> None:
    rows = []
    for label, (config, model, dimension) in VARIANTS.items():
        report = run_variant(label, config, model, dimension)
        env = report["environment"]
        scores = report["metrics"]["retrieval"]["all"]
        rows.append(
            f"| {config} | {model.split('/')[-1]} | {env['articles']} | {env['chunks']} "
            f"| {scores['recall@1']:.3f} | {scores['recall@5']:.3f} "
            f"| {scores['recall@10']:.3f} | {scores['mrr']:.3f} |"
        )

    print("| Chunks | Model | Articles | Chunk rows | Recall@1 | Recall@5 | Recall@10 | MRR |")
    print("| --- | --- | --- | --- | --- | --- | --- | --- |")
    print("\n".join(rows))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Do the results hold on a corpus ten times larger? Load it into a second database and measure.

The scaled corpus is experiments/scale/articles_scaled.csv (build_list.py): the 262 articles
plus the pages they link to most. It goes into its own database, ueza_scaled, in the same
MariaDB container, so ueza_db and every result measured on it stay as they are. The same 71
questions are then asked of it.

Steps, each of which can be run on its own and again:

  setup    create ueza_scaled, grant it to the application user, load schema.sql, restore the
           snapshot into it (the 262 articles with the same rows, ids and vectors as ueza_db, so
           the added pages are the only change), and drop the vector index: it is built once
           after the load, as the measured index of ueza_db was
  ingest   python -m src.ingestion ingest --skip-stored on the scaled list: the 262 restored
           articles are skipped, the added pages are fetched and embedded on the CPU (hours; an
           interrupted run continues where it stopped)
  index    add the vector index as schema.sql defines it (M=16, cosine), with the statistics
           refresh, and print the build time and the size of the graph table
  measure  `evaluation run --exact` once (the full scan, the reference for the index), then for
           each cache size (64 MB, as in docker-compose.yml, and 512 MB): restart MariaDB, set
           mhnsw_max_cache_size, then `evaluation run` and `evaluation ef-sweep`
  faiss    `evaluation faiss` on the scaled vectors, with the largest of the --cache sizes

    uv run python experiments/scale/run.py setup
    uv run python experiments/scale/run.py ingest
    uv run python experiments/scale/run.py index measure faiss

--buffer-pool MB starts MariaDB with that innodb_buffer_pool_size for `measure` and `faiss`
(through buffer-pool.yml, which repeats the server settings of docker-compose.yml) and adds
"-pool<MB>mb" to the labels; the last step starts it again as docker-compose.yml defines it:

    uv run python experiments/scale/run.py measure faiss --cache 512 --buffer-pool 1024

The reports go to eval/results: `run` and `ef-sweep` with labels starting with "scale-", `faiss`
under its usual name (its environment block names the scaled database's article count, the
cache and the buffer pool). It needs `docker compose`, the snapshot file, and runs the setup
SQL as root inside the db container, with the container's own passwords.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATABASE = "ueza_scaled"
CSV = "experiments/scale/articles_scaled.csv"
MB = 1024 * 1024
CACHE_SIZES_MB = (64, 512)
OVERRIDE = "experiments/scale/buffer-pool.yml"


def log(message: str) -> None:
    print(f"\n[{time.strftime('%H:%M:%S')}] {message}", flush=True)


def run(command: list[str], *, env: dict | None = None, stdin: str | None = None) -> str:
    completed = subprocess.run(
        command, input=stdin, capture_output=True, text=True, env=env, cwd=ROOT
    )
    if completed.returncode != 0:
        sys.exit(f"{' '.join(command[:5])}... failed:\n{completed.stderr.strip()[-3000:]}")
    return completed.stdout


def root_sql(sql: str, database: str = "") -> str:
    """SQL as root in the db container. The variables are the container's own."""
    command = f'exec mariadb -uroot -p"$MARIADB_ROOT_PASSWORD" -N -B {database}'.strip()
    return run(["docker", "compose", "exec", "-T", "db", "sh", "-c", command], stdin=sql).strip()


def app_env() -> dict:
    """The environment for the application commands: everything as usual, but the scaled
    database. A variable in the environment wins over the same name in .env."""
    return os.environ | {"MARIADB_DATABASE": DATABASE, "PYTHONUNBUFFERED": "1"}


def app(*args: str) -> int:
    """Run an application command against the scaled database, its output on the console."""
    command = [sys.executable, "-m", *args]
    log(" ".join(["MARIADB_DATABASE=" + DATABASE, "python -m", *args]))
    completed = subprocess.run(command, env=app_env(), cwd=ROOT)
    if completed.returncode != 0:
        print(f"(exit status {completed.returncode})")
    return completed.returncode


def restart(buffer_pool_mb: int | None = None) -> None:
    """Restart MariaDB: as docker-compose.yml defines it, or with another buffer pool size."""
    if buffer_pool_mb:
        log(f"Starting MariaDB with innodb_buffer_pool_size = {buffer_pool_mb} MB")
        env = os.environ | {"UEZA_BUFFER_POOL": f"{buffer_pool_mb}M"}
        compose = ["docker", "compose", "-f", "docker-compose.yml", "-f", OVERRIDE]
        run([*compose, "up", "-d", "--wait", "--force-recreate", "db"], env=env)
    else:
        log("Restarting MariaDB")
        run(["docker", "compose", "restart", "db"])
        # Recreates the container if a --buffer-pool run left it with other settings.
        run(["docker", "compose", "up", "-d", "--wait", "db"])
    print(
        root_sql(
            "SELECT @@innodb_buffer_pool_size DIV 1048576, @@mhnsw_max_cache_size DIV 1048576;"
        ),
        "MB buffer pool, MB index cache",
    )


def set_cache(size_mb: int) -> None:
    log(f"SET GLOBAL mhnsw_max_cache_size = {size_mb} MB")
    root_sql(f"SET GLOBAL mhnsw_max_cache_size = {size_mb * MB};")


def setup() -> None:
    log(f"Creating {DATABASE}")
    grant = (
        f"CREATE DATABASE IF NOT EXISTS {DATABASE}; "
        f"GRANT ALL PRIVILEGES ON {DATABASE}.* TO '$MARIADB_USER'@'%';"
    )
    # $MARIADB_USER is expanded by the container's shell, so the grant names the real user.
    run(
        [
            "docker",
            "compose",
            "exec",
            "-T",
            "db",
            "sh",
            "-c",
            f'exec mariadb -uroot -p"$MARIADB_ROOT_PASSWORD" -e "{grant}"',
        ]
    )
    tables = root_sql("SHOW TABLES;", DATABASE).split()
    if "article_chunks" not in tables:
        log("Loading schema.sql")
        root_sql((ROOT / "schema.sql").read_text(encoding="utf-8"), DATABASE)
    # Only into an empty database: a restore replaces every row, the ingest's included.
    if int(root_sql("SELECT COUNT(*) FROM articles;", DATABASE)) == 0:
        log("Restoring the 262 articles from the snapshot")
        if app("src.ingestion", "restore", "--yes") != 0:
            sys.exit(
                "The restore failed. It reads snapshot/ueza-snapshot.jsonl.gz "
                "(python -m src.ingestion export writes it from ueza_db)."
            )
    create = root_sql("SHOW CREATE TABLE article_chunks;", DATABASE)
    if "VECTOR KEY" in create:
        log("Dropping the vector index for the ingest (index adds it back)")
        root_sql("ALTER TABLE article_chunks DROP INDEX embedding;", DATABASE)
    print(root_sql("SELECT COUNT(*) FROM articles;", DATABASE), "articles stored so far")


def index() -> None:
    app("src.ingestion", "reindex")
    stats = root_sql(
        "SELECT table_name, n_rows, clustered_index_size * @@innodb_page_size / 1048576 "
        "FROM mysql.innodb_table_stats "
        f"WHERE database_name = '{DATABASE}' AND table_name LIKE 'article_chunks%';"
    )
    print("table, InnoDB n_rows estimate, size in MB:\n" + stats)


def measure(cache_sizes: list[int], runs: int, buffer_pool_mb: int | None) -> None:
    suffix = f"-pool{buffer_pool_mb}mb" if buffer_pool_mb else ""
    restart(buffer_pool_mb)
    app("src.evaluation", "run", "--exact", "--runs", str(runs), "--label", f"scale-exact{suffix}")
    for size in cache_sizes:
        restart(buffer_pool_mb)
        set_cache(size)
        label = f"scale-{size}mb{suffix}"
        app("src.evaluation", "run", "--runs", str(runs), "--label", label)
        app(
            "src.evaluation",
            "ef-sweep",
            "--ef",
            "20",
            "40",
            "80",
            "160",
            "--runs",
            str(runs),
            "--label",
            f"{label}-ef-sweep",
        )
    restart()
    log("Done measuring; MariaDB runs as docker-compose.yml defines it again")


def faiss(cache_sizes: list[int], buffer_pool_mb: int | None) -> None:
    restart(buffer_pool_mb)
    set_cache(max(cache_sizes))
    app("src.evaluation", "faiss")
    restart()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "steps", nargs="+", choices=["setup", "ingest", "index", "measure", "faiss"]
    )
    parser.add_argument("--cache", type=int, nargs="+", default=list(CACHE_SIZES_MB))
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--buffer-pool", type=int, default=None, metavar="MB")
    args = parser.parse_args()

    for step in args.steps:
        if step == "setup":
            setup()
        elif step == "ingest":
            if not (ROOT / CSV).exists():
                sys.exit(f"{CSV} is missing: run experiments/scale/build_list.py first")
            app("src.ingestion", "ingest", "--csv", CSV, "--skip-stored")
        elif step == "index":
            index()
        elif step == "measure":
            measure(args.cache, args.runs, args.buffer_pool)
        elif step == "faiss":
            faiss(args.cache, args.buffer_pool)


if __name__ == "__main__":
    main()

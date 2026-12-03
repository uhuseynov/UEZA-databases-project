"""Command-line interface for Wikipedia ingestion."""

import argparse
import asyncio
import logging
from pathlib import Path

from src.config import settings
from src.containers import Container
from src.ingestion import snapshot
from src.ingestion.consistency import check_database
from src.ingestion.pipeline import IngestionPipeline
from src.ingestion.sync import DEFAULT_REBUILD_SHARE, sync_articles, write_sync_report

logger = logging.getLogger(__name__)

# The vector index as schema.sql defines it.
SCHEMA_M = 16
SCHEMA_DISTANCE = "cosine"


async def run(args: argparse.Namespace) -> None:
    container = Container()

    database = container.database()
    await database.connect()

    try:
        if args.action == "reindex":
            repository = container.article_repository()
            try:
                seconds = await repository.rebuild_vector_index(args.m)
                done = "rebuilt"
            except ValueError as exc:
                if "no vector index" not in str(exc):
                    raise
                # A table loaded without the index (experiments/scale): add it as schema.sql
                # defines it, M=16 and cosine, unless --m says otherwise.
                seconds = await repository.add_vector_index(
                    m=args.m or SCHEMA_M, distance=SCHEMA_DISTANCE
                )
                done = "added"
            _, m, distance = await repository.vector_index()
            print(f"\nVector index {done} in {seconds:.1f} s (M={m}, DISTANCE={distance}).")
            return

        if args.action == "export":
            repository = container.article_repository()
            header = await snapshot.export_snapshot(
                database,
                repository,
                args.out,
                model=settings.embedding_model_name,
                dimension=settings.embedding_dimension,
            )
            print(
                f"\nWrote {args.out} ({args.out.stat().st_size / 1e6:.1f} MB): {header['counts']}"
            )
            print(f"Checksum in {args.out.name}.sha256")
            return

        if args.action == "restore":
            repository = container.article_repository()
            path = args.file
            if not path.exists():
                print(f"{path} not found: downloading {args.url}")
                digest = snapshot.download(args.url, path)
                print(f"Downloaded {path} ({path.stat().st_size / 1e6:.1f} MB), sha256 {digest}")
            counts = await snapshot.database_counts(database)
            if any(counts.values()) and not args.yes:
                print(
                    f"\nThe database is not empty: {counts}.\nrestore deletes every article, "
                    "category, link and chunk and loads the snapshot instead. Run it again "
                    "with --yes to do that."
                )
                raise SystemExit(2)
            result = await snapshot.restore_snapshot(
                database, repository, path, dimension=settings.embedding_dimension
            )
            print(
                f"\nRestored {result.counts} in {result.seconds:.1f} s "
                f"(vector index built in {result.index_seconds:.1f} s)."
            )
            return

        if args.action == "check":
            result = await check_database(
                database=database,
                csv_path=args.csv,
            )

            print("\nConsistency report:")

            for key, value in result.items():
                print(f"  {key}: {value}")

            if not result["ok"]:
                raise SystemExit(1)

            print("\nAll consistency checks passed.")
            return

        if args.action == "sync":
            repository = container.article_repository()
            await repository.check_dimension()
            client = container.mediawiki_client()

            def pipeline_factory() -> IngestionPipeline:
                return IngestionPipeline(
                    client=client, embedder=container.embedder(), repository=repository
                )

            try:
                result = await sync_articles(
                    client=client,
                    repository=repository,
                    pipeline_factory=pipeline_factory,
                    csv_path=args.csv,
                    config=args.config,
                    dry_run=args.dry_run,
                    limit=args.limit,
                    rebuild_share=args.rebuild_share,
                )
            finally:
                client.close()

            json_path, md_path = write_sync_report(result, settings.eval_results_dir)
            print("\n" + md_path.read_text(encoding="utf-8"))
            print(f"Saved {json_path} and {md_path}")
            if result.failures:
                raise SystemExit(1)
            return

        repository = container.article_repository()
        await repository.check_dimension()
        client = container.mediawiki_client()
        embedder = container.embedder()

        pipeline = IngestionPipeline(
            client=client,
            embedder=embedder,
            repository=repository,
        )

        try:
            articles, chunks = await pipeline.ingest_all(
                csv_path=args.csv,
                config=args.config,
                snapshot=not args.latest,
                limit=args.limit,
                skip_stored=args.skip_stored,
            )

            print(f"\nIngestion completed successfully.\nArticles: {articles}\nChunks: {chunks}")

        finally:
            client.close()

    finally:
        await database.disconnect()


def _index_m(value: str) -> int:
    m = int(value)
    if not 3 <= m <= 200:
        raise argparse.ArgumentTypeError(f"M must be from 3 to 200, got {m}")
    return m


def main() -> None:
    parser = argparse.ArgumentParser(description="Wikipedia article ingestion")

    parser.add_argument(
        "action",
        choices=["ingest", "check", "reindex", "sync", "export", "restore"],
        help="Operation to perform",
    )

    parser.add_argument(
        "--csv",
        default=settings.articles_csv_path,
        help="Article CSV path",
    )

    parser.add_argument(
        "--config",
        choices=["A", "B", "C"],
        default=settings.chunk_config,
        help="Chunking configuration",
    )

    parser.add_argument(
        "--latest",
        action="store_true",
        default=not settings.ingestion_snapshot,
        help="Fetch latest revisions instead of CSV snapshots",
    )

    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Limit number of articles for testing",
    )

    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="sync only: report the changed articles without replacing them",
    )

    parser.add_argument(
        "--rebuild-share",
        type=float,
        default=DEFAULT_REBUILD_SHARE,
        help="sync only: rebuild the vector index when at least this share of the chunks "
        f"was replaced (default {DEFAULT_REBUILD_SHARE})",
    )

    parser.add_argument(
        "--m",
        type=_index_m,
        default=None,
        help="reindex only: build the vector index with this M (3 to 200) instead of the current one",
    )

    parser.add_argument(
        "--skip-stored",
        action="store_true",
        help="ingest only: skip articles whose page id is already stored (resume a long run)",
    )

    parser.add_argument(
        "--out",
        type=Path,
        default=snapshot.DEFAULT_PATH,
        help=f"export only: the snapshot file to write (default {snapshot.DEFAULT_PATH})",
    )

    parser.add_argument(
        "--file",
        type=Path,
        default=snapshot.DEFAULT_PATH,
        help=f"restore only: the snapshot to load; downloaded first if missing "
        f"(default {snapshot.DEFAULT_PATH})",
    )

    parser.add_argument(
        "--url",
        default=snapshot.DEFAULT_URL,
        help="restore only: where to download the snapshot from (default: the latest release)",
    )

    parser.add_argument(
        "--yes",
        action="store_true",
        help="restore only: replace the data already in the database",
    )

    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format=("%(asctime)s %(levelname)s %(name)s: %(message)s"),
    )

    asyncio.run(run(args))


if __name__ == "__main__":
    main()

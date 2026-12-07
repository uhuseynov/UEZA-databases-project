"""A snapshot of the loaded database: export it once, restore it anywhere in about a minute.

Ingesting the 262 articles takes about an hour on a laptop CPU (fetching, cleaning,
chunking and embedding), and one article of the snapshot has since been deleted from
Wikipedia, so a fresh ingest loads 261. A snapshot holds the four tables exactly as they
were measured: the same ids, the same text and the same vectors, byte for byte.

Format: gzip-compressed JSON lines. The first line is a header (format, version, row counts,
embedding model and dimension, vector index, licence); every other line is one row,
``{"table": ..., "row": {...}}``, with the vector as the hex string of its binary value.

``restore`` replaces everything in the four tables:

1. drop the vector index, so the rows go in without building the graph row by row;
2. in one transaction, delete every row and insert the snapshot's rows with their ids;
3. refresh the statistics and add the vector index with the snapshot's M and distance,
   then refresh the graph table's statistics (docs/database/Index-State.md);
4. check the row counts against the header.

If step 2 or 4 fails, the index that step 1 dropped is added again before the error is raised.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text

FORMAT = "ueza-snapshot"
VERSION = 1
# Parents first: that is the insert order; deletes go the other way.
TABLES = ("articles", "article_categories", "article_links", "article_chunks")
DEFAULT_PATH = Path("snapshot/ueza-snapshot.jsonl.gz")
DEFAULT_URL = (
    "https://github.com/uhuseynov/UEZA-databases-project/releases/latest/download/"
    "ueza-snapshot.jsonl.gz"
)
LICENCE = (
    "The article text is from English Wikipedia (https://en.wikipedia.org) and is available "
    "under the Creative Commons Attribution-ShareAlike 4.0 License "
    "(https://creativecommons.org/licenses/by-sa/4.0/). The authors are listed in each "
    "article's page history; articles.url and articles.revision_id identify the page and the "
    "revision. Changes: the wikitext was cleaned and split into chunks, and each chunk was "
    "embedded with BAAI/bge-base-en-v1.5."
)
BATCH = 500

_SELECTS = {
    "articles": (
        "SELECT id, page_id, title, url, root_category, article_length, revision_id, "
        "last_edit_date FROM articles ORDER BY id"
    ),
    "article_categories": (
        "SELECT article_id, category FROM article_categories ORDER BY article_id, category"
    ),
    "article_links": (
        "SELECT article_id, linked_title FROM article_links ORDER BY article_id, linked_title"
    ),
    "article_chunks": (
        "SELECT id, article_id, chunk_index, chunk_text, HEX(embedding) AS embedding "
        "FROM article_chunks ORDER BY id"
    ),
}

_INSERTS = {
    "articles": (
        "INSERT INTO articles (id, page_id, title, url, root_category, article_length, "
        "revision_id, last_edit_date) VALUES (:id, :page_id, :title, :url, :root_category, "
        ":article_length, :revision_id, :last_edit_date)"
    ),
    "article_categories": (
        "INSERT INTO article_categories (article_id, category) VALUES (:article_id, :category)"
    ),
    "article_links": (
        "INSERT INTO article_links (article_id, linked_title) VALUES (:article_id, :linked_title)"
    ),
    # UNHEX gives the exact binary value of the vector: no rounding through text.
    "article_chunks": (
        "INSERT INTO article_chunks (id, article_id, chunk_index, chunk_text, embedding) "
        "VALUES (:id, :article_id, :chunk_index, :chunk_text, UNHEX(:embedding))"
    ),
}


class SnapshotError(ValueError):
    """The file is not a snapshot this version can restore, or it does not match the database."""


@dataclass(slots=True, frozen=True)
class RestoreResult:
    counts: dict[str, int]
    index_seconds: float
    seconds: float


# ------------------------------------------------------------------ the file


def encode_row(table: str, row: dict[str, Any]) -> str:
    if table not in TABLES:
        raise SnapshotError(f"unknown table {table!r}")
    values = {k: v.isoformat() if isinstance(v, datetime) else v for k, v in row.items()}
    return json.dumps({"table": table, "row": values}, ensure_ascii=False)


def decode_row(line: str) -> tuple[str, dict[str, Any]]:
    item = json.loads(line)
    table, row = item.get("table"), item.get("row")
    if table not in TABLES or not isinstance(row, dict):
        raise SnapshotError(f"not a snapshot row: {line[:80]}")
    if table == "articles":
        row["last_edit_date"] = datetime.fromisoformat(row["last_edit_date"])
    return table, row


def make_header(
    counts: dict[str, int], *, model: str, dimension: int, m: int | None, distance: str | None
) -> dict[str, Any]:
    return {
        "format": FORMAT,
        "version": VERSION,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "counts": {table: counts[table] for table in TABLES},
        "embedding_model": model,
        "embedding_dimension": dimension,
        "vector_index": {"m": m, "distance": distance},
        "licence": LICENCE,
    }


def check_header(header: dict[str, Any], *, dimension: int) -> None:
    if header.get("format") != FORMAT:
        raise SnapshotError("not a UEZA snapshot (wrong format field)")
    if header.get("version") != VERSION:
        raise SnapshotError(f"snapshot version {header.get('version')}, this code reads {VERSION}")
    if header.get("embedding_dimension") != dimension:
        raise SnapshotError(
            f"the snapshot has {header.get('embedding_dimension')}-dimensional vectors, "
            f"EMBEDDING_DIMENSION is {dimension}"
        )
    counts = header.get("counts")
    if not isinstance(counts, dict) or set(counts) != set(TABLES):
        raise SnapshotError("the header has no row count for every table")


def write_snapshot(path: Path, header: dict[str, Any], rows: Iterable[tuple[str, dict]]) -> str:
    """Write the file and its ``.sha256`` next to it; returns the hex digest."""

    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    written = dict.fromkeys(TABLES, 0)
    with gzip.open(partial, "wt", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(header, ensure_ascii=False) + "\n")
        for table, row in rows:
            handle.write(encode_row(table, row) + "\n")
            written[table] += 1
    if written != header["counts"]:
        partial.unlink()
        raise SnapshotError(f"wrote {written}, the header says {header['counts']}")
    partial.replace(path)
    digest = sha256_of(path)
    path.with_name(path.name + ".sha256").write_text(f"{digest}  {path.name}\n", encoding="utf-8")
    return digest


def read_snapshot(path: Path) -> tuple[dict[str, Any], Iterator[tuple[str, dict[str, Any]]]]:
    """The header, and an iterator over the rows (the file stays open until it is consumed)."""

    handle = gzip.open(path, "rt", encoding="utf-8")
    try:
        header = json.loads(handle.readline())
    except (OSError, json.JSONDecodeError) as exc:
        handle.close()
        raise SnapshotError(f"{path} is not a readable snapshot: {exc}") from exc
    if not isinstance(header, dict):
        handle.close()
        raise SnapshotError(f"{path} has no header line")

    def rows() -> Iterator[tuple[str, dict[str, Any]]]:
        with handle:
            for line in handle:
                if line.strip():
                    yield decode_row(line)

    return header, rows()


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def download(url: str, path: Path, *, client: httpx.Client | None = None) -> str:
    """Download the snapshot and its ``.sha256`` and check one against the other."""

    own = client is None
    client = client or httpx.Client(follow_redirects=True, timeout=120)
    try:
        expected = client.get(url + ".sha256").raise_for_status().text.split()[0].lower()
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(path.name + ".partial")
        with client.stream("GET", url) as response, partial.open("wb") as handle:
            response.raise_for_status()
            for block in response.iter_bytes():
                handle.write(block)
    finally:
        if own:
            client.close()

    actual = sha256_of(partial)
    if actual != expected:
        partial.unlink()
        raise SnapshotError(f"checksum mismatch for {url}: expected {expected}, got {actual}")
    partial.replace(path)
    return actual


# ------------------------------------------------------------------ the database


async def export_snapshot(database, repository, path: Path, *, model: str, dimension: int) -> dict:
    """Write the four tables to ``path``. Returns the header."""

    async with database.get_session() as session:
        counts = {}
        for table in TABLES:
            result = await session.execute(text(f"SELECT COUNT(*) FROM {table}"))
            counts[table] = int(result.scalar_one())
        _, m, distance = await repository.vector_index()
        header = make_header(counts, model=model, dimension=dimension, m=m, distance=distance)

        rows: list[tuple[str, dict]] = []
        for table in TABLES:
            result = await session.execute(text(_SELECTS[table]))
            rows.extend((table, dict(row)) for row in result.mappings())

    write_snapshot(path, header, rows)
    return header


async def database_counts(database) -> dict[str, int]:
    async with database.get_session() as session:
        counts = {}
        for table in TABLES:
            result = await session.execute(text(f"SELECT COUNT(*) FROM {table}"))
            counts[table] = int(result.scalar_one())
        return counts


async def restore_snapshot(database, repository, path: Path, *, dimension: int) -> RestoreResult:
    """Replace the four tables with the snapshot at ``path`` (see the module docstring)."""

    start = time.perf_counter()
    header, rows = read_snapshot(path)
    check_header(header, dimension=dimension)
    await repository.check_dimension()

    index = header["vector_index"]
    previous = await repository.drop_vector_index()

    try:
        async with database.get_session() as session:
            for table in reversed(TABLES):
                await session.execute(text(f"DELETE FROM {table}"))
            batch: list[dict[str, Any]] = []
            current: str | None = None
            for table, row in rows:
                if table != current or len(batch) >= BATCH:
                    if batch:
                        await session.execute(text(_INSERTS[current]), batch)
                    batch, current = [], table
                batch.append(row)
            if batch:
                await session.execute(text(_INSERTS[current]), batch)

        counts = await database_counts(database)
        if counts != header["counts"]:
            raise SnapshotError(f"restored {counts}, the snapshot holds {header['counts']}")
    except Exception:
        # DDL commits at once, so the rollback of the rows does not bring the index back.
        if previous is not None:
            name, m, distance = previous
            await repository.add_vector_index(m=m, distance=distance, name=name)
        raise

    await repository.analyze()
    index_seconds = await repository.add_vector_index(
        m=index.get("m"), distance=index.get("distance")
    )
    return RestoreResult(
        counts=counts, index_seconds=index_seconds, seconds=time.perf_counter() - start
    )

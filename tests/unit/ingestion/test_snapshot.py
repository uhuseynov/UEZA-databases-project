"""The database snapshot: file format, download check, and the order of a restore."""

import contextlib
import gzip
import hashlib
import json
from datetime import datetime

import httpx
import pytest

from src.ingestion import snapshot

pytestmark = pytest.mark.anyio

ARTICLE = {
    "id": 7,
    "page_id": 41755648,
    "title": "Google DeepMind",
    "url": "https://en.wikipedia.org/?curid=41755648",
    "root_category": "Machine learning",
    "article_length": 146972,
    "revision_id": 1377305392,
    "last_edit_date": datetime(2026, 9, 28, 20, 27, 12),
}
CHUNK = {
    "id": 3,
    "article_id": 7,
    "chunk_index": 0,
    # quotes, a backslash, a newline and non-ASCII text must survive unchanged
    "chunk_text": 'Title: Google DeepMind\n\n"AlphaGo" \\ Lee Sedol 이세돌',
    "embedding": "CDCC4C3E000000000000803F00000000",
}
ROWS = [
    ("articles", ARTICLE),
    ("article_categories", {"article_id": 7, "category": "Alphabet Inc."}),
    ("article_links", {"article_id": 7, "linked_title": "AlphaGo"}),
    ("article_chunks", CHUNK),
]
COUNTS = {"articles": 1, "article_categories": 1, "article_links": 1, "article_chunks": 1}


def header(**changes):
    value = snapshot.make_header(
        COUNTS, model="BAAI/bge-base-en-v1.5", dimension=4, m=16, distance="cosine"
    )
    return value | changes


def test_rows_survive_encoding():
    for table, row in ROWS:
        assert snapshot.decode_row(snapshot.encode_row(table, row)) == (table, row)


def test_a_row_of_an_unknown_table_is_refused():
    with pytest.raises(snapshot.SnapshotError):
        snapshot.encode_row("users", {"id": 1})
    with pytest.raises(snapshot.SnapshotError):
        snapshot.decode_row(json.dumps({"table": "users", "row": {}}))


def test_write_and_read_back(tmp_path):
    path = tmp_path / "s.jsonl.gz"

    digest = snapshot.write_snapshot(path, header(), ROWS)

    read_header, rows = snapshot.read_snapshot(path)
    assert read_header["counts"] == COUNTS
    assert read_header["licence"].startswith("The article text is from English Wikipedia")
    assert list(rows) == ROWS
    assert digest == hashlib.sha256(path.read_bytes()).hexdigest()
    assert (tmp_path / "s.jsonl.gz.sha256").read_text() == f"{digest}  s.jsonl.gz\n"
    assert not (tmp_path / "s.jsonl.gz.partial").exists()


def test_a_count_that_does_not_match_leaves_no_file(tmp_path):
    path = tmp_path / "s.jsonl.gz"

    with pytest.raises(snapshot.SnapshotError, match="the header says"):
        snapshot.write_snapshot(path, header(), ROWS[:2])

    assert list(tmp_path.iterdir()) == []


def test_a_file_that_is_not_a_snapshot_is_refused(tmp_path):
    path = tmp_path / "s.jsonl.gz"
    path.write_bytes(b"not gzip")

    with pytest.raises(snapshot.SnapshotError, match="not a readable snapshot"):
        snapshot.read_snapshot(path)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"format": "other"}, "wrong format"),
        ({"version": 99}, "snapshot version 99"),
        ({"embedding_dimension": 384}, "384-dimensional"),
        ({"counts": {"articles": 1}}, "row count for every table"),
    ],
)
def test_check_header(changes, message):
    with pytest.raises(snapshot.SnapshotError, match=message):
        snapshot.check_header(header(**changes), dimension=4)


def test_check_header_accepts_a_good_one():
    snapshot.check_header(header(), dimension=4)


# ------------------------------------------------------------------ download


def serve(content: bytes, published: str):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".sha256"):
            return httpx.Response(200, text=f"{published}  ueza-snapshot.jsonl.gz\n")
        return httpx.Response(200, content=content)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_download_checks_the_published_checksum(tmp_path):
    content = gzip.compress(b"{}\n")
    path = tmp_path / "s.jsonl.gz"

    digest = snapshot.download(
        "https://example.org/s.jsonl.gz",
        path,
        client=serve(content, hashlib.sha256(content).hexdigest()),
    )

    assert path.read_bytes() == content
    assert digest == hashlib.sha256(content).hexdigest()


def test_a_download_with_the_wrong_checksum_is_removed(tmp_path):
    path = tmp_path / "s.jsonl.gz"

    with pytest.raises(snapshot.SnapshotError, match="checksum mismatch"):
        snapshot.download("https://example.org/s.jsonl.gz", path, client=serve(b"x", "0" * 64))

    assert list(tmp_path.iterdir()) == []


# ------------------------------------------------------------------ restore and export


class FakeResult:
    def __init__(self, value=None, rows=()):
        self.value, self.rows = value, rows

    def scalar_one(self):
        return self.value

    def mappings(self):
        return iter(self.rows)


class FakeDatabase:
    """Records every statement; keeps a row count per table, as MariaDB would."""

    def __init__(self, counts=None, rows=None):
        self.counts = dict(counts or dict.fromkeys(snapshot.TABLES, 0))
        self.rows = rows or {}
        self.log: list[str] = []

    @contextlib.asynccontextmanager
    async def get_session(self):
        yield self

    async def execute(self, statement, params=None):
        sql = str(statement)
        table = next((t for t in snapshot.TABLES if f" {t} " in f" {sql} "), None)
        if sql.startswith("DELETE FROM"):
            self.counts[table] = 0
            self.log.append(f"delete {table}")
        elif sql.startswith("INSERT INTO"):
            added = len(params) if isinstance(params, list) else 1
            self.counts[table] += added
            self.log.append(f"insert {table} {added}")
        elif sql.startswith("SELECT COUNT(*)"):
            return FakeResult(self.counts[table])
        elif sql.startswith("SELECT"):
            return FakeResult(rows=self.rows.get(table, []))
        return FakeResult()


class FakeRepository:
    def __init__(self, log):
        self.log = log

    async def check_dimension(self):
        self.log.append("check dimension")

    async def drop_vector_index(self):
        self.log.append("drop index")
        return ("embedding", 16, "cosine")

    async def analyze(self):
        self.log.append("analyze")

    async def add_vector_index(self, m=None, distance=None, name="embedding"):
        self.log.append(f"add index M={m} {distance}")
        return 0.5

    async def vector_index(self):
        return ("embedding", 16, "cosine")


async def test_restore_replaces_everything_in_order(tmp_path, monkeypatch):
    path = tmp_path / "s.jsonl.gz"
    rows = ROWS + [("article_chunks", CHUNK | {"id": i}) for i in range(4, 9)]
    counts = COUNTS | {"article_chunks": 6}
    snapshot.write_snapshot(path, header(counts=counts), rows)
    monkeypatch.setattr(snapshot, "BATCH", 4)
    database = FakeDatabase(counts={t: 100 for t in snapshot.TABLES})
    repository = FakeRepository(database.log)

    result = await snapshot.restore_snapshot(database, repository, path, dimension=4)

    assert database.log == [
        "check dimension",
        "drop index",
        "delete article_chunks",
        "delete article_links",
        "delete article_categories",
        "delete articles",
        "insert articles 1",
        "insert article_categories 1",
        "insert article_links 1",
        "insert article_chunks 4",
        "insert article_chunks 2",
        "analyze",
        "add index M=16 cosine",
    ]
    assert result.counts == counts
    assert result.index_seconds == 0.5


async def test_restore_stops_when_the_counts_do_not_match(tmp_path):
    path = tmp_path / "s.jsonl.gz"
    snapshot.write_snapshot(path, header(), ROWS)
    database = FakeDatabase()

    async def lose_a_chunk(statement, params=None, _execute=database.execute):
        result = await _execute(statement, params)
        if str(statement).startswith("INSERT INTO article_chunks"):
            database.counts["article_chunks"] -= 1
        return result

    database.execute = lose_a_chunk

    with pytest.raises(snapshot.SnapshotError, match="restored"):
        await snapshot.restore_snapshot(database, FakeRepository(database.log), path, dimension=4)

    assert "analyze" not in database.log
    assert database.log[-1] == "add index M=16 cosine"


async def test_restore_puts_the_index_back_when_an_insert_fails(tmp_path):
    path = tmp_path / "s.jsonl.gz"
    snapshot.write_snapshot(path, header(), ROWS)
    database = FakeDatabase()

    async def fail_on_chunks(statement, params=None, _execute=database.execute):
        if str(statement).startswith("INSERT INTO article_chunks"):
            raise RuntimeError("duplicate entry")
        return await _execute(statement, params)

    database.execute = fail_on_chunks

    with pytest.raises(RuntimeError, match="duplicate entry"):
        await snapshot.restore_snapshot(database, FakeRepository(database.log), path, dimension=4)

    assert database.log.count("drop index") == 1
    assert database.log[-1] == "add index M=16 cosine"


async def test_export_writes_every_table(tmp_path):
    path = tmp_path / "s.jsonl.gz"
    database = FakeDatabase(
        counts=COUNTS,
        rows={table: [row] for table, row in ROWS},
    )

    exported = await snapshot.export_snapshot(
        database, FakeRepository(database.log), path, model="m", dimension=4
    )

    read_header, rows = snapshot.read_snapshot(path)
    assert exported["counts"] == read_header["counts"] == COUNTS
    assert read_header["vector_index"] == {"m": 16, "distance": "cosine"}
    assert list(rows) == ROWS

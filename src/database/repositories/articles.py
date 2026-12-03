"""Transactional persistence for Wikipedia articles."""

import re
import time
from collections.abc import Mapping, Sequence
from datetime import UTC
from typing import Any

from sqlalchemy import text

from src.database import Database
from src.database.vectors import vector_to_text
from src.ingestion.mediawiki import WikiArticle

_VECTOR_KEY = re.compile(r"VECTOR KEY `(?P<name>\w+)` \(`embedding`\)(?P<options>[^\n]*)")
_INDEX_M = re.compile(r"`?M`?\s*=\s*'?(?P<m>\d+)'?")
_INDEX_DISTANCE = re.compile(r"`?DISTANCE`?\s*=\s*'?(?P<distance>[a-z]+)'?")
_EMBEDDING_COLUMN = re.compile(r"`embedding` vector\((?P<dimension>\d+)\)", re.IGNORECASE)


def vector_index_definition(create_table: str) -> tuple[str, int | None, str | None]:
    """Name, M and distance of the vector index in a SHOW CREATE TABLE statement."""

    match = _VECTOR_KEY.search(create_table)
    if match is None:
        raise ValueError("article_chunks has no vector index on embedding")

    options = match["options"]
    m = _INDEX_M.search(options)
    distance = _INDEX_DISTANCE.search(options)

    m_value = int(m["m"]) if m else None
    if m_value is not None and not 3 <= m_value <= 200:
        raise ValueError(f"unexpected M for the vector index: {m_value}")

    distance_value = distance["distance"] if distance else None
    if distance_value not in (None, "cosine", "euclidean"):
        raise ValueError(f"unexpected distance for the vector index: {distance_value}")

    return match["name"], m_value, distance_value


def _check_m(m: int | None) -> None:
    if m is not None and (isinstance(m, bool) or not isinstance(m, int) or not 3 <= m <= 200):
        raise ValueError(f"M must be an integer from 3 to 200, got {m!r}")


def vector_column_dimension(create_table: str) -> int:
    """Dimension of the ``embedding`` column in a SHOW CREATE TABLE statement."""

    match = _EMBEDDING_COLUMN.search(create_table)
    if match is None:
        raise ValueError("article_chunks has no VECTOR(n) column named embedding")

    return int(match["dimension"])


class ArticleRepository:
    def __init__(self, database: Database, dimension: int) -> None:
        """``dimension`` is the configured EMBEDDING_DIMENSION. The column is declared in
        schema.sql (``VECTOR(768)``) and is never changed by the application."""

        self.database = database
        self.dimension = dimension

    async def replace_article(
        self,
        *,
        wiki: WikiArticle,
        csv_row: Mapping[str, str],
        chunks: Sequence[str],
        vectors: Sequence[Sequence[float]],
    ) -> bool:
        """Atomically replace an article and its related rows.

        Returns True when the article was already stored, so its old chunks were
        deleted and new ones inserted.
        """

        if not chunks:
            raise ValueError("Article must contain chunks")

        if len(chunks) != len(vectors):
            raise ValueError("Chunk and embedding counts do not match")

        if int(csv_row["pageid"]) != wiki.page_id:
            raise ValueError(f"Page ID mismatch for {csv_row['title']}")

        for vector in vectors:
            if len(vector) != self.dimension:
                raise ValueError(
                    f"Embedding has {len(vector)} dimensions, but EMBEDDING_DIMENSION is "
                    f"{self.dimension}"
                )

        # Prepare vector serialization before opening transaction.
        serialized_vectors = [vector_to_text(vector) for vector in vectors]

        async with self.database.get_session() as session:
            existing = await session.execute(
                text("SELECT id FROM articles WHERE page_id = :page_id"),
                {"page_id": wiki.page_id},
            )

            article_id = existing.scalar_one_or_none()
            replaced = article_id is not None

            params = self._article_params(wiki, csv_row)

            if article_id is not None:
                article_id = int(article_id)

                # No ON DELETE CASCADE exists in schema.sql.
                for table in (
                    "article_chunks",
                    "article_categories",
                    "article_links",
                ):
                    await session.execute(
                        text(f"DELETE FROM {table} WHERE article_id = :article_id"),
                        {"article_id": article_id},
                    )

                await session.execute(
                    text("""
                        UPDATE articles
                        SET
                            title = :title,
                            url = :url,
                            root_category = :root_category,
                            article_length = :article_length,
                            revision_id = :revision_id,
                            last_edit_date = :last_edit_date
                        WHERE id = :article_id
                    """),
                    {
                        "article_id": article_id,
                        **params,
                    },
                )

            else:
                result = await session.execute(
                    text("""
                        INSERT INTO articles (
                            page_id,
                            title,
                            url,
                            root_category,
                            article_length,
                            revision_id,
                            last_edit_date
                        )
                        VALUES (
                            :page_id,
                            :title,
                            :url,
                            :root_category,
                            :article_length,
                            :revision_id,
                            :last_edit_date
                        )
                    """),
                    {
                        "page_id": wiki.page_id,
                        **params,
                    },
                )

                article_id = int(result.lastrowid)

            # Store Wikipedia categories.
            for category in dict.fromkeys(wiki.categories):
                await session.execute(
                    text("""
                        INSERT INTO article_categories (
                            article_id,
                            category
                        )
                        VALUES (:article_id, :category)
                    """),
                    {
                        "article_id": article_id,
                        "category": category,
                    },
                )

            # Store outgoing Wikipedia links.
            for link in dict.fromkeys(wiki.links):
                await session.execute(
                    text("""
                        INSERT INTO article_links (
                            article_id,
                            linked_title
                        )
                        VALUES (:article_id, :linked_title)
                    """),
                    {
                        "article_id": article_id,
                        "linked_title": link,
                    },
                )

            # Store chunks and embeddings.
            for index, (chunk, vector) in enumerate(zip(chunks, serialized_vectors, strict=True)):
                await session.execute(
                    text("""
                        INSERT INTO article_chunks (
                            article_id,
                            chunk_index,
                            chunk_text,
                            embedding
                        )
                        VALUES (
                            :article_id,
                            :chunk_index,
                            :chunk_text,
                            VEC_FromText(:embedding)
                        )
                    """),
                    {
                        "article_id": article_id,
                        "chunk_index": index,
                        "chunk_text": chunk,
                        "embedding": vector,
                    },
                )

        return replaced

    @staticmethod
    def _article_params(wiki: WikiArticle, csv_row: Mapping[str, str]) -> dict[str, Any]:
        return {
            "title": csv_row["title"],
            "url": (f"https://en.wikipedia.org/?curid={wiki.page_id}"),
            "root_category": csv_row["root_category"],
            "article_length": wiki.length,
            "revision_id": wiki.revision_id,
            "last_edit_date": (wiki.last_modified.astimezone(UTC).replace(tzinfo=None)),
        }

    async def revision_ids(self) -> dict[int, int]:
        """Return page_id -> revision_id mapping."""

        async with self.database.get_session() as session:
            result = await session.execute(text("SELECT page_id, revision_id FROM articles"))

            return {int(row[0]): int(row[1]) for row in result.all()}

    async def chunk_counts(self) -> dict[int, int]:
        """Return page_id -> number of stored chunks."""

        async with self.database.get_session() as session:
            result = await session.execute(
                text(
                    "SELECT a.page_id, COUNT(c.id) FROM articles a "
                    "LEFT JOIN article_chunks c ON c.article_id = a.id GROUP BY a.page_id"
                )
            )

            return {int(row[0]): int(row[1]) for row in result.all()}

    async def analyze(self) -> None:
        """Refresh database statistics after ingestion."""

        async with self.database.get_session() as session:
            for table in (
                "articles",
                "article_categories",
                "article_links",
                "article_chunks",
            ):
                await session.execute(text(f"ANALYZE TABLE {table}"))

    async def vector_index(self) -> tuple[str, int | None, str | None]:
        """Name, M and distance of the vector index on article_chunks.embedding."""

        async with self.database.get_session() as session:
            row = (await session.execute(text("SHOW CREATE TABLE article_chunks"))).one()
            return vector_index_definition(row[1])

    async def check_dimension(self) -> None:
        """Raise when the ``embedding`` column of the database is not EMBEDDING_DIMENSION wide.

        The column is declared in schema.sql and nothing here alters it: a mismatch means
        another embedding model or dimension was configured than the table was created
        for (see docs/database/Schema.md).
        """

        async with self.database.get_session() as session:
            row = (await session.execute(text("SHOW CREATE TABLE article_chunks"))).one()

        column = vector_column_dimension(row[1])
        if column != self.dimension:
            raise ValueError(
                f"EMBEDDING_DIMENSION is {self.dimension}, but article_chunks.embedding is "
                f"VECTOR({column}). The table is not changed automatically; use a database "
                "created for this dimension (docs/database/Schema.md)."
            )

    async def rebuild_vector_index(self, m: int | None = None) -> float:
        """Drop and re-create the vector index, with its current M and distance.

        ``m`` builds it with another M instead (3 to 200, as MariaDB allows).

        After many chunks were deleted and inserted again (a re-ingest), searches
        were three times as slow until the index was rebuilt: deleted vectors stay in
        the graph, which then no longer fits into MariaDB's index cache (see
        docs/database/Index-State.md). Returns the seconds it took.
        """

        _check_m(m)
        start = time.perf_counter()
        definition = await self.drop_vector_index()
        if definition is None:
            raise ValueError("article_chunks has no vector index on embedding")
        name, current_m, distance = definition
        await self.add_vector_index(
            m=m if m is not None else current_m, distance=distance, name=name
        )
        return time.perf_counter() - start

    async def drop_vector_index(self) -> tuple[str, int | None, str | None] | None:
        """Drop the vector index; returns its name, M and distance, or None if there is none."""

        async with self.database.get_session() as session:
            row = (await session.execute(text("SHOW CREATE TABLE article_chunks"))).one()
            try:
                definition = vector_index_definition(row[1])
            except ValueError:
                return None
            await session.execute(text(f"ALTER TABLE article_chunks DROP INDEX `{definition[0]}`"))
        return definition

    async def add_vector_index(
        self, m: int | None = None, distance: str | None = None, name: str = "embedding"
    ) -> float:
        """Add the vector index, refresh the statistics and those of the graph table.

        ``None`` keeps MariaDB's default for M (``mhnsw_default_m``) or the distance
        (``mhnsw_default_distance``). Returns the seconds it took.
        """

        _check_m(m)
        if distance not in (None, "cosine", "euclidean"):
            raise ValueError(f"distance must be cosine or euclidean, got {distance!r}")
        if not re.fullmatch(r"\w+", name):
            raise ValueError(f"not an index name: {name!r}")

        options = (f" M={m}" if m is not None else "") + (
            f" DISTANCE={distance}" if distance is not None else ""
        )
        start = time.perf_counter()
        async with self.database.get_session() as session:
            await session.execute(
                text(f"ALTER TABLE article_chunks ADD VECTOR INDEX `{name}` (embedding){options}")
            )
            await session.execute(text("ANALYZE TABLE article_chunks"))

        await self.refresh_graph_statistics()
        return time.perf_counter() - start

    async def refresh_graph_statistics(self) -> None:
        """Make InnoDB recalculate the statistics of the table that holds the HNSW graph.

        ALTER TABLE ... ADD VECTOR INDEX fills that hidden table without counting the rows
        as modified, so InnoDB keeps the statistics of the empty table (n_rows = 0), and
        ANALYZE TABLE article_chunks does not reach it. After a restart MariaDB takes the
        size of the graph from these statistics, and searches then skip part of the graph
        (measured in docs/database/Index-State.md).

        One inserted and deleted chunk counts as a modification of the graph table, and
        InnoDB then recalculates its statistics in the background within seconds. The
        deleted node stays in the graph, like every deleted chunk until the next rebuild.
        """

        async with self.database.get_session() as session:
            await session.execute(
                text(
                    "INSERT INTO article_chunks (article_id, chunk_index, chunk_text, embedding) "
                    "SELECT article_id, -1, 'statistics refresh', embedding "
                    "FROM article_chunks ORDER BY id LIMIT 1"
                )
            )
        async with self.database.get_session() as session:
            await session.execute(text("DELETE FROM article_chunks WHERE chunk_index = -1"))

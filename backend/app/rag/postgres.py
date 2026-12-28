"""PostgreSQL/pgvector chunk repository.

The vector dimension is fixed by the migration and must match the configured
embedding model. This adapter is intentionally separate from the in-memory test store.
"""

import json
import logging
import time
from collections.abc import Iterable

from sqlalchemy import Connection, Engine, text

from app.rag.repository import ChunkRepository, lexical_query_tokens
from app.rag.types import DocumentChunk, RetrievalFilter, RetrievedChunk, SourceMetadata

logger = logging.getLogger(__name__)


class PgVectorChunkRepository(ChunkRepository):
    def __init__(self, engine: Engine | Connection) -> None:
        # SQLAlchemy sessions bound to a transactional connection are common in
        # tests and nested request scopes. The repository opens its own short-lived
        # read/write connections, so normalize those bindings to their parent engine.
        self.engine = engine.engine if isinstance(engine, Connection) else engine

    def add_many(self, chunks: Iterable[DocumentChunk]) -> None:
        rows = [
            {
                "chunk_id": str(chunk.chunk_id),
                "document_id": str(chunk.document_id),
                "ordinal": chunk.ordinal,
                "content": chunk.text,
                "metadata": json.dumps(chunk.metadata.__dict__),
                "embedding": "[" + ",".join(str(value) for value in (chunk.embedding or ())) + "]",
            }
            for chunk in chunks
        ]
        if not rows:
            return
        with self.engine.begin() as connection:
            for document_id in {row["document_id"] for row in rows}:
                connection.execute(
                    text(
                        "DELETE FROM agricultural_document_chunks "
                        "WHERE document_id = CAST(:document_id AS uuid)"
                    ),
                    {"document_id": document_id},
                )
            connection.execute(
                text(
                    """
                    INSERT INTO agricultural_document_chunks
                        (chunk_id, document_id, ordinal, content, metadata, embedding)
                    VALUES
                        (:chunk_id, :document_id, :ordinal, :content, CAST(:metadata AS jsonb),
                         CAST(:embedding AS vector))
                    ON CONFLICT (chunk_id) DO NOTHING
                    """
                ),
                rows,
            )

    def has_source_id(self, source_id: str) -> bool:
        with self.engine.connect() as connection:
            return bool(
                connection.execute(
                    text(
                        """
                        SELECT EXISTS (
                            SELECT 1
                            FROM agricultural_document_chunks
                            WHERE metadata ->> 'source_id' = :source_id
                        )
                        """
                    ),
                    {"source_id": source_id},
                ).scalar_one()
            )

    def source_uri_for_id(self, source_id: str) -> str | None:
        with self.engine.connect() as connection:
            return connection.execute(
                text(
                    """
                    SELECT metadata ->> 'source_uri'
                    FROM agricultural_document_chunks
                    WHERE metadata ->> 'source_id' = :source_id
                    ORDER BY ordinal
                    LIMIT 1
                    """
                ),
                {"source_id": source_id},
            ).scalar_one_or_none()

    def has_content_hash(self, content_hash: str) -> bool:
        with self.engine.connect() as connection:
            return bool(
                connection.execute(
                    text(
                        """
                        SELECT EXISTS (
                            SELECT 1
                            FROM agricultural_document_chunks
                            WHERE metadata -> 'extra' ->> 'content_sha256' = :content_hash
                        )
                        """
                    ),
                    {"content_hash": content_hash},
                ).scalar_one()
            )

    def search(
        self, embedding: tuple[float, ...], limit: int, filters: RetrievalFilter | None = None
    ) -> list[RetrievedChunk]:
        clauses = [
            "("
            "COALESCE(metadata ->> 'pesticide_review_required', "
            "metadata -> 'extra' ->> 'pesticide_review_required', 'false') <> 'true' "
            "OR COALESCE(metadata ->> 'pesticide_validity_reviewed', "
            "metadata -> 'extra' ->> 'pesticide_validity_reviewed', 'false') = 'true'"
            ")"
        ]
        params: dict[str, object] = {
            "embedding": "[" + ",".join(str(value) for value in embedding) + "]",
            "limit": limit,
        }
        for field in (
            "document_type",
            "language",
            "publisher",
            "source_id",
            "crop",
            "state",
            "district",
            "soil_type",
            "season",
            "crop_stage",
            "topic",
            "embedding_provider",
            "embedding_model",
        ):
            value = getattr(filters, field, None) if filters else None
            if value:
                if field in {"embedding_provider", "embedding_model"}:
                    clauses.append(
                        f"COALESCE(metadata ->> '{field}', {':legacy_' + field}) = :{field}"
                    )
                    params[f"legacy_{field}"] = (
                        "gemini" if field == "embedding_provider" else "gemini-embedding-001"
                    )
                else:
                    clauses.append(f"metadata ->> '{field}' = :{field}")
                params[field] = value
        regional_order = ""
        crop_order = ""
        metadata_preference_order = ""
        if filters and filters.preferred_crop:
            params["preferred_crop"] = filters.preferred_crop
            crop_order = (
                "CASE WHEN lower(metadata ->> 'crop') = lower(:preferred_crop) "
                "THEN 0 WHEN metadata ->> 'crop' IS NULL THEN 1 ELSE 2 END, "
            )
        if filters:
            preferences = []
            for field in ("soil_type", "crop_stage", "season", "topic"):
                value = getattr(filters, f"preferred_{field}")
                if value:
                    parameter = f"preferred_{field}"
                    params[parameter] = value
                    preferences.append(
                        f"CASE WHEN lower(metadata ->> '{field}') "
                        f"LIKE '%' || lower(:{parameter}) || '%' "
                        f"THEN 0 WHEN metadata ->> '{field}' IS NULL THEN 1 ELSE 2 END, "
                    )
            metadata_preference_order = "".join(preferences)
        if filters and filters.preferred_district:
            params["preferred_district"] = filters.preferred_district
            if filters.preferred_state:
                params["preferred_state"] = filters.preferred_state
                regional_order = (
                    "CASE WHEN lower(metadata ->> 'district') = lower(:preferred_district) "
                    "THEN 0 WHEN lower(metadata ->> 'state') = lower(:preferred_state) "
                    "THEN 1 ELSE 2 END, "
                )
            else:
                regional_order = (
                    "CASE WHEN lower(metadata ->> 'district') = lower(:preferred_district) "
                    "THEN 0 ELSE 2 END, "
                )
        elif filters and filters.preferred_state:
            params["preferred_state"] = filters.preferred_state
            regional_order = (
                "CASE WHEN lower(metadata ->> 'state') = lower(:preferred_state) "
                "THEN 0 ELSE 1 END, "
            )
        statement = text(
            f"""
            SELECT chunk_id, document_id, ordinal, content, metadata,
                   1 - (embedding <=> CAST(:embedding AS vector)) AS score
            FROM agricultural_document_chunks
            WHERE {" AND ".join(clauses)}
            ORDER BY {crop_order}{regional_order}{metadata_preference_order}
                     embedding <=> CAST(:embedding AS vector)
            LIMIT :limit
            """
        )
        started = time.perf_counter()
        with self.engine.connect() as connection:
            # The pgvector default (one probe) missed relevant vectors in this small index.
            connection.execute(text("SET LOCAL ivfflat.probes = 10"))
            rows = connection.execute(statement, params).mappings().all()
        logger.info(
            "chat stage=postgres_vector_query duration_ms=%d result_count=%d",
            round((time.perf_counter() - started) * 1000),
            len(rows),
        )
        return [
            RetrievedChunk(
                DocumentChunk(
                    document_id=row["document_id"],
                    chunk_id=row["chunk_id"],
                    text=row["content"],
                    ordinal=row["ordinal"],
                    metadata=SourceMetadata(**row["metadata"]),
                ),
                float(row["score"]),
            )
            for row in rows
        ]

    def search_text(
        self, query: str, limit: int, filters: RetrievalFilter | None = None
    ) -> list[RetrievedChunk]:
        tokens = lexical_query_tokens(query)[:32]
        if not tokens:
            return []
        config = "simple" if any(ord(character) > 127 for character in query) else "english"
        vector = f"to_tsvector('{config}', content)"
        query_expression = f"to_tsquery('{config}', :query)"
        term_match = " + ".join(
            f"CASE WHEN {vector} @@ to_tsquery('{config}', :term_{index}) THEN 1 ELSE 0 END"
            for index in range(len(tokens))
        )
        minimum_matches = min(2, len(tokens))
        clauses = [f"{vector} @@ {query_expression}", f"({term_match}) >= :minimum_matches"]
        params: dict[str, object] = {
            "query": " | ".join(f"{token}:*" for token in tokens),
            "limit": limit,
            "minimum_matches": minimum_matches,
            "token_count": len(tokens),
        }
        params.update({f"term_{index}": f"{token}:*" for index, token in enumerate(tokens)})
        for field in (
            "document_type",
            "language",
            "publisher",
            "source_id",
            "crop",
            "state",
            "district",
            "soil_type",
            "season",
            "crop_stage",
            "topic",
        ):
            value = getattr(filters, field, None) if filters else None
            if value:
                clauses.append(f"metadata ->> '{field}' = :{field}")
                params[field] = value
        clauses.append(
            "("
            "COALESCE(metadata ->> 'pesticide_review_required', "
            "metadata -> 'extra' ->> 'pesticide_review_required', 'false') <> 'true' "
            "OR COALESCE(metadata ->> 'pesticide_validity_reviewed', "
            "metadata -> 'extra' ->> 'pesticide_validity_reviewed', 'false') = 'true'"
            ")"
        )
        regional_order = ""
        crop_order = ""
        metadata_preference_order = ""
        if filters and filters.preferred_crop:
            params["preferred_crop"] = filters.preferred_crop
            crop_order = (
                "CASE WHEN lower(metadata ->> 'crop') = lower(:preferred_crop) "
                "THEN 0 WHEN metadata ->> 'crop' IS NULL THEN 1 ELSE 2 END, "
            )
        if filters:
            preferences = []
            for field in ("soil_type", "crop_stage", "season", "topic"):
                value = getattr(filters, f"preferred_{field}")
                if value:
                    parameter = f"preferred_{field}"
                    params[parameter] = value
                    preferences.append(
                        f"CASE WHEN lower(metadata ->> '{field}') "
                        f"LIKE '%' || lower(:{parameter}) || '%' "
                        f"THEN 0 WHEN metadata ->> '{field}' IS NULL THEN 1 ELSE 2 END, "
                    )
            metadata_preference_order = "".join(preferences)
        if filters and filters.preferred_district:
            params["preferred_district"] = filters.preferred_district
            if filters.preferred_state:
                params["preferred_state"] = filters.preferred_state
                regional_order = (
                    "CASE WHEN lower(metadata ->> 'district') = lower(:preferred_district) "
                    "THEN 0 WHEN lower(metadata ->> 'state') = lower(:preferred_state) "
                    "THEN 1 ELSE 2 END, "
                )
            else:
                regional_order = (
                    "CASE WHEN lower(metadata ->> 'district') = lower(:preferred_district) "
                    "THEN 0 ELSE 2 END, "
                )
        elif filters and filters.preferred_state:
            params["preferred_state"] = filters.preferred_state
            regional_order = (
                "CASE WHEN lower(metadata ->> 'state') = lower(:preferred_state) "
                "THEN 0 ELSE 1 END, "
            )
        statement = text(
            f"""
            SELECT chunk_id, document_id, ordinal, content, metadata,
                   ({term_match})::float / :token_count AS score
            FROM agricultural_document_chunks
            WHERE {" AND ".join(clauses)}
            ORDER BY {crop_order}{regional_order}{metadata_preference_order}score DESC, ordinal
            LIMIT :limit
            """
        )
        with self.engine.connect() as connection:
            rows = connection.execute(statement, params).mappings().all()
        return [
            RetrievedChunk(
                DocumentChunk(
                    document_id=row["document_id"],
                    chunk_id=row["chunk_id"],
                    text=row["content"],
                    ordinal=row["ordinal"],
                    metadata=SourceMetadata(**row["metadata"]),
                ),
                float(row["score"]),
            )
            for row in rows
        ]

"""Storage contracts and an in-memory implementation for tests."""

import re
from collections.abc import Iterable

from app.rag.embeddings import cosine_similarity
from app.rag.safety import pesticide_guidance_is_retrievable
from app.rag.types import DocumentChunk, RetrievalFilter, RetrievedChunk, SourceMetadata

_LEXICAL_STOP_WORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "can",
    "do",
    "does",
    "for",
    "from",
    "how",
    "i",
    "in",
    "is",
    "it",
    "me",
    "my",
    "of",
    "on",
    "or",
    "should",
    "the",
    "to",
    "was",
    "what",
    "when",
    "where",
    "which",
    "who",
    "why",
    "with",
    "would",
}
_FILTER_FIELDS = (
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
)


def _metadata_matches(
    metadata: SourceMetadata,
    filters: RetrievalFilter | None,
    *,
    include_embedding_fields: bool,
) -> bool:
    if filters is not None:
        fields = _FILTER_FIELDS
        if include_embedding_fields:
            fields += ("embedding_provider", "embedding_model")
        for field in fields:
            value = getattr(filters, field)
            if value and getattr(metadata, field) != value:
                return False
    return pesticide_guidance_is_retrievable(
        metadata.pesticide_review_required,
        metadata.pesticide_validity_reviewed,
        metadata.extra,
    )


def _metadata_rank(item: RetrievedChunk, filters: RetrievalFilter | None) -> tuple[int, ...]:
    if filters is None:
        return (0,)
    metadata = item.chunk.metadata
    crop_rank = 0
    if filters.preferred_crop:
        if metadata.crop and metadata.crop.casefold() == filters.preferred_crop.casefold():
            crop_rank = 0
        elif metadata.crop is None:
            crop_rank = 1
        else:
            crop_rank = 2
    state_matches = bool(
        filters.preferred_state
        and metadata.state
        and metadata.state.casefold() == filters.preferred_state.casefold()
    )
    district_matches = bool(
        filters.preferred_district
        and metadata.district
        and metadata.district.casefold() == filters.preferred_district.casefold()
    )
    if filters.preferred_district:
        if district_matches:
            region_rank = 0
        elif state_matches:
            region_rank = 1
        else:
            region_rank = 2
    elif filters.preferred_state:
        region_rank = 0 if state_matches else 1
    else:
        region_rank = 0
    preference_ranks = []
    for field in ("soil_type", "crop_stage", "season", "topic"):
        preferred = getattr(filters, f"preferred_{field}")
        value = getattr(metadata, field)
        if preferred:
            if value and (
                value.casefold() == preferred.casefold()
                or (field == "topic" and preferred.casefold() in value.casefold())
            ):
                preference_ranks.append(0)
            else:
                preference_ranks.append(1 if value is None else 2)
        else:
            preference_ranks.append(0)
    return (crop_rank, region_rank, *preference_ranks)


def lexical_query_tokens(query: str) -> list[str]:
    tokens = []
    for token in re.findall(r"\w+", query.casefold()):
        if token in _LEXICAL_STOP_WORDS:
            continue
        if len(token) > 4 and token.endswith("ies"):
            token = token[:-3] + "y"
        elif len(token) > 4 and token.endswith("s") and not token.endswith("ss"):
            token = token[:-1]
        if token not in tokens:
            tokens.append(token)
    return tokens


class ChunkRepository:
    def add_many(self, chunks: Iterable[DocumentChunk]) -> None:
        raise NotImplementedError

    def has_source_id(self, source_id: str) -> bool:
        raise NotImplementedError

    def source_uri_for_id(self, source_id: str) -> str | None:
        raise NotImplementedError

    def has_content_hash(self, content_hash: str) -> bool:
        raise NotImplementedError

    def search(
        self, embedding: tuple[float, ...], limit: int, filters: RetrievalFilter | None = None
    ) -> list[RetrievedChunk]:
        raise NotImplementedError

    def search_text(
        self, query: str, limit: int, filters: RetrievalFilter | None = None
    ) -> list[RetrievedChunk]:
        raise NotImplementedError


class InMemoryChunkRepository(ChunkRepository):
    def __init__(self) -> None:
        self.chunks: list[DocumentChunk] = []

    def add_many(self, chunks: Iterable[DocumentChunk]) -> None:
        new_chunks = list(chunks)
        document_ids = {chunk.document_id for chunk in new_chunks}
        self.chunks = [chunk for chunk in self.chunks if chunk.document_id not in document_ids]
        self.chunks.extend(new_chunks)

    def has_source_id(self, source_id: str) -> bool:
        return any(chunk.metadata.source_id == source_id for chunk in self.chunks)

    def source_uri_for_id(self, source_id: str) -> str | None:
        return next(
            (
                chunk.metadata.source_uri
                for chunk in self.chunks
                if chunk.metadata.source_id == source_id
            ),
            None,
        )

    def has_content_hash(self, content_hash: str) -> bool:
        return any(
            chunk.metadata.extra.get("content_sha256") == content_hash for chunk in self.chunks
        )

    def search(
        self, embedding: tuple[float, ...], limit: int, filters: RetrievalFilter | None = None
    ) -> list[RetrievedChunk]:
        matches = []
        for chunk in self.chunks:
            metadata = chunk.metadata
            if not _metadata_matches(metadata, filters, include_embedding_fields=True):
                continue
            if chunk.embedding is not None:
                matches.append(RetrievedChunk(chunk, cosine_similarity(embedding, chunk.embedding)))
        return sorted(
            matches,
            key=lambda item: (_metadata_rank(item, filters), -item.score),
        )[:limit]

    def search_text(
        self, query: str, limit: int, filters: RetrievalFilter | None = None
    ) -> list[RetrievedChunk]:
        query_tokens = set(lexical_query_tokens(query))
        if not query_tokens:
            return []
        matches = []
        for chunk in self.chunks:
            metadata = chunk.metadata
            if not _metadata_matches(metadata, filters, include_embedding_fields=False):
                continue
            content_tokens = set(lexical_query_tokens(chunk.text))
            overlap = query_tokens & content_tokens
            if len(overlap) >= min(2, len(query_tokens)):
                score = len(overlap) / len(query_tokens)
                matches.append(RetrievedChunk(chunk, score))
        return sorted(
            matches,
            key=lambda item: (_metadata_rank(item, filters), -item.score),
        )[:limit]

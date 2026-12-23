"""Retrieval and context filtering boundary before an LLM."""

import logging

from app.rag.embeddings import EmbeddingProvider
from app.rag.repository import ChunkRepository
from app.rag.types import RetrievalFilter, RetrievedChunk, SourceMetadata

logger = logging.getLogger(__name__)


def _regional_applicability(metadata: SourceMetadata) -> str:
    region = metadata.extra.get("regional_applicability")
    if isinstance(region, str) and region.strip() and region.casefold() not in {
        "unknown",
        "unverified",
    }:
        return region
    if metadata.publisher == "Tamil Nadu Agricultural University":
        return "Tamil Nadu guidance; applicability outside Tamil Nadu is unverified"
    return "Unknown"


class RetrievalService:
    def __init__(
        self,
        repository: ChunkRepository,
        embedding_provider: EmbeddingProvider | None,
        minimum_score: float = 0.0,
    ):
        if not -1.0 <= minimum_score <= 1.0:
            raise ValueError("minimum_score must be between -1 and 1")
        self.repository = repository
        self.embedding_provider = embedding_provider
        self.minimum_score = minimum_score

    def retrieve(
        self,
        query: str,
        *,
        limit: int = 5,
        filters: RetrievalFilter | None = None,
        minimum_score: float | None = None,
    ) -> list[RetrievedChunk]:
        if not query.strip():
            raise ValueError("query must not be empty")
        if limit <= 0:
            raise ValueError("limit must be positive")
        score_floor = self.minimum_score if minimum_score is None else minimum_score
        if not -1.0 <= score_floor <= 1.0:
            raise ValueError("minimum_score must be between -1 and 1")
        if self.embedding_provider is None:
            logger.warning("Agricultural embeddings are unavailable; using lexical retrieval")
            results = self.repository.search_text(query, limit, filters)
            return [result for result in results if result.score >= score_floor]
        try:
            embedding = tuple(self.embedding_provider.embed(query))
        except RuntimeError as error:
            logger.warning(
                "Agricultural query embedding failed; using lexical retrieval (%s)",
                type(error).__name__,
            )
            results = self.repository.search_text(query, limit, filters)
            return [result for result in results if result.score >= score_floor]
        provider_name = getattr(self.embedding_provider, "provider_name", None)
        model_name = getattr(self.embedding_provider, "model_name", None)
        embedding_filters = RetrievalFilter(
            document_type=filters.document_type if filters else None,
            language=filters.language if filters else None,
            publisher=filters.publisher if filters else None,
            source_id=filters.source_id if filters else None,
            embedding_provider=provider_name,
            embedding_model=model_name,
        )
        results = self.repository.search(embedding, limit, embedding_filters)
        return [result for result in results if result.score >= score_floor]

    @staticmethod
    def context(results: list[RetrievedChunk]) -> list[dict[str, object]]:
        return [
            {
                "text": result.chunk.text,
                "score": result.score,
                "source": {
                    "source_id": result.chunk.metadata.source_id,
                    "title": result.chunk.metadata.title,
                    "publisher": result.chunk.metadata.publisher,
                    "source_uri": result.chunk.metadata.source_uri,
                    "publication_date": result.chunk.metadata.publication_date,
                    "document_type": result.chunk.metadata.document_type,
                    "language": result.chunk.metadata.language,
                    "regional_applicability": _regional_applicability(result.chunk.metadata),
                    "source_verification_status": result.chunk.metadata.extra.get(
                        "source_verification_status", "unspecified"
                    ),
                },
            }
            for result in results
        ]

    @staticmethod
    def source_documents(results: list[RetrievedChunk]) -> list[dict[str, object]]:
        documents: list[dict[str, object]] = []
        seen_source_ids: set[str] = set()
        for result in results:
            metadata = result.chunk.metadata
            if metadata.source_id in seen_source_ids:
                continue
            seen_source_ids.add(metadata.source_id)
            documents.append(
                {
                    "source_id": metadata.source_id,
                    "title": metadata.title,
                    "publisher": metadata.publisher,
                    "source_uri": metadata.source_uri,
                    "regional_applicability": _regional_applicability(metadata),
                    "source_verification_status": metadata.extra.get(
                        "source_verification_status", "unspecified"
                    ),
                }
            )
        return documents

"""Retrieval and context filtering boundary before an LLM."""

import logging
import time
from dataclasses import replace

from app.rag.embeddings import EmbeddingProvider
from app.rag.repository import ChunkRepository
from app.rag.safety import normalize_crop
from app.rag.types import RetrievalFilter, RetrievedChunk, SourceMetadata

logger = logging.getLogger(__name__)
_FILTERABLE_TOP_LEVEL_FIELDS = (
    "author",
    "document_version",
    "crop",
    "state",
    "district",
    "soil_type",
    "season",
    "crop_stage",
    "topic",
    "page_number",
)


def _regional_applicability(metadata: SourceMetadata) -> str:
    region = metadata.extra.get("regional_applicability")
    if (
        isinstance(region, str)
        and region.strip()
        and region.casefold()
        not in {
            "unknown",
            "unverified",
        }
    ):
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
        default_limit: int = 5,
    ):
        if not -1.0 <= minimum_score <= 1.0:
            raise ValueError("minimum_score must be between -1 and 1")
        if default_limit <= 0:
            raise ValueError("default_limit must be positive")
        self.repository = repository
        self.embedding_provider = embedding_provider
        self.minimum_score = minimum_score
        self.default_limit = default_limit

    def retrieve(
        self,
        query: str,
        *,
        limit: int | None = None,
        filters: RetrievalFilter | None = None,
        minimum_score: float | None = None,
    ) -> list[RetrievedChunk]:
        started = time.perf_counter()
        if not query.strip():
            raise ValueError("query must not be empty")
        limit = self.default_limit if limit is None else limit
        if limit <= 0:
            raise ValueError("limit must be positive")
        score_floor = self.minimum_score if minimum_score is None else minimum_score
        if not -1.0 <= score_floor <= 1.0:
            raise ValueError("minimum_score must be between -1 and 1")
        filters = self._query_filters(query, filters)
        if self.embedding_provider is None:
            logger.warning("Agricultural embeddings are unavailable; using lexical retrieval")
            query_started = time.perf_counter()
            results = self.repository.search_text(query, limit, filters)
            logger.info(
                "rag retrieval mode=lexical duration_ms=%d",
                round((time.perf_counter() - query_started) * 1000),
            )
            return [result for result in results if result.score >= score_floor]
        embedding_started = time.perf_counter()
        try:
            embedding = tuple(self.embedding_provider.embed(query))
        except RuntimeError as error:
            logger.warning(
                "Agricultural query embedding failed; using lexical retrieval (%s)",
                type(error).__name__,
            )
            results = self.repository.search_text(query, limit, filters)
            return [result for result in results if result.score >= score_floor]
        finally:
            logger.info(
                "chat stage=embedding duration_ms=%d",
                round((time.perf_counter() - embedding_started) * 1000),
            )
        provider_name = getattr(self.embedding_provider, "provider_name", None)
        model_name = getattr(self.embedding_provider, "model_name", None)
        embedding_filters = RetrievalFilter(
            document_type=filters.document_type if filters else None,
            language=filters.language if filters else None,
            publisher=filters.publisher if filters else None,
            source_id=filters.source_id if filters else None,
            embedding_provider=provider_name,
            embedding_model=model_name,
            crop=filters.crop if filters else None,
            state=filters.state if filters else None,
            district=filters.district if filters else None,
            soil_type=filters.soil_type if filters else None,
            season=filters.season if filters else None,
            crop_stage=filters.crop_stage if filters else None,
            topic=filters.topic if filters else None,
            preferred_crop=filters.preferred_crop if filters else None,
            preferred_state=filters.preferred_state if filters else None,
            preferred_district=filters.preferred_district if filters else None,
            preferred_soil_type=filters.preferred_soil_type if filters else None,
            preferred_crop_stage=filters.preferred_crop_stage if filters else None,
            preferred_season=filters.preferred_season if filters else None,
            preferred_topic=filters.preferred_topic if filters else None,
        )
        query_started = time.perf_counter()
        try:
            results = self.repository.search(embedding, limit, embedding_filters)
        finally:
            logger.info(
                "chat stage=vector_search duration_ms=%d",
                round((time.perf_counter() - query_started) * 1000),
            )
        filtered_results = [result for result in results if result.score >= score_floor]
        logger.info(
            "chat stage=rag_retrieval duration_ms=%d result_count=%d",
            round((time.perf_counter() - started) * 1000),
            len(filtered_results),
        )
        return filtered_results

    @staticmethod
    def _query_filters(query: str, filters: RetrievalFilter | None) -> RetrievalFilter:
        crop = normalize_crop(query)
        preferred_crop = (
            (filters.preferred_crop if filters else None)
            or (filters.crop if filters else None)
            or crop
        )
        query_state = "Maharashtra" if "maharashtra" in query.casefold() else None
        preferred_state = (
            (filters.preferred_state if filters else None)
            or (filters.state if filters else None)
            or query_state
        )
        normalized_query = query.casefold()
        query_season = next(
            (season for season in ("kharif", "rabi") if season in normalized_query), None
        )
        query_topic = next(
            (
                topic
                for topic, terms in (
                    ("varieties", ("variety", "varieties", "cultivar")),
                    ("seed treatment", ("seed treatment", "seed treat")),
                    ("sowing", ("sowing", "sow", "spacing", "planting")),
                    ("irrigation", ("irrigation", "irrigate", "water")),
                    ("fertilizers", ("fertilizer", "fertiliser", "nutrient")),
                    ("weeds", ("weed",)),
                    ("pests", ("pest", "insect")),
                    ("diseases", ("disease", "fungal", "bacterial")),
                    ("harvesting", ("harvest",)),
                    ("weather", ("weather", "rainfall", "drought", "dry spell")),
                )
                if any(term in normalized_query for term in terms)
            ),
            None,
        )
        return replace(
            filters or RetrievalFilter(),
            preferred_crop=preferred_crop,
            preferred_state=preferred_state,
            preferred_soil_type=(
                (filters.preferred_soil_type if filters else None)
                or (filters.soil_type if filters else None)
            ),
            preferred_crop_stage=(
                (filters.preferred_crop_stage if filters else None)
                or (filters.crop_stage if filters else None)
            ),
            preferred_season=(
                (filters.preferred_season if filters else None)
                or (filters.season if filters else None)
                or query_season
            ),
            preferred_topic=(
                (filters.preferred_topic if filters else None)
                or (filters.topic if filters else None)
                or query_topic
            ),
        )

    @staticmethod
    def context(results: list[RetrievedChunk]) -> list[dict[str, object]]:
        contexts: list[dict[str, object]] = []
        seen_excerpts: set[tuple[str, int | None, str]] = set()
        for result in results:
            metadata = result.chunk.metadata
            excerpt_key = (metadata.source_id, metadata.page_number, result.chunk.text)
            if excerpt_key in seen_excerpts:
                continue
            seen_excerpts.add(excerpt_key)
            source: dict[str, object] = {
                "source_id": metadata.source_id,
                "title": metadata.title,
                "publisher": metadata.publisher,
                "source_institution": metadata.source_institution or metadata.publisher,
                "source_uri": metadata.source_uri,
                "publication_date": metadata.publication_date,
                "document_type": metadata.document_type,
                "language": metadata.language,
                "regional_applicability": _regional_applicability(metadata),
                "source_verification_status": metadata.extra.get(
                    "source_verification_status", "unspecified"
                ),
                "pesticide_validity_reviewed": metadata.pesticide_validity_reviewed
                or metadata.extra.get("pesticide_validity_reviewed") is True,
            }
            for field in _FILTERABLE_TOP_LEVEL_FIELDS:
                value = getattr(metadata, field)
                if value is not None:
                    source[field] = value
            contexts.append(
                {
                    "text": result.chunk.text,
                    "score": result.score,
                    "source": source,
                }
            )
        return contexts

    @staticmethod
    def source_documents(results: list[RetrievedChunk]) -> list[dict[str, object]]:
        documents: list[dict[str, object]] = []
        by_source_id: dict[str, dict[str, object]] = {}
        pages_by_source_id: dict[str, set[int]] = {}
        values_by_source_id: dict[str, dict[str, set[str]]] = {}
        page_values_by_source_id: dict[str, dict[int | None, dict[str, str]]] = {}
        aggregate_fields = (
            "crop",
            "state",
            "district",
            "soil_type",
            "season",
            "crop_stage",
            "topic",
        )
        for result in results:
            metadata = result.chunk.metadata
            document = by_source_id.get(metadata.source_id)
            if document is None:
                document = {
                    "source_id": metadata.source_id,
                    "title": metadata.title,
                    "publisher": metadata.publisher,
                    "source_uri": metadata.source_uri,
                    "regional_applicability": _regional_applicability(metadata),
                    "source_verification_status": metadata.extra.get(
                        "source_verification_status", "unspecified"
                    ),
                }
                if metadata.source_institution:
                    document["source_institution"] = metadata.source_institution
                for field in (
                    "author",
                    "document_version",
                    "publication_date",
                ):
                    value = getattr(metadata, field)
                    if value is not None:
                        document[field] = value
                by_source_id[metadata.source_id] = document
                pages_by_source_id[metadata.source_id] = set()
                values_by_source_id[metadata.source_id] = {
                    field: set() for field in aggregate_fields
                }
                page_values_by_source_id[metadata.source_id] = {}
                documents.append(document)
            page_values = page_values_by_source_id[metadata.source_id].setdefault(
                metadata.page_number, {}
            )
            for field in aggregate_fields:
                value = getattr(metadata, field)
                if value is not None:
                    values_by_source_id[metadata.source_id][field].add(value)
                    page_values[field] = value
            if metadata.page_number is not None:
                pages_by_source_id[metadata.source_id].add(metadata.page_number)
        for source_id, pages in pages_by_source_id.items():
            if pages:
                by_source_id[source_id]["page_numbers"] = sorted(pages)
            for field, values in values_by_source_id[source_id].items():
                page_values = page_values_by_source_id[source_id].values()
                if len(values) == 1 and all(field in page for page in page_values):
                    by_source_id[source_id][field] = next(iter(values))
                elif values:
                    by_source_id[source_id][f"{field}s"] = sorted(values)
            page_metadata = []
            for page_number, values in sorted(
                page_values_by_source_id[source_id].items(),
                key=lambda item: (item[0] is None, item[0] or 0),
            ):
                page = dict(values)
                if page_number is not None:
                    page["page_number"] = page_number
                if page:
                    page_metadata.append(page)
            if page_metadata:
                by_source_id[source_id]["page_metadata"] = page_metadata
        return documents

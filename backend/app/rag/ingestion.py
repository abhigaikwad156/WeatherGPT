"""Trusted agricultural document ingestion pipeline."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from uuid import NAMESPACE_URL, uuid5

from app.rag.chunking import chunk_document
from app.rag.embeddings import EmbeddingProvider
from app.rag.extract import extract_pages
from app.rag.repository import ChunkRepository
from app.rag.safety import contains_pesticide_guidance
from app.rag.types import AgriculturalDocument, DocumentChunk, SourceMetadata


class DocumentIngestionService:
    def __init__(
        self,
        repository: ChunkRepository,
        embedding_provider: EmbeddingProvider,
        trusted_publishers: Iterable[str],
    ) -> None:
        self.repository = repository
        self.embedding_provider = embedding_provider
        self.trusted_publishers = frozenset(trusted_publishers)

    def ingest(
        self,
        content: bytes,
        mime_type: str,
        metadata: SourceMetadata,
        *,
        max_characters: int = 1200,
        overlap: int = 120,
        on_progress: Callable[[str, int], None] | None = None,
    ) -> list[DocumentChunk]:
        return self.ingest_pages(
            extract_pages(content, mime_type),
            metadata,
            max_characters=max_characters,
            overlap=overlap,
            on_progress=on_progress,
        )

    def ingest_pages(
        self,
        pages: Sequence[tuple[int | None, str]],
        metadata: SourceMetadata,
        *,
        metadata_by_page: Mapping[int | None, SourceMetadata] | None = None,
        max_characters: int = 1200,
        overlap: int = 120,
        on_progress: Callable[[str, int], None] | None = None,
    ) -> list[DocumentChunk]:
        if not metadata.trusted or metadata.publisher not in self.trusted_publishers:
            raise ValueError(
                "document publisher is not in the trusted agricultural source allowlist"
            )
        provider_name = getattr(self.embedding_provider, "provider_name", None)
        model_name = getattr(self.embedding_provider, "model_name", None)
        if provider_name and model_name:
            metadata = replace(
                metadata,
                embedding_provider=provider_name,
                embedding_model=model_name,
            )
        document_id = uuid5(NAMESPACE_URL, f"weathergpt:{metadata.source_id}")
        document_chunks: list[DocumentChunk] = []
        for page_number, page_text in pages:
            normalized_text = " ".join(page_text.split())
            if not normalized_text:
                continue
            page_metadata = (
                metadata_by_page.get(page_number, metadata) if metadata_by_page else metadata
            )
            page_metadata = replace(
                page_metadata,
                page_number=page_number,
                embedding_provider=provider_name or page_metadata.embedding_provider,
                embedding_model=model_name or page_metadata.embedding_model,
                extra={**metadata.extra, **page_metadata.extra},
            )
            document = AgriculturalDocument(normalized_text, page_metadata, document_id)
            for chunk in chunk_document(document, max_characters=max_characters, overlap=overlap):
                document_chunks.append(
                    DocumentChunk(
                        document_id=document_id,
                        chunk_id=uuid5(document_id, str(len(document_chunks))),
                        text=chunk.text,
                        metadata=replace(
                            chunk.metadata,
                            pesticide_review_required=(
                                chunk.metadata.pesticide_review_required
                                or contains_pesticide_guidance(chunk.text)
                            ),
                        ),
                        ordinal=len(document_chunks),
                    )
                )
        if not document_chunks:
            raise ValueError("Document contains no non-empty pages to ingest")
        if on_progress:
            on_progress("chunks", len(document_chunks))
        embed_many = getattr(self.embedding_provider, "embed_many", None)
        if callable(embed_many):
            embeddings = embed_many(
                [chunk.text for chunk in document_chunks], task_type="RETRIEVAL_DOCUMENT"
            )
        else:
            embeddings = [
                self.embedding_provider.embed(chunk.text, task_type="RETRIEVAL_DOCUMENT")
                for chunk in document_chunks
            ]
        if on_progress:
            on_progress("embeddings", len(embeddings))
        chunks = [
            DocumentChunk(
                chunk.document_id,
                chunk.chunk_id,
                chunk.text,
                chunk.metadata,
                chunk.ordinal,
                tuple(embedding),
            )
            for chunk, embedding in zip(document_chunks, embeddings, strict=True)
        ]
        self.repository.add_many(chunks)
        if on_progress:
            on_progress("stored", len(chunks))
        return chunks

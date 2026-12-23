"""Discover reviewable sources or ingest explicitly reviewed RAG candidates."""

import argparse
import json
from pathlib import Path
from typing import Any

import httpx

from app.core.config import get_settings
from app.infrastructure.database import engine
from app.rag.discovery import discover_documents, manifest_document
from app.rag.discovery_ingestion import ingest_reviewed_manifest
from app.rag.embeddings import create_embedding_provider
from app.rag.postgres import PgVectorChunkRepository

_REVIEW_FIELDS = (
    "title",
    "publisher",
    "publication_date",
    "language",
    "document_type",
    "regional_applicability",
    "regional_scope_hint",
    "matched_topics",
    "pesticide_validity_reviewed",
    "approved",
    "metadata_verified",
)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    discover_parser = subparsers.add_parser("discover", help="find candidates; never ingest")
    discover_parser.add_argument("--manifest", type=Path, required=True)
    discover_parser.add_argument("--max-documents", type=int)
    discover_parser.add_argument("--max-document-bytes", type=int)
    discover_parser.add_argument("--max-index-pages", type=int)
    ingest_parser = subparsers.add_parser("ingest", help="ingest reviewed manifest entries")
    ingest_parser.add_argument("--manifest", type=Path, required=True)
    ingest_parser.add_argument("--state-db", type=Path)
    ingest_parser.add_argument("--max-documents", type=int)
    ingest_parser.add_argument(
        "--allow-unverified-candidates",
        action="store_true",
        help="ingest candidates without approval or metadata verification",
    )
    arguments = parser.parse_args(argv)
    settings = get_settings()

    if arguments.command == "discover":
        if not settings.rag_discovery_index_urls:
            parser.error("Configure RAG_DISCOVERY_INDEX_URLS with trusted HTML index pages")
        document_limit = (
            settings.rag_discovery_max_documents
            if arguments.max_documents is None
            else arguments.max_documents
        )
        byte_limit = (
            settings.rag_discovery_max_document_bytes
            if arguments.max_document_bytes is None
            else arguments.max_document_bytes
        )
        index_limit = (
            settings.rag_discovery_max_index_pages
            if arguments.max_index_pages is None
            else arguments.max_index_pages
        )
        if document_limit <= 0 or byte_limit <= 0 or index_limit <= 0:
            parser.error("Discovery limits must be positive")
        if byte_limit > settings.rag_web_max_download_bytes:
            parser.error("Document byte limit cannot exceed RAG_WEB_MAX_DOWNLOAD_BYTES")
        result = discover_documents(
            settings.rag_discovery_index_urls,
            settings.rag_trusted_domains,
            max_documents=document_limit,
            max_document_bytes=byte_limit,
            max_index_pages=index_limit,
        )
        candidates = [manifest_document(document) for document in result.documents]
        candidates = _preserve_reviewed_metadata(arguments.manifest, candidates)
        arguments.manifest.parent.mkdir(parents=True, exist_ok=True)
        arguments.manifest.write_text(
            json.dumps({"documents": candidates}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(
            json.dumps(
                {
                    "status": "discovered",
                    "discovered": len(candidates),
                    "duplicate_count": result.duplicate_count,
                    "errors": result.errors,
                    "manifest": str(arguments.manifest),
                    "review_required": True,
                },
                ensure_ascii=False,
            )
        )
        return

    document_limit = (
        settings.rag_discovery_max_documents
        if arguments.max_documents is None
        else arguments.max_documents
    )
    state_path = arguments.state_db or settings.rag_discovery_state_path
    repository = PgVectorChunkRepository(engine)
    try:
        result = ingest_reviewed_manifest(
            arguments.manifest,
            state_path,
            repository,
            settings.rag_trusted_publishers,
            settings.rag_trusted_domains,
            min(
                settings.rag_discovery_max_document_bytes,
                settings.rag_web_max_download_bytes,
            ),
            settings.gemini_api_key or "",
            settings.rag_embedding_model,
            settings.rag_embedding_dimension,
            max_documents=document_limit,
            allow_unverified_candidates=arguments.allow_unverified_candidates,
            embedding_provider=create_embedding_provider(settings),
        )
    except (OSError, RuntimeError, ValueError, httpx.HTTPError) as error:
        parser.exit(1, f"RAG discovery ingestion failed: {error}\n")
    print(json.dumps(result, ensure_ascii=False))


def _preserve_reviewed_metadata(
    manifest_path: Path, fresh_candidates: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    try:
        previous_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return fresh_candidates
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Unable to read existing discovery manifest: {error}") from error
    previous_documents = previous_manifest.get("documents")
    if not isinstance(previous_documents, list):
        raise ValueError("Existing discovery manifest 'documents' must be a list")
    previous_by_id = {
        candidate.get("source_id"): candidate
        for candidate in previous_documents
        if isinstance(candidate, dict) and isinstance(candidate.get("source_id"), str)
    }
    for candidate in fresh_candidates:
        previous = previous_by_id.get(candidate["source_id"])
        if previous and previous.get("content_sha256") == candidate["content_sha256"]:
            for field in _REVIEW_FIELDS:
                if field in previous:
                    candidate[field] = previous[field]
    return fresh_candidates


if __name__ == "__main__":
    main()

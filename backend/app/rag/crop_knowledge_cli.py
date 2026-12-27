"""Ingest the reviewed soybean and cotton source manifest into the existing RAG store."""

import argparse
import hashlib
import json
import mimetypes
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.infrastructure.database import engine
from app.rag.embeddings import create_embedding_provider
from app.rag.extract import extract_html_sections, extract_pages
from app.rag.ingest_cli import ingest_source
from app.rag.postgres import PgVectorChunkRepository
from app.rag.types import SourceMetadata

_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_MANIFEST = _ROOT / "documents" / "soybean-cotton" / "manifest.json"


def _selected_pages(
    content: bytes, mime_type: str, selection: dict[str, object] | None
) -> tuple[list[tuple[int | None, str]], list[int]]:
    if selection and selection.get("html_anchors"):
        pages = extract_html_sections(content, set(selection["html_anchors"]))
    else:
        pages = extract_pages(content, mime_type)

    page_sections = selection.get("page_sections", {}) if selection else {}
    if not isinstance(page_sections, dict):
        raise ValueError("page_sections must be an object keyed by PDF page number")
    for page_number, section in page_sections.items():
        if not isinstance(section, dict):
            raise ValueError(f"section for page {page_number} must be an object")
        start_marker = section.get("start_marker")
        end_marker = section.get("end_marker")
        if not isinstance(start_marker, str) or not start_marker:
            raise ValueError(f"section for page {page_number} must define a start_marker")
        if end_marker is not None and (not isinstance(end_marker, str) or not end_marker):
            raise ValueError(f"section for page {page_number} has an invalid end_marker")

    requested_pages = selection.get("pages") if selection else None
    if requested_pages is not None:
        requested = {int(page) for page in requested_pages}
        available = {page_number for page_number, _ in pages if page_number is not None}
        missing = requested - available
        if missing:
            raise ValueError(f"selected PDF pages are unavailable: {sorted(missing)}")
        pages = [page for page in pages if page[0] in requested]

    selected: list[tuple[int | None, str]] = []
    skipped_duplicates: list[int] = []
    seen_page_hashes: set[str] = set()
    for page_number, page_text in pages:
        section = page_sections.get(str(page_number))
        if section is not None:
            lowered_text = page_text.casefold()
            start_marker = section["start_marker"]
            start = lowered_text.find(start_marker.casefold())
            if start < 0:
                raise ValueError(
                    f"start_marker for page {page_number} was not found in the source"
                )
            end_marker = section.get("end_marker")
            end = (
                lowered_text.find(end_marker.casefold(), start + len(start_marker))
                if end_marker
                else -1
            )
            if end_marker and end < 0:
                raise ValueError(f"end_marker for page {page_number} was not found in the source")
            page_text = page_text[start:end if end >= 0 else None]
        normalized = " ".join(page_text.split())
        if not normalized:
            continue
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        if digest in seen_page_hashes:
            if page_number is not None:
                skipped_duplicates.append(page_number)
            continue
        seen_page_hashes.add(digest)
        selected.append((page_number, normalized))
    if not selected:
        raise ValueError("source selection contains no unique, extractable pages")
    return selected, skipped_duplicates


def _metadata_by_page(
    source: dict[str, object], metadata: SourceMetadata
) -> dict[int | None, SourceMetadata]:
    selection = source.get("selection")
    if not isinstance(selection, dict):
        return {}
    page_metadata = selection.get("page_metadata")
    if not isinstance(page_metadata, dict):
        return {}
    metadata_by_page: dict[int | None, SourceMetadata] = {}
    valid_fields = {
        "crop",
        "state",
        "district",
        "soil_type",
        "season",
        "crop_stage",
        "topic",
    }
    for page, values in page_metadata.items():
        if not isinstance(values, dict):
            raise ValueError(f"metadata for page {page} must be an object")
        fields = {key: value for key, value in values.items() if key in valid_fields}
        metadata_by_page[int(page)] = SourceMetadata(**{**metadata.__dict__, **fields})
    return metadata_by_page


def ingest_manifest(manifest_path: Path) -> dict[str, object]:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    root = manifest_path.parent
    settings = get_settings()
    repository = PgVectorChunkRepository(engine)
    embedding_provider = create_embedding_provider(settings)
    results: list[dict[str, object]] = []

    for source in manifest["sources"]:
        source_path = root / source["file"]
        source_url = source["url"]
        title = source["title"]
        try:
            if not source_path.is_file():
                raise ValueError(f"archived original does not exist: {source_path}")
            content = source_path.read_bytes()
            content_hash = hashlib.sha256(content).hexdigest()
            if content_hash != source["sha256"]:
                raise ValueError(
                    "archived original hash differs from reviewed manifest; "
                    "rediscover and review the source before ingestion"
                )
            mime_type, _ = mimetypes.guess_type(source_path.name)
            if mime_type is None:
                raise ValueError(f"could not determine document type for {source_path.name}")
            selection = source.get("selection")
            pages, duplicate_pages = _selected_pages(content, mime_type, selection)
            publisher = source["publisher"]
            metadata = SourceMetadata(
                source_id=source["source_id"],
                title=title,
                publisher=publisher,
                source_uri=source_url,
                publication_date=source.get("publication_date"),
                language=source["language"],
                document_type=source["document_type"],
                trusted=publisher in settings.rag_trusted_publishers,
                source_institution=source.get("source_institution"),
                author=source.get("author"),
                document_version=source.get("document_version"),
                crop=source.get("crop"),
                state=source.get("state"),
                district=source.get("district"),
                soil_type=source.get("soil_type"),
                season=source.get("season"),
                crop_stage=source.get("crop_stage"),
                topic=source.get("topic"),
                extra={
                    "regional_applicability": source["regional_applicability"],
                    "source_verification_status": "official-source-reviewed",
                },
            )
            report = ingest_source(
                str(source_path),
                metadata,
                repository,
                settings.rag_trusted_publishers,
                settings.rag_trusted_domains,
                settings.rag_web_max_download_bytes,
                settings.gemini_api_key or "",
                settings.rag_embedding_model,
                settings.rag_embedding_dimension,
                embedding_provider=embedding_provider,
                expected_content_sha256=source["sha256"],
                pages=pages,
                metadata_by_page=_metadata_by_page(source, metadata),
            )
            results.append(
                {
                    **report,
                    "selected_pages": [
                        page_number for page_number, _ in pages if page_number is not None
                    ],
                    "duplicate_pages_skipped": duplicate_pages,
                    "database_confirmed": (
                        report["status"] == "ingested"
                        and repository.has_source_id(source["source_id"])
                    ),
                }
            )
            if (
                report["status"] == "failed"
                and "quota exceeded" in str(report.get("error", "")).casefold()
            ):
                for remaining in manifest["sources"][len(results) :]:
                    results.append(
                        {
                            "status": "not_attempted",
                            "source_id": remaining.get("source_id"),
                            "source_url": remaining.get("url"),
                            "title": remaining.get("title"),
                            "error": "Embedding provider quota was exceeded by an earlier source.",
                        }
                    )
                break
        except (OSError, RuntimeError, SQLAlchemyError, UnicodeError, ValueError) as error:
            error_detail = (
                f"Database operation failed ({type(error).__name__})"
                if isinstance(error, SQLAlchemyError)
                else str(error)
            )
            results.append(
                {
                    "status": "failed",
                    "source_id": source.get("source_id"),
                    "source_url": source_url,
                    "title": title,
                    "error": error_detail,
                }
            )

    ingested = [item for item in results if item["status"] == "ingested"]
    skipped = [item for item in results if item["status"] == "skipped_duplicate"]
    failed = [item for item in results if item["status"] == "failed"]
    not_attempted = [item for item in results if item["status"] == "not_attempted"]
    return {
        "source_urls_checked": manifest["discovery_summary"]["provided_source_urls"],
        "additional_official_documents_reviewed": manifest["discovery_summary"][
            "additional_official_documents_reviewed"
        ],
        "documents_selected": len(manifest["sources"]),
        "documents_processed": len(ingested),
        "documents_skipped_as_duplicates": len(skipped),
        "documents_failed": len(failed),
        "documents_not_attempted": len(not_attempted),
        "chunks_inserted": sum(int(item.get("chunk_count") or 0) for item in ingested),
        "embeddings_inserted": sum(int(item.get("embeddings_stored") or 0) for item in ingested),
        "database_confirmed": all(item.get("database_confirmed") is True for item in ingested),
        "failed_urls": [
            {"url": item.get("source_url"), "error": item.get("error")} for item in failed
        ],
        "not_ingested": manifest.get("not_ingested", []),
        "results": results,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=_DEFAULT_MANIFEST)
    arguments = parser.parse_args(argv)
    report = ingest_manifest(arguments.manifest)
    print(json.dumps(report, ensure_ascii=False))
    if report["documents_failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

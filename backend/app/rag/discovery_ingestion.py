"""Review-gated, resumable ingestion of discovered agricultural documents."""

import hashlib
import json
import sqlite3
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from sqlalchemy.exc import SQLAlchemyError

from app.rag.embeddings import EmbeddingProvider
from app.rag.ingest_cli import ingest_source
from app.rag.repository import ChunkRepository
from app.rag.types import SourceMetadata


class IngestionState:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS document_ingestion_state (
                    source_id TEXT PRIMARY KEY,
                    source_uri TEXT NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL,
                    error TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def get(self, source_id: str) -> dict[str, str] | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT source_uri, content_sha256, status, error "
                "FROM document_ingestion_state WHERE source_id = ?",
                (source_id,),
            ).fetchone()
        if row is None:
            return None
        return dict(zip(("source_uri", "content_sha256", "status", "error"), row, strict=True))

    def set(
        self,
        source_id: str,
        source_uri: str,
        content_sha256: str,
        status: str,
        error: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO document_ingestion_state
                    (source_id, source_uri, content_sha256, status, error, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    source_uri = excluded.source_uri,
                    content_sha256 = excluded.content_sha256,
                    status = excluded.status,
                    error = excluded.error,
                    updated_at = excluded.updated_at
                """,
                (
                    source_id,
                    source_uri,
                    content_sha256,
                    status,
                    error,
                    datetime.now(UTC).isoformat(),
                ),
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)


def ingest_reviewed_manifest(
    manifest_path: Path,
    state_path: Path,
    repository: ChunkRepository,
    trusted_publishers: Iterable[str],
    trusted_domains: Iterable[str],
    max_download_bytes: int,
    embedding_api_key: str,
    embedding_model: str,
    embedding_dimension: int,
    *,
    max_documents: int = 10,
    allow_unverified_candidates: bool = False,
    http_client: httpx.Client | None = None,
    resolver: Callable[[str, int], Iterable[str]] | None = None,
    embedding_provider: EmbeddingProvider | None = None,
) -> dict[str, Any]:
    if max_documents <= 0:
        raise ValueError("max_documents must be positive")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        documents = manifest["documents"]
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as error:
        raise ValueError(f"Unable to read discovery manifest: {error}") from error
    if not isinstance(documents, list):
        raise ValueError("Discovery manifest 'documents' must be a list")

    state = IngestionState(state_path)
    publishers = set(trusted_publishers)
    domains = {_normalized_host(domain) for domain in trusted_domains}
    report: dict[str, Any] = {"processed": 0, "ingested": 0, "results": []}
    client = http_client or httpx.Client(
        timeout=httpx.Timeout(20, connect=5), follow_redirects=False, trust_env=False
    )
    try:
        for candidate in documents:
            if report["processed"] >= max_documents:
                break
            report["processed"] += 1
            candidate_id = (
                candidate.get("source_id", "unknown")
                if isinstance(candidate, dict)
                else "unknown"
            )
            source_uri = candidate.get("url", "") if isinstance(candidate, dict) else ""
            content_hash = (
                candidate.get("content_sha256", "")
                if isinstance(candidate, dict)
                else ""
            )
            try:
                metadata = _reviewed_metadata(
                    candidate,
                    publishers,
                    domains,
                    allow_unverified=allow_unverified_candidates,
                )
                source_uri = metadata.source_uri
                content_hash = candidate.get("content_sha256")
                if not isinstance(content_hash, str) or not _is_sha256(content_hash):
                    raise ValueError("Reviewed candidate has no valid discovery content hash")
            except (KeyError, TypeError, ValueError) as error:
                state.set(
                    candidate_id if isinstance(candidate_id, str) else "unknown",
                    source_uri if isinstance(source_uri, str) else "",
                    content_hash if isinstance(content_hash, str) else "",
                    "rejected",
                    str(error),
                )
                report["results"].append(
                    {"status": "rejected", "source_id": candidate_id, "error": str(error)}
                )
                continue

            previous = state.get(metadata.source_id)
            if (
                previous
                and previous["source_uri"] == source_uri
                and previous["content_sha256"] == content_hash
                and previous["status"] in {"ingested", "skipped_duplicate"}
            ):
                result = {"status": "skipped_duplicate", "source_id": metadata.source_id}
                report["results"].append(result)
                continue

            state.set(metadata.source_id, source_uri or "", content_hash, "ingesting")
            try:
                result = ingest_source(
                    source_uri or "",
                    metadata,
                    repository,
                    list(publishers),
                    list(domains),
                    max_download_bytes,
                    embedding_api_key,
                    embedding_model,
                    embedding_dimension,
                    http_client=client,
                    resolver=resolver,
                    embedding_provider=embedding_provider,
                    expected_content_sha256=content_hash,
                )
            except (OSError, RuntimeError, SQLAlchemyError, ValueError, httpx.HTTPError) as error:
                state.set(metadata.source_id, source_uri or "", content_hash, "failed", str(error))
                report["results"].append(
                    {"status": "failed", "source_id": metadata.source_id, "error": str(error)}
                )
                continue
            status = str(result["status"])
            error = str(result["error"]) if result.get("error") else None
            state.set(metadata.source_id, source_uri or "", content_hash, status, error)
            report["results"].append(result)
            if status == "ingested":
                report["ingested"] += 1
    finally:
        if http_client is None:
            client.close()
    return report


def _reviewed_metadata(
    candidate: object,
    trusted_publishers: set[str],
    trusted_domains: set[str],
    *,
    allow_unverified: bool = False,
) -> SourceMetadata:
    if not isinstance(candidate, dict):
        raise ValueError("Candidate entries must be JSON objects")
    if (
        not allow_unverified
        and (
            candidate.get("approved") is not True
            or candidate.get("metadata_verified") is not True
        )
    ):
        raise ValueError("Candidate requires approved=true and metadata_verified=true")
    required = ("source_id", "url", "title", "publisher")
    if any(
        not isinstance(candidate.get(field), str) or not candidate[field].strip()
        for field in required
    ):
        raise ValueError("Reviewed candidate is missing required source metadata")
    if not allow_unverified and any(
        not isinstance(candidate.get(field), str) or not candidate[field].strip()
        for field in ("language", "document_type")
    ):
        raise ValueError("Reviewed candidate is missing required source metadata")
    publisher = candidate["publisher"].strip()
    if publisher not in trusted_publishers:
        raise ValueError("Publisher is not in the exact RAG_TRUSTED_PUBLISHERS allowlist")
    url = candidate["url"].strip()
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or _normalized_host(parsed.hostname) not in trusted_domains
        or parsed.port not in (None, 443)
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("Reviewed document URL is outside the trusted HTTPS host allowlist")
    expected_source_id = "discovery-" + hashlib.sha256(url.encode()).hexdigest()[:24]
    if candidate["source_id"].strip() != expected_source_id:
        raise ValueError("source_id must be the URL-derived ID from the discovery manifest")
    region = candidate.get("regional_applicability")
    if allow_unverified:
        region = (
            "Tamil Nadu guidance; applicability outside Tamil Nadu is unverified"
            if publisher == "Tamil Nadu Agricultural University"
            else "Unknown"
        )
    elif not isinstance(region, str) or not region.strip() or region.casefold() == "unverified":
        raise ValueError("Regional applicability must be verified before approval")
    if (
        not allow_unverified
        and candidate.get("pesticide_review_required") is True
        and candidate.get("pesticide_validity_reviewed") is not True
    ):
        raise ValueError(
            "Pesticide-related guidance requires current validity verification before approval"
        )
    topics = candidate.get("matched_topics")
    if (
        not isinstance(topics, list)
        or not topics
        or any(not isinstance(item, str) for item in topics)
    ):
        raise ValueError("Reviewed candidate must retain its discovered topic labels")
    publication_date = candidate.get("publication_date")
    if publication_date is not None and not isinstance(publication_date, str):
        raise ValueError("publication_date must be a string or null")
    language = candidate.get("language")
    document_type = candidate.get("document_type")
    if allow_unverified:
        language = language.strip() if isinstance(language, str) and language.strip() else "Unknown"
        document_type = (
            document_type.strip()
            if isinstance(document_type, str) and document_type.strip()
            else "unknown"
        )
    return SourceMetadata(
        source_id=candidate["source_id"].strip(),
        title=candidate["title"].strip(),
        publisher=publisher,
        source_uri=url,
        publication_date=publication_date,
        language=language.strip(),
        document_type=document_type.strip(),
        trusted=True,
        extra={
            "regional_applicability": region.strip(),
            "topics": topics,
            "discovery_content_sha256": candidate.get("content_sha256"),
            "source_verification_status": (
                "unverified" if allow_unverified else "verified"
            ),
            "pesticide_review_required": (
                candidate.get("pesticide_review_required") is True
            ),
        },
    )


def _normalized_host(host: str) -> str:
    try:
        return host.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError as error:
        raise ValueError("Trusted document host is invalid") from error


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and all(character in "0123456789abcdef" for character in value)

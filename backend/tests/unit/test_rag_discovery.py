import hashlib
import json
from io import BytesIO

import httpx
import pytest
from pypdf import PdfWriter

from app.rag.crop_knowledge_cli import _selected_pages
from app.rag.discovery import discover_documents
from app.rag.discovery_ingestion import ingest_reviewed_manifest
from app.rag.embeddings import HashEmbeddingProvider
from app.rag.repository import InMemoryChunkRepository
from app.rag.retrieval import RetrievalService


def _pdf(text: str, title: str = "Sugarcane irrigation practices", page_count: int = 1) -> bytes:
    writer = PdfWriter()
    page = writer.add_blank_page(width=400, height=400)
    for _ in range(page_count - 1):
        writer.add_blank_page(width=400, height=400)
    writer.add_metadata({"/Title": title})
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    font = writer._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 12 Tf 72 240 Td ({text}) Tj ET".encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    content = BytesIO()
    writer.write(content)
    return content.getvalue()


def _client(responses: dict[str, tuple[str, bytes]]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        content_type, body = responses[str(request.url)]
        return httpx.Response(200, headers={"content-type": content_type}, content=body)

    return httpx.Client(transport=httpx.MockTransport(handler))


def _discover(
    index: bytes,
    documents: dict[str, bytes],
    *,
    max_bytes: int = 5 * 1024 * 1024,
    root: str = "https://docs.example/",
):
    host = root.split("/")[2]
    responses = {root: ("text/html", index)}
    responses.update(
        {
            root + name: (
                "text/html" if name.endswith((".html", ".htm", ".xhtml")) else "application/pdf",
                content,
            )
            for name, content in documents.items()
        }
    )
    return discover_documents(
        [root],
        [host],
        max_documents=10,
        max_document_bytes=max_bytes,
        http_client=_client(responses),
        resolver=lambda _host, _port: ["8.8.8.8"],
    )


def test_discovery_validates_and_records_authoritative_candidate_metadata() -> None:
    content = _pdf("Sugarcane irrigation and soil management practices for farmers.")
    report = _discover(
        b'<html><a href="/sugarcane.pdf">Sugarcane guide</a></html>',
        {"sugarcane.pdf": content},
    )

    assert len(report.documents) == 1
    candidate = report.documents[0]
    assert candidate.title == "Sugarcane irrigation practices"
    assert candidate.publisher is None
    assert candidate.publisher_hint == "docs.example"
    assert candidate.regional_applicability == "Unverified"
    assert candidate.page_count == 1
    assert candidate.content_bytes == len(content)
    assert candidate.content_sha256 == hashlib.sha256(content).hexdigest()
    assert candidate.approved is False
    assert "irrigation" in candidate.matched_topics
    assert candidate.pesticide_review_required is False


def test_discovery_extracts_html_title_and_published_date() -> None:
    html = (
        b"<html><head><title>Sugarcane soil guidance</title>"
        b'<meta name="citation_publication_date" content="2024-06"></head>'
        b"<body>Sugarcane soil and irrigation practices.</body></html>"
    )
    report = _discover(
        b'<html><a href="/sugarcane.html">Sugarcane soil guide</a></html>',
        {"sugarcane.html": html},
    )

    assert len(report.documents) == 1
    assert report.documents[0].title == "Sugarcane soil guidance"
    assert report.documents[0].publication_date == "2024-06"
    assert report.documents[0].page_count is None


def test_discovery_assigns_publisher_for_an_exact_institutional_host() -> None:
    report = _discover(
        b'<html><a href="/sugarcane.pdf">Sugarcane irrigation</a></html>',
        {"sugarcane.pdf": _pdf("Sugarcane irrigation and soil management practices.")},
        root="https://vsisugar.com/",
    )

    assert report.documents[0].publisher == "Vasantdada Sugar Institute"
    assert report.documents[0].regional_scope_hint.startswith("Maharashtra institution")


def test_discovery_uses_document_filename_when_pdf_title_is_generic() -> None:
    report = _discover(
        b'<html><a href="/sugarcane-guide.pdf">Sugarcane irrigation</a></html>',
        {
            "sugarcane-guide.pdf": _pdf(
                "Sugarcane irrigation and soil management practices.",
                title="View PDF",
            )
        },
    )

    assert report.documents[0].title == "sugarcane guide"


def test_discovery_balances_candidate_sampling_across_trusted_hosts() -> None:
    mpkv_index = "https://mpkv.ac.in/"
    vsi_index = "https://vsisugar.com/"
    mpkv_links = "".join(
        f'<a href="/sugarcane-{index}.pdf">Sugarcane irrigation {index}</a>' for index in range(6)
    )
    vsi_link = '<a href="/sugarcane.pdf">Sugarcane irrigation</a>'
    content = _pdf("Sugarcane irrigation and soil management practices.")
    responses = {
        mpkv_index: ("text/html", mpkv_links.encode()),
        vsi_index: ("text/html", vsi_link.encode()),
        "https://vsisugar.com/sugarcane.pdf": ("application/pdf", content),
    }
    responses.update(
        {
            f"https://mpkv.ac.in/sugarcane-{index}.pdf": ("application/pdf", content)
            for index in range(6)
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        content_type, body = responses[str(request.url)]
        return httpx.Response(200, headers={"content-type": content_type}, content=body)

    report = discover_documents(
        [mpkv_index, vsi_index],
        ["mpkv.ac.in", "vsisugar.com"],
        max_documents=1,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        resolver=lambda _host, _port: ["8.8.8.8"],
    )

    assert len(report.documents) == 1
    assert report.documents[0].publisher == "Vasantdada Sugar Institute"


def test_discovery_flags_chemical_guidance_and_supports_marathi_sugarcane() -> None:
    html = (
        "<html><title>ऊस पीक संरक्षण</title><body>ऊस सिंचन आणि कीटकनाशक फवारणी.</body></html>"
    ).encode()
    report = _discover(
        '<html><a href="/sugarcane.html">ऊस सिंचन मार्गदर्शन</a></html>'.encode(),
        {"sugarcane.html": html},
    )

    assert len(report.documents) == 1
    assert report.documents[0].pesticide_review_required is True
    assert report.documents[0].pesticide_validity_reviewed is False
    assert "सिंचन" in report.documents[0].matched_topics


def test_discovery_flags_fungicide_active_ingredients() -> None:
    report = _discover(
        b'<html><a href="/sugarcane-rust.pdf">Sugarcane rust disease</a></html>',
        {
            "sugarcane-rust.pdf": _pdf(
                "Sugarcane rust management: foliar application of Propineb or Mancozeb."
            )
        },
    )

    assert len(report.documents) == 1
    assert report.documents[0].pesticide_review_required is True


def test_selected_pages_extract_only_the_reviewed_crop_section() -> None:
    content = _pdf("Soybean recommendations. OTHER CROPS Cotton recommendations.")
    pages, skipped = _selected_pages(
        content,
        "application/pdf",
        {
            "pages": [1],
            "page_sections": {
                "1": {"start_marker": "Soybean", "end_marker": "OTHER CROPS"}
            },
        },
    )

    assert pages == [(1, "Soybean recommendations.")]
    assert skipped == []


def test_discovery_skips_irrelevant_and_deduplicates_content() -> None:
    duplicate = _pdf("Sugarcane disease and pest management guidance.")
    irrelevant = _pdf("A general transport planning document.", "Transport")
    report = _discover(
        b'<html><a href="/sugarcane-a.pdf">Sugarcane disease guide</a>'
        b'<a href="/sugarcane-b.pdf">Sugarcane pest guide</a>'
        b'<a href="/other.pdf">Sugarcane irrigation</a></html>',
        {
            "sugarcane-a.pdf": duplicate,
            "sugarcane-b.pdf": duplicate,
            "other.pdf": irrelevant,
        },
    )

    assert len(report.documents) == 1
    assert report.duplicate_count == 1


def test_discovery_rejects_oversized_and_corrupted_documents() -> None:
    too_large = b"%PDF-" + b"x" * 100
    report = _discover(
        b'<html><a href="/broken.pdf">Sugarcane irrigation</a></html>',
        {"broken.pdf": b"not a PDF"},
    )
    assert report.documents == []
    assert report.errors[0]["url"] == "https://docs.example/broken.pdf"

    sized_report = _discover(
        b'<a href="/large.pdf">Sugarcane irrigation</a>',
        {"large.pdf": too_large},
        max_bytes=80,
    )
    assert sized_report.documents == []
    assert sized_report.errors[0]["error"]


def test_discovery_excludes_long_pdfs_from_short_document_candidates() -> None:
    long_pdf = _pdf(
        "Sugarcane irrigation and soil management practices.",
        page_count=11,
    )
    report = _discover(
        b'<html><a href="/sugarcane-guide.pdf">Sugarcane guide</a></html>',
        {"sugarcane-guide.pdf": long_pdf},
    )

    assert report.documents == []


def test_reviewed_ingestion_is_resumable_and_preserves_citations(tmp_path) -> None:
    url = "https://docs.example/sugarcane.pdf"
    content = _pdf("Sugarcane irrigation, soil and water management practices.")
    discovered = _discover(
        b'<html><a href="/sugarcane.pdf">Sugarcane practices</a></html>',
        {"sugarcane.pdf": content},
    )
    candidate = discovered.documents[0].__dict__.copy()
    candidate.update(
        {
            "title": "Reviewed sugarcane guide",
            "publisher": "Approved Agriculture University",
            "language": "en",
            "document_type": "irrigation",
            "regional_applicability": "Maharashtra",
            "approved": True,
            "metadata_verified": True,
        }
    )
    manifest_path = tmp_path / "candidates.json"
    manifest_path.write_text(json.dumps({"documents": [candidate]}), encoding="utf-8")
    state_path = tmp_path / "state.sqlite3"
    repository = InMemoryChunkRepository()

    first_client = _client({url: ("application/pdf", content)})
    first = ingest_reviewed_manifest(
        manifest_path,
        state_path,
        repository,
        ["Approved Agriculture University"],
        ["docs.example"],
        5 * 1024 * 1024,
        "",
        "unused-test-model",
        64,
        http_client=first_client,
        resolver=lambda _host, _port: ["8.8.8.8"],
        embedding_provider=HashEmbeddingProvider(),
    )

    assert first["processed"] == first["ingested"] == 1
    assert first["results"][0]["status"] == "ingested"
    assert len(repository.chunks) == 1
    assert repository.chunks[0].metadata.title == "Reviewed sugarcane guide"
    assert repository.chunks[0].metadata.source_uri == url
    assert repository.chunks[0].metadata.extra["regional_applicability"] == "Maharashtra"
    assert (
        repository.chunks[0].metadata.extra["content_sha256"] == hashlib.sha256(content).hexdigest()
    )

    resumed = ingest_reviewed_manifest(
        manifest_path,
        state_path,
        repository,
        ["Approved Agriculture University"],
        ["docs.example"],
        5 * 1024 * 1024,
        "",
        "unused-test-model",
        64,
        http_client=httpx.Client(
            transport=httpx.MockTransport(
                lambda _request: pytest.fail("completed sources should not be downloaded again")
            )
        ),
        resolver=lambda _host, _port: ["8.8.8.8"],
        embedding_provider=HashEmbeddingProvider(),
    )

    assert resumed["ingested"] == 0
    assert resumed["results"][0]["status"] == "skipped_duplicate"
    assert len(repository.chunks) == 1


def test_explicit_unverified_ingestion_excludes_unreviewed_pesticide_source(tmp_path) -> None:
    url = "https://vsisugar.com/sugarcane-rust.pdf"
    content = _pdf("Sugarcane rust disease management includes Mancozeb treatment.")
    discovered = _discover(
        b'<html><a href="/sugarcane-rust.pdf">Brown Rust</a></html>',
        {"sugarcane-rust.pdf": content},
        root="https://vsisugar.com/",
    )
    candidate = discovered.documents[0].__dict__.copy()
    candidate["title"] = "Brown Rust"
    manifest = tmp_path / "candidates.json"
    manifest.write_text(json.dumps({"documents": [candidate]}), encoding="utf-8")
    repository = InMemoryChunkRepository()

    result = ingest_reviewed_manifest(
        manifest,
        tmp_path / "state.sqlite3",
        repository,
        ["Vasantdada Sugar Institute"],
        ["vsisugar.com"],
        5 * 1024 * 1024,
        "",
        "unused-test-model",
        64,
        allow_unverified_candidates=True,
        http_client=_client({url: ("application/pdf", content)}),
        resolver=lambda _host, _port: ["8.8.8.8"],
        embedding_provider=HashEmbeddingProvider(),
    )

    assert result["ingested"] == 1
    assert repository.chunks
    metadata = repository.chunks[0].metadata
    assert metadata.title == "Brown Rust"
    assert metadata.publisher == "Vasantdada Sugar Institute"
    assert metadata.source_uri == url
    assert metadata.publication_date is None
    assert metadata.extra["regional_applicability"] == "Unknown"
    assert metadata.extra["source_verification_status"] == "unverified"
    assert metadata.extra["content_sha256"] == hashlib.sha256(content).hexdigest()
    assert repository.search_text("sugarcane rust disease", 5) == []
    assert RetrievalService(repository, HashEmbeddingProvider()).retrieve("sugarcane rust") == []


def test_unverified_tnau_ingestion_is_labeled_tamil_nadu(tmp_path) -> None:
    url = "https://agritech.tnau.ac.in/sugarcane.html"
    content = b"<html><body>Sugarcane irrigation and soil guidance.</body></html>"
    discovered = _discover(
        b'<html><a href="/sugarcane.html">Sugarcane irrigation</a></html>',
        {"sugarcane.html": content},
        root="https://agritech.tnau.ac.in/",
    )
    candidate = discovered.documents[0].__dict__.copy()
    manifest = tmp_path / "candidates.json"
    manifest.write_text(json.dumps({"documents": [candidate]}), encoding="utf-8")
    repository = InMemoryChunkRepository()

    result = ingest_reviewed_manifest(
        manifest,
        tmp_path / "state.sqlite3",
        repository,
        ["Tamil Nadu Agricultural University"],
        ["agritech.tnau.ac.in"],
        5 * 1024 * 1024,
        "",
        "unused-test-model",
        64,
        allow_unverified_candidates=True,
        http_client=_client({url: ("text/html", content)}),
        resolver=lambda _host, _port: ["8.8.8.8"],
        embedding_provider=HashEmbeddingProvider(),
    )

    assert result["ingested"] == 1
    metadata = repository.chunks[0].metadata
    assert metadata.publisher == "Tamil Nadu Agricultural University"
    assert metadata.extra["regional_applicability"] == (
        "Tamil Nadu guidance; applicability outside Tamil Nadu is unverified"
    )


def test_review_gate_rejects_unverified_and_untrusted_metadata(tmp_path) -> None:
    candidate = {
        "source_id": "discovery-"
        + hashlib.sha256(b"https://docs.example/guide.pdf").hexdigest()[:24],
        "url": "https://docs.example/guide.pdf",
        "content_sha256": "a" * 64,
        "title": "Sugarcane guide",
        "publisher": "Unapproved Publisher",
        "language": "en",
        "document_type": "guidance",
        "regional_applicability": "Unverified",
        "matched_topics": ["irrigation"],
        "approved": True,
        "metadata_verified": False,
    }
    manifest = tmp_path / "candidates.json"
    manifest.write_text(json.dumps({"documents": [candidate]}), encoding="utf-8")

    result = ingest_reviewed_manifest(
        manifest,
        tmp_path / "state.sqlite3",
        InMemoryChunkRepository(),
        ["Approved Publisher"],
        ["docs.example"],
        1024,
        "",
        "unused-test-model",
        64,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda _request: pytest.fail("review gate is local"))
        ),
        embedding_provider=HashEmbeddingProvider(),
    )

    assert result["results"][0]["status"] == "rejected"
    assert "metadata_verified=true" in result["results"][0]["error"]


def test_review_gate_rejects_pesticide_advice_without_current_validity_check(tmp_path) -> None:
    candidate = {
        "source_id": "discovery-"
        + hashlib.sha256(b"https://docs.example/guide.pdf").hexdigest()[:24],
        "url": "https://docs.example/guide.pdf",
        "content_sha256": "a" * 64,
        "title": "Sugarcane pest guide",
        "publisher": "Approved Publisher",
        "language": "en",
        "document_type": "pest-management",
        "regional_applicability": "India",
        "matched_topics": ["pest"],
        "pesticide_review_required": True,
        "pesticide_validity_reviewed": False,
        "approved": True,
        "metadata_verified": True,
    }
    manifest = tmp_path / "candidates.json"
    manifest.write_text(json.dumps({"documents": [candidate]}), encoding="utf-8")

    result = ingest_reviewed_manifest(
        manifest,
        tmp_path / "state.sqlite3",
        InMemoryChunkRepository(),
        ["Approved Publisher"],
        ["docs.example"],
        1024,
        "",
        "unused-test-model",
        64,
        http_client=httpx.Client(
            transport=httpx.MockTransport(lambda _request: pytest.fail("review gate is local"))
        ),
        embedding_provider=HashEmbeddingProvider(),
    )

    assert result["results"][0]["status"] == "rejected"
    assert "current validity verification" in result["results"][0]["error"]


def test_ingestion_deduplicates_same_content_across_distinct_urls(tmp_path) -> None:
    content = _pdf("Sugarcane disease and pest management guidance.")
    discovered = _discover(
        b'<html><a href="/first.pdf">Sugarcane disease guide</a></html>',
        {"first.pdf": content},
    )
    first = discovered.documents[0].__dict__.copy()
    first.update(
        {
            "publisher": "Approved Agriculture University",
            "language": "en",
            "document_type": "pest-management",
            "regional_applicability": "India",
            "approved": True,
            "metadata_verified": True,
        }
    )
    second = {
        **first,
        "source_id": "discovery-"
        + hashlib.sha256(b"https://docs.example/second.pdf").hexdigest()[:24],
        "url": "https://docs.example/second.pdf",
    }
    manifest = tmp_path / "candidates.json"
    manifest.write_text(json.dumps({"documents": [first, second]}), encoding="utf-8")

    result = ingest_reviewed_manifest(
        manifest,
        tmp_path / "state.sqlite3",
        InMemoryChunkRepository(),
        ["Approved Agriculture University"],
        ["docs.example"],
        5 * 1024 * 1024,
        "",
        "unused-test-model",
        64,
        http_client=_client(
            {
                "https://docs.example/first.pdf": ("application/pdf", content),
                "https://docs.example/second.pdf": ("application/pdf", content),
            }
        ),
        resolver=lambda _host, _port: ["8.8.8.8"],
        embedding_provider=HashEmbeddingProvider(),
    )

    assert [item["status"] for item in result["results"]] == [
        "ingested",
        "skipped_duplicate",
    ]
    assert result["ingested"] == 1


def test_ingestion_rejects_document_changed_since_review(tmp_path) -> None:
    reviewed = _pdf("Sugarcane irrigation practices.")
    changed = _pdf("Sugarcane irrigation practices, updated.")
    discovered = _discover(
        b'<html><a href="/sugarcane.pdf">Sugarcane irrigation guide</a></html>',
        {"sugarcane.pdf": reviewed},
    )
    candidate = discovered.documents[0].__dict__.copy()
    candidate.update(
        {
            "publisher": "Approved Agriculture University",
            "language": "en",
            "document_type": "irrigation",
            "regional_applicability": "India",
            "approved": True,
            "metadata_verified": True,
        }
    )
    manifest = tmp_path / "candidates.json"
    manifest.write_text(json.dumps({"documents": [candidate]}), encoding="utf-8")
    state_path = tmp_path / "state.sqlite3"

    result = ingest_reviewed_manifest(
        manifest,
        state_path,
        InMemoryChunkRepository(),
        ["Approved Agriculture University"],
        ["docs.example"],
        5 * 1024 * 1024,
        "",
        "unused-test-model",
        64,
        http_client=_client({"https://docs.example/sugarcane.pdf": ("application/pdf", changed)}),
        resolver=lambda _host, _port: ["8.8.8.8"],
        embedding_provider=HashEmbeddingProvider(),
    )

    assert result["results"][0]["status"] == "failed"
    assert "content changed after discovery" in result["results"][0]["error"]


def test_rediscovered_changed_content_replaces_same_source_chunks(tmp_path) -> None:
    original = _pdf("Sugarcane irrigation practices.")
    updated = _pdf("Updated sugarcane irrigation practices.")
    discovered = _discover(
        b'<html><a href="/sugarcane.pdf">Sugarcane irrigation guide</a></html>',
        {"sugarcane.pdf": original},
    )
    candidate = discovered.documents[0].__dict__.copy()
    candidate.update(
        {
            "publisher": "Approved Agriculture University",
            "language": "en",
            "document_type": "irrigation",
            "regional_applicability": "India",
            "approved": True,
            "metadata_verified": True,
        }
    )
    manifest = tmp_path / "candidates.json"
    manifest.write_text(json.dumps({"documents": [candidate]}), encoding="utf-8")
    state_path = tmp_path / "state.sqlite3"
    repository = InMemoryChunkRepository()
    common = {
        "trusted_publishers": ["Approved Agriculture University"],
        "trusted_domains": ["docs.example"],
        "max_download_bytes": 5 * 1024 * 1024,
        "embedding_api_key": "",
        "embedding_model": "unused-test-model",
        "embedding_dimension": 64,
        "resolver": lambda _host, _port: ["8.8.8.8"],
        "embedding_provider": HashEmbeddingProvider(),
    }

    ingest_reviewed_manifest(
        manifest,
        state_path,
        repository,
        http_client=_client({"https://docs.example/sugarcane.pdf": ("application/pdf", original)}),
        **common,
    )
    refreshed = _discover(
        b'<html><a href="/sugarcane.pdf">Sugarcane irrigation guide</a></html>',
        {"sugarcane.pdf": updated},
    ).documents[0]
    candidate["content_sha256"] = refreshed.content_sha256
    candidate["content_bytes"] = refreshed.content_bytes
    manifest.write_text(json.dumps({"documents": [candidate]}), encoding="utf-8")

    result = ingest_reviewed_manifest(
        manifest,
        state_path,
        repository,
        http_client=_client({"https://docs.example/sugarcane.pdf": ("application/pdf", updated)}),
        **common,
    )

    assert result["results"][0]["status"] == "ingested"
    assert len(repository.chunks) == 1
    assert "Updated sugarcane" in repository.chunks[0].text

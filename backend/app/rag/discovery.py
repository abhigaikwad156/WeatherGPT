"""Reviewable discovery of short agricultural documents on trusted source sites."""

import hashlib
import re
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from html.parser import HTMLParser
from io import BytesIO
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from pypdf import PdfReader

from app.rag.extract import extract_text
from app.rag.web import fetch_web_document

_CROP_TERMS = ("sugarcane", "sugar cane", "ऊस")
_TOPIC_TERMS = (
    "cultivation",
    "irrigation",
    "soil",
    "pest",
    "disease",
    "weather",
    "rainfall",
    "advisory",
    "drought",
    "water",
    "fertilizer",
    "fertiliser",
    "nutrient",
    "management",
    "practice",
    "ratoon",
    "plant protection",
    "ऊस",
    "सिंचन",
    "पाणी",
    "माती",
    "कीड",
    "रोग",
    "हवामान",
    "पाऊस",
    "सल्ला",
)
_DOCUMENT_SUFFIXES = {".pdf", ".html", ".htm", ".xhtml"}
_DATE_META_NAMES = {
    "date",
    "dc.date",
    "dcterms.date",
    "citation_publication_date",
    "datepublished",
}
_PUBLISHERS = {
    "vsisugar.com": "Vasantdada Sugar Institute",
    "mpkv.ac.in": "Mahatma Phule Krishi Vidyapeeth",
    "sugarcane.res.in": "ICAR-Sugarcane Breeding Institute",
    "databases.nbair.res.in": "ICAR-National Bureau of Agricultural Insect Resources",
    "imdagrimet.gov.in": "India Meteorological Department",
    "mausam.imd.gov.in": "India Meteorological Department",
    "krishi.maharashtra.gov.in": "Maharashtra Agriculture Department",
    "agritech.tnau.ac.in": "Tamil Nadu Agricultural University",
    "www.agritech.tnau.ac.in": "Tamil Nadu Agricultural University",
}
_PESTICIDE_TERMS = (
    "pesticide",
    "insecticide",
    "fungicide",
    "herbicide",
    "chemical control",
    "chemical treatment",
    "spray",
    "spraying",
    "carbendazim",
    "malathion",
    "monocrotophos",
    "chlorpyrifos",
    "imidacloprid",
    "acephate",
    "endosulfan",
    "propineb",
    "mancozeb",
    "copper oxychloride",
    "copper oxycholoride",
    "rodenticide",
    "poison",
    "bait",
    "कीटकनाशक",
    "बुरशीनाशक",
    "तणनाशक",
    "फवारणी",
    "रासायनिक नियंत्रण",
)
_HOST_PRIORITY = (
    "vsisugar.com",
    "mpkv.ac.in",
    "krishi.maharashtra.gov.in",
    "imdagrimet.gov.in",
    "mausam.imd.gov.in",
    "sugarcane.res.in",
    "databases.nbair.res.in",
    "agritech.tnau.ac.in",
    "www.agritech.tnau.ac.in",
)


@dataclass(frozen=True)
class DiscoveredDocument:
    source_id: str
    url: str
    title: str
    publisher: str | None
    publisher_hint: str
    publication_date: str | None
    language: str | None
    document_type: str | None
    regional_applicability: str
    regional_scope_hint: str
    matched_topics: list[str]
    pesticide_review_required: bool
    pesticide_validity_reviewed: bool
    mime_type: str
    content_bytes: int
    content_sha256: str
    page_count: int | None
    approved: bool = False
    metadata_verified: bool = False


@dataclass(frozen=True)
class DiscoveryReport:
    documents: list[DiscoveredDocument]
    errors: list[dict[str, str]]
    duplicate_count: int


class _IndexParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self.title_parts: list[str] = []
        self.meta: dict[str, str] = {}
        self._active_link: tuple[str, list[str]] | None = None
        self._in_title = False
        self._in_heading = False
        self.heading_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {key.lower(): value for key, value in attrs if value is not None}
        if tag.lower() == "a" and attributes.get("href"):
            self._active_link = (attributes["href"], [])
        elif tag.lower() == "title":
            self._in_title = True
        elif tag.lower() == "h1":
            self._in_heading = True
        elif tag.lower() == "meta":
            name = attributes.get("name", attributes.get("property", "")).casefold()
            value = attributes.get("content")
            if name in _DATE_META_NAMES and value:
                self.meta.setdefault("publication_date", value.strip())

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._active_link:
            href, text = self._active_link
            self.links.append((href, " ".join(" ".join(text).split())))
            self._active_link = None
        elif tag.lower() == "title":
            self._in_title = False
        elif tag.lower() == "h1":
            self._in_heading = False

    def handle_data(self, data: str) -> None:
        if self._active_link:
            self._active_link[1].append(data)
        if self._in_title:
            self.title_parts.append(data)
        if self._in_heading:
            self.heading_parts.append(data)


def discover_documents(
    index_urls: Iterable[str],
    trusted_domains: Iterable[str],
    *,
    max_documents: int = 10,
    max_document_bytes: int = 5 * 1024 * 1024,
    max_index_pages: int = 10,
    http_client: httpx.Client | None = None,
    resolver: Callable[[str, int], Iterable[str]] | None = None,
) -> DiscoveryReport:
    """Inspect configured institutional index pages; discovery never trusts or ingests."""
    if max_documents <= 0 or max_document_bytes <= 0 or max_index_pages <= 0:
        raise ValueError("discovery limits must be positive")

    domains = {_normalized_host(domain) for domain in trusted_domains}
    client = http_client or httpx.Client(
        timeout=httpx.Timeout(20, connect=5), follow_redirects=False, trust_env=False
    )
    candidate_buckets: dict[str, list[tuple[str, str]]] = {}
    errors: list[dict[str, str]] = []
    documents: list[DiscoveredDocument] = []
    seen_hashes: set[str] = set()
    seen_candidate_urls: set[str] = set()
    try:
        for index_url in list(index_urls)[:max_index_pages]:
            try:
                index = fetch_web_document(
                    index_url,
                    domains,
                    max_document_bytes,
                    client=client,
                    resolver=resolver,
                )
                if index.mime_type not in {"text/html", "application/xhtml+xml"}:
                    raise ValueError("Discovery index must be an HTML page")
                parser = _IndexParser()
                parser.feed(index.content.decode("utf-8"))
                if _is_reviewable_index(index_url) and index_url not in seen_candidate_urls:
                    seen_candidate_urls.add(index_url)
                    candidate_buckets.setdefault(urlsplit(index_url).hostname or "", []).append(
                        (index_url, " ".join(parser.heading_parts or parser.title_parts).strip())
                    )
                for href, link_title in parser.links:
                    url = urljoin(index_url, href.replace("\\", "/"))
                    parsed = urlsplit(url)
                    host = parsed.hostname
                    suffix = parsed.path.rsplit("/", 1)[-1]
                    extension = "." + suffix.rsplit(".", 1)[-1].lower() if "." in suffix else ""
                    if (
                        parsed.scheme != "https"
                        or not host
                        or parsed.fragment
                        or _normalized_host(host) not in domains
                        or extension not in _DOCUMENT_SUFFIXES
                        or not _is_candidate_link(
                            link_title or suffix, url, index_url, extension
                        )
                    ):
                        continue
                    if url not in seen_candidate_urls:
                        seen_candidate_urls.add(url)
                        candidate_buckets.setdefault(host, []).append((url, link_title or suffix))
            except (httpx.HTTPError, OSError, ValueError, UnicodeError) as error:
                errors.append({"url": index_url, "error": str(error)})

        duplicates = 0
        host_order = sorted(
            candidate_buckets,
            key=lambda host: (
                _HOST_PRIORITY.index(host) if host in _HOST_PRIORITY else len(_HOST_PRIORITY),
                host,
            ),
        )
        candidates: list[tuple[str, str]] = []
        for index in range(max((len(items) for items in candidate_buckets.values()), default=0)):
            for host in host_order:
                if index < len(candidate_buckets[host]):
                    candidates.append(candidate_buckets[host][index])
        for url, link_title in candidates[: max_documents * 5]:
            try:
                fetched = fetch_web_document(
                    url,
                    domains,
                    max_document_bytes,
                    client=client,
                    resolver=resolver,
                )
                text = extract_text(fetched.content, fetched.mime_type)
                topics = _matched_topics(text)
                if not any(term in text.casefold() for term in _CROP_TERMS) or not topics:
                    continue
                digest = hashlib.sha256(fetched.content).hexdigest()
                if digest in seen_hashes:
                    duplicates += 1
                    continue
                seen_hashes.add(digest)
                title, publication_date, page_count = _document_details(
                    fetched.content, fetched.mime_type, link_title, url
                )
                if page_count is not None and page_count > 10:
                    continue
                hostname = urlsplit(url).hostname or ""
                publisher = _PUBLISHERS.get(hostname)
                source_id = "discovery-" + hashlib.sha256(url.encode()).hexdigest()[:24]
                documents.append(
                    DiscoveredDocument(
                        source_id=source_id,
                        url=url,
                        title=title,
                        publisher=publisher,
                        publisher_hint=hostname,
                        publication_date=publication_date,
                        language=None,
                        document_type=None,
                        regional_applicability="Unverified",
                        regional_scope_hint=_regional_scope_hint(publisher),
                        matched_topics=topics,
                        pesticide_review_required=_contains_pesticide_guidance(text),
                        pesticide_validity_reviewed=False,
                        mime_type=fetched.mime_type,
                        content_bytes=len(fetched.content),
                        content_sha256=digest,
                        page_count=page_count,
                    )
                )
            except (httpx.HTTPError, OSError, ValueError, UnicodeError) as error:
                errors.append({"url": url, "error": str(error)})
    finally:
        if http_client is None:
            client.close()

    documents.sort(
        key=lambda item: (
            item.page_count is None or item.page_count > 10,
            item.content_bytes,
        )
    )
    return DiscoveryReport(documents[:max_documents], errors, duplicates)


def manifest_document(document: DiscoveredDocument) -> dict[str, object]:
    return asdict(document)


def _document_details(
    content: bytes, mime_type: str, link_title: str, source_url: str
) -> tuple[str, str | None, int | None]:
    if mime_type == "application/pdf":
        reader = PdfReader(BytesIO(content), strict=False)
        metadata = reader.metadata
        title = str(metadata.title).strip() if metadata and metadata.title else ""
        if title.casefold() in {"view pdf", "download", "pdf"} or title.casefold().endswith(
            ".pdf"
        ):
            title = _filename_title(source_url)
        return title or link_title.strip(), _publication_date(link_title), len(reader.pages)

    parser = _IndexParser()
    parser.feed(content.decode("utf-8"))
    title = " ".join(" ".join(parser.heading_parts or parser.title_parts).split())
    if "ssi_technology_eng" in urlsplit(source_url).path.casefold():
        title = "Sustainable Sugarcane Initiative (SSI)"
    return (
        title or link_title.strip(),
        parser.meta.get("publication_date") or _publication_date(link_title),
        None,
    )


def _filename_title(url: str) -> str:
    filename = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    filename = re.sub(r"\.(?:pdf|xhtml|html|htm)$", "", filename, flags=re.IGNORECASE)
    return " ".join(re.sub(r"[_-]+", " ", filename).split()).strip()


def _matched_topics(text: str) -> list[str]:
    normalized = text.casefold()
    return [term for term in _TOPIC_TERMS if term in normalized]


def _is_candidate_link(text: str, url: str, index_url: str, extension: str) -> bool:
    normalized = text.casefold()
    parsed = urlsplit(url)
    index = urlsplit(index_url)
    has_crop = any(term in normalized for term in _CROP_TERMS) or any(
        term in parsed.path.casefold() for term in ("sugarcane", "sugar-cane", "sugar_cane")
    )
    if extension in {".pdf", ".html", ".htm", ".xhtml"}:
        if has_crop:
            return True
        if (
            index.hostname == "vsisugar.com"
            and "sugarcane" in index.path.casefold()
            and any(term in index.path.casefold() for term in ("disease", "pest"))
        ):
            return True
        if (
            index.hostname == "sugarcane.res.in"
            and index.query == "page_id=3318"
            and extension == ".pdf"
        ):
            return True
        return False
    return False


def _is_reviewable_index(url: str) -> bool:
    parsed = urlsplit(url)
    host = parsed.hostname
    path = parsed.path.rstrip("/").casefold()
    if host == "vsisugar.com":
        return path in {
            "/agronomy",
            "/soil_science",
            "/entomology",
            "/plant_pathology",
            "/research_development/sugarcane_diseases.php",
            "/entomology/entomology_sugarcane_pests.php",
        }
    if host == "mpkv.ac.in":
        return path == "/home/agroadd"
    if host == "databases.nbair.res.in":
        return path == "/sugarcane"
    return host == "agritech.tnau.ac.in" and path == "/ssi/ssi_technology_eng.html"


def _regional_scope_hint(publisher: str | None) -> str:
    if publisher in {
        "Vasantdada Sugar Institute",
        "Mahatma Phule Krishi Vidyapeeth",
        "Maharashtra Agriculture Department",
    }:
        return "Maharashtra institution; document applicability requires verification"
    if publisher == "Tamil Nadu Agricultural University":
        return "Tamil Nadu institution; document applicability requires verification"
    if publisher:
        return "National institution or service; document applicability requires verification"
    return "Publisher and regional scope require verification"


def _contains_pesticide_guidance(text: str) -> bool:
    normalized = text.casefold()
    return any(term in normalized for term in _PESTICIDE_TERMS)


def _publication_date(text: str) -> str | None:
    iso_date = re.search(
        r"\b(20\d{2})[-_/](0?[1-9]|1[0-2])(?:[-_/](0?[1-9]|[12]\d|3[01]))?\b",
        text,
    )
    if iso_date:
        year, month, day = iso_date.groups()
        return f"{year}-{int(month):02d}" + (f"-{int(day):02d}" if day else "")
    update_date = re.search(
        r"\b(?:updated?|published|publication)\s*(?:on|date)?\s*[:\-]?\s*"
        r"(\d{1,2})[./-](\d{1,2})[./-](20\d{2})\b",
        text,
        re.IGNORECASE,
    )
    if update_date:
        day, month, year = update_date.groups()
        return f"{year}-{int(month):02d}-{int(day):02d}"
    return None


def _normalized_host(host: str) -> str:
    try:
        return host.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError as error:
        raise ValueError("Trusted document host is invalid") from error

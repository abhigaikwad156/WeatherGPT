"""Conservative document text extraction; no network access."""

from html.parser import HTMLParser
from io import BytesIO

from pypdf import PdfReader
from pypdf.errors import PdfReadError


def _normalize_text(text: str) -> str:
    printable = "".join(
        character if character.isprintable() or character in "\t\n\r" else " " for character in text
    )
    return " ".join(printable.split())


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style", "noscript"}:
            self._ignored_depth += 1
        elif tag.lower() in {"br", "div", "h1", "h2", "h3", "h4", "li", "p", "tr"}:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "noscript"} and self._ignored_depth:
            self._ignored_depth -= 1
        elif tag.lower() in {
            "br",
            "div",
            "h1",
            "h2",
            "h3",
            "h4",
            "li",
            "p",
            "tr",
            "title",
        }:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth:
            self.parts.append(data)


class _SectionTextParser(HTMLParser):
    def __init__(self, anchors: set[str]) -> None:
        super().__init__()
        self.anchors = anchors
        self.active = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "a":
            attributes = {key.lower(): value for key, value in attrs if value is not None}
            anchor = (attributes.get("name") or attributes.get("id") or "").casefold()
            if anchor:
                self.active = anchor in self.anchors
        if self.active and tag.lower() in {
            "br",
            "div",
            "h1",
            "h2",
            "h3",
            "h4",
            "li",
            "p",
            "tr",
        }:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if self.active and tag.lower() in {"br", "div", "h1", "h2", "h3", "h4", "li", "p", "tr"}:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if self.active:
            self.parts.append(data)


def extract_html_sections(content: bytes, anchors: set[str]) -> list[tuple[int | None, str]]:
    if not anchors:
        raise ValueError("at least one HTML section anchor is required")
    parser = _SectionTextParser({anchor.casefold() for anchor in anchors})
    parser.feed(content.decode("utf-8"))
    text = _normalize_text("".join(parser.parts))
    if not text:
        raise ValueError("HTML document contains no text in the requested sections")
    return [(None, text)]


def extract_pages(content: bytes, mime_type: str) -> list[tuple[int | None, str]]:
    if mime_type == "text/plain":
        text = content.decode("utf-8")
        pages = [(None, text)]
    elif mime_type in {"text/html", "application/xhtml+xml"}:
        parser = _TextParser()
        parser.feed(content.decode("utf-8"))
        pages = [(None, "".join(parser.parts))]
    elif mime_type == "application/pdf":
        try:
            reader = PdfReader(BytesIO(content), strict=False)
            if reader.is_encrypted:
                raise ValueError("Encrypted PDFs are not supported")
            pages = [
                (page_number, page.extract_text() or "")
                for page_number, page in enumerate(reader.pages, start=1)
            ]
        except (PdfReadError, OSError) as error:
            raise ValueError("PDF is invalid or could not be read") from error
        if not any(text.strip() for _, text in pages):
            raise ValueError("PDF contains no extractable text; it may be empty or scanned")
    else:
        raise ValueError("Only UTF-8 plain text, HTML, and PDF documents are supported")
    normalized_pages = [
        (page_number, _normalize_text(text)) for page_number, text in pages if text.strip()
    ]
    normalized_pages = [(page_number, text) for page_number, text in normalized_pages if text]
    if not normalized_pages:
        raise ValueError("Document contains no extractable text")
    return normalized_pages


def extract_text(content: bytes, mime_type: str) -> str:
    return " ".join(text for _, text in extract_pages(content, mime_type))

"""Presentation-only formatting for persisted assistant replies."""

import re

_FENCED_CODE = re.compile(r"(^```.*?^```)", re.MULTILINE | re.DOTALL)
_STATUS_LINE = re.compile(
    r"^[ \t]*(?:(?:\*\*)?(?:status|decision)(?:\*\*)?[ \t]*:[ \t]*)?"
    r"(?:\*\*)?(READY|NEEDS_INPUT|INSUFFICIENT_EVIDENCE)(?:\*\*)?[ \t]*[.!]?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)


def format_assistant_markdown(content: str) -> str:
    """Normalize accidental Markdown escapes without touching fenced code.

    This function is intentionally presentation-only: it never changes claims,
    decisions, citations, or user-authored content.
    """

    parts = _FENCED_CODE.split(content)
    return "".join(
        part if index % 2 else _format_text_segment(part)
        for index, part in enumerate(parts)
    ).strip()


def _format_text_segment(text: str) -> str:
    text = re.sub(r"(?<!\\)\\([*#-])", r"\1", text)

    def status_line(match: re.Match[str]) -> str:
        return f"**Status:** {match.group(1).upper()}"

    return _STATUS_LINE.sub(status_line, text)

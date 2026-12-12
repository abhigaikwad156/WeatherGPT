from app.conversation.formatting import format_assistant_markdown


def test_assistant_markdown_unescapes_markers_and_normalizes_status() -> None:
    content = "\\# Farm plan\n\n\\- Check moisture\n\nneeds_input"

    assert format_assistant_markdown(content) == (
        "# Farm plan\n\n- Check moisture\n\n**Status:** NEEDS_INPUT"
    )


def test_assistant_markdown_preserves_fenced_code() -> None:
    content = "\\*Advice\\*\n\n```text\n\\*keep\\*\n\\- keep\n```"

    assert format_assistant_markdown(content) == "*Advice*\n\n```text\n\\*keep\\*\n\\- keep\n```"

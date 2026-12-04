"""Plain-text normalization for TTS / transcript."""

from me3.conversation.speech_text import strip_speech_markup


def test_strip_bold_and_italics():
    assert (
        strip_speech_markup(
            "AI 202 is **Principles of Machine Learning** (3 units)."
        )
        == "AI 202 is Principles of Machine Learning (3 units)."
    )
    assert strip_speech_markup("*wait*") == "wait"


def test_strip_unpaired_asterisks():
    assert "asterisk" not in strip_speech_markup("AI 102 is **Linear Algebra").lower()
    assert "**" not in strip_speech_markup("AI 102 is **Linear Algebra")
    assert "*" not in strip_speech_markup("hello * world")


def test_strip_code_links_bullets():
    assert strip_speech_markup("Use `AI 202` next.") == "Use AI 202 next."
    assert strip_speech_markup("See [docs](https://example.com).") == "See docs."
    assert strip_speech_markup("- First item") == "First item"

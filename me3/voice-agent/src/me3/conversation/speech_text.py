"""Normalize assistant text for TTS and the live transcript.

The system prompt already bans markdown, but models still emit ``**bold**`` and
similar. Piper would otherwise read “asterisk asterisk” aloud.
"""

from __future__ import annotations

import re

_MD_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_BOLD = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_MD_BOLD_UNDERSCORE = re.compile(r"__(.+?)__", re.DOTALL)
_MD_ITALIC = re.compile(r"(?<![\w*])\*(?!\*)(.+?)(?<!\*)\*(?![\w*])", re.DOTALL)
_MD_ITALIC_UNDERSCORE = re.compile(r"(?<!\w)_(?!_)(.+?)(?<!_)_(?!\w)", re.DOTALL)
_MD_CODE = re.compile(r"`([^`]+)`")
_MD_HEADING = re.compile(r"^#{1,6}\s*", re.MULTILINE)
_MD_BULLET = re.compile(r"^\s*[-*•]\s+", re.MULTILINE)
_MULTI_SPACE = re.compile(r"[ \t]{2,}")


def strip_speech_markup(text: str) -> str:
    """Remove common markdown so speech and UI stay plain prose."""
    t = (text or "").replace("\r\n", "\n")
    if not t:
        return ""
    t = _MD_LINK.sub(r"\1", t)
    t = _MD_BOLD.sub(r"\1", t)
    t = _MD_BOLD_UNDERSCORE.sub(r"\1", t)
    t = _MD_ITALIC.sub(r"\1", t)
    t = _MD_ITALIC_UNDERSCORE.sub(r"\1", t)
    t = _MD_CODE.sub(r"\1", t)
    t = _MD_HEADING.sub("", t)
    t = _MD_BULLET.sub("", t)
    # Unpaired leftovers from streaming or partial bold spans.
    t = t.replace("**", "").replace("__", "")
    t = t.replace("*", "")
    t = _MULTI_SPACE.sub(" ", t)
    return t.strip()

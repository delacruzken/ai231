"""Reject ASR ghost / filler commits that are not real user turns."""

from __future__ import annotations

import re

# High-confidence Kroko mishearings for course / curriculum talk.
_ASR_CORRECTIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bpre[-\s]?acquisitive\b", re.IGNORECASE), "prerequisite"),
    (re.compile(r"\bpre[-\s]?acquisition\b", re.IGNORECASE), "prerequisite"),
    # "courses in order" often lands as "horses in order" after "path".
    (re.compile(r"\b(?:the\s+)?horses\s+in\s+order\b", re.IGNORECASE), "the courses in order"),
    (re.compile(r"\bgive\s+me\s+the\s+horses\b", re.IGNORECASE), "give me the courses"),
]


def correct_asr_text(text: str) -> str:
    """Apply safe domain substitutions to an ASR partial/final."""
    t = (text or "").strip()
    if not t:
        return t
    out = t
    for pat, repl in _ASR_CORRECTIONS:
        out = pat.sub(repl, out)
    return out


# Lone tokens Kroko often invents from silence / room noise.
_ASR_GHOST = re.compile(
    r"^(?:"
    r"ok(?:ay)?|so|now|one|um+|uh+|ah+|oh|hmm+|mm+|mhm|"
    r"yes|yeah|yep|no|nope|right|well|and|the|a|an|to|for|"
    r"please|thanks?|thank\s+you|hey|hi|hello|"
    r"huh|what|sorry"
    r")[\s\.\!\,]*$",
    re.IGNORECASE,
)

# Short phrases that are real barge intents (keep these; reject other ≤2-word scraps).
_BARGE_OK_SHORT = re.compile(
    r"^(?:"
    r"stop|wait|cancel|quiet|enough|pause|"
    r"hold\s+on|hang\s+on|never\s*mind|shut\s+up|"
    r"one\s+sec(?:ond)?|give\s+me\s+a\s+(?:sec|second|minute)"
    r")[\s\.\!\,]*$",
    re.IGNORECASE,
)


def is_asr_ghost(text: str) -> bool:
    """True for stray one-word (or filler) transcripts that should not start a turn."""
    t = (text or "").strip()
    if not t:
        return True
    if _ASR_GHOST.match(t):
        return True
    # Extremely short non-question fragments with no substance.
    words = re.findall(r"[A-Za-z0-9']+", t)
    if len(words) == 1 and len(words[0]) <= 3 and not t.endswith("?"):
        return True
    return False


def is_weak_barge_interrupt(text: str) -> bool:
    """True for echo/noise scraps that must not cancel TTS (e.g. 'one moment', 'At it')."""
    t = (text or "").strip()
    if not t or is_asr_ghost(t):
        return True
    if _BARGE_OK_SHORT.match(t):
        return False
    words = re.findall(r"[A-Za-z0-9']+", t)
    # Real interrupts are usually a short command or a full thought / question.
    if t.endswith("?"):
        return False
    if len(words) < 3:
        return True
    return False

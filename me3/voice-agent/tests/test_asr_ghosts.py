"""ASR ghost / filler rejection."""

from __future__ import annotations

import time

from me3.conversation.asr_filters import (
    correct_asr_text,
    is_asr_ghost,
    is_weak_barge_interrupt,
)
from me3.conversation.turn_taker import TurnTaker, TurnTakerConfig


def test_correct_asr_prerequisite_and_courses():
    assert "prerequisite" in correct_asr_text(
        "What's the pre-acquisitive path from Principles of Machine Learning"
    ).lower()
    assert "courses" in correct_asr_text(
        "Give me the horses in order."
    ).lower()


def test_ghost_tokens():
    for t in ("so", "Now", "okay.", "Thank you", "one", "OK", "um"):
        assert is_asr_ghost(t), t
    for t in ("Who is the mayor?", "Set a timer for five minutes", "Thank you for the page"):
        assert not is_asr_ghost(t), t


def test_weak_barge_interrupt_rejects_echo_scraps():
    for t in ("one moment", "At it", "wait please", "so now"):
        assert is_weak_barge_interrupt(t), t
    for t in ("stop", "hold on", "What about the moisture content?", "Tell me the contribution for eighty bags"):
        assert not is_weak_barge_interrupt(t), t


def test_turn_taker_drops_ghost_instead_of_commit():
    tt = TurnTaker(TurnTakerConfig(silence_normal_ms=200, silence_incomplete_ms=400))
    tt.on_partial("so")
    now = time.monotonic()
    tt.last_speech_mono = now - 2.0
    assert tt.evaluate(now=now).action == "none"
    assert tt.partial_text == ""

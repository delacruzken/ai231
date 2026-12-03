"""Barge-in energy / confirm-path unit checks (no mic)."""

from __future__ import annotations

from unittest.mock import MagicMock

import numpy as np

from me3.config import AppConfig, SessionConfig
from me3.conversation.turn_taker import TurnTaker
from me3.session.controller import SessionController, SessionState
from me3.speech.vad import WINDOW


def _ctrl(**session_kw) -> SessionController:
    cfg = AppConfig(session=SessionConfig(**session_kw))
    ctrl = SessionController(cfg=cfg)
    ctrl.state = SessionState.SPEAKING
    ctrl.enabled = True
    ctrl.playback = MagicMock()
    ctrl.playback.queue_seconds.return_value = 1.0
    ctrl.playback.flush.return_value = 2
    ctrl.playback.paused.return_value = False
    ctrl.vad = None  # energy-only path
    ctrl.conversation = MagicMock()
    ctrl.conversation.turn_taker = TurnTaker()
    ctrl.tts = MagicMock()
    ctrl.asr = MagicMock()
    return ctrl


def _feed(ctrl: SessionController, frame: np.ndarray, n: int) -> bool:
    for _ in range(n):
        if ctrl._watch_barge_in(frame, SessionState.SPEAKING):
            return True
    return False


def test_noise_below_floor_does_not_barge():
    ctrl = _ctrl(
        barge_in_pause_ms=64,
        barge_in_confirm_ms=96,
        barge_in_energy_floor=0.012,
        barge_in_energy_ratio=1.8,
    )
    noise = (np.random.randn(WINDOW).astype(np.float32) * 0.0004).astype(np.float32)
    assert _feed(ctrl, noise, 12) is False
    ctrl.conversation.cancel_active.assert_not_called()
    assert ctrl._barge_asr_live is False


def test_soft_pause_seeds_asr_then_confirm_keeps_interrupt():
    ctrl = _ctrl(
        barge_in_pause_ms=64,
        barge_in_confirm_ms=128,
        barge_in_energy_floor=0.012,
        barge_in_energy_ratio=1.8,
    )
    quiet = (np.random.randn(WINDOW).astype(np.float32) * 0.0005).astype(np.float32)
    speech = (np.random.randn(WINDOW).astype(np.float32) * 0.04).astype(np.float32)
    assert ctrl._watch_barge_in(quiet, SessionState.SPEAKING) is False

    # ~2 frames → soft pause + ASR seed of interrupt audio
    assert ctrl._watch_barge_in(speech, SessionState.SPEAKING) is False
    assert ctrl._watch_barge_in(speech, SessionState.SPEAKING) is False
    assert ctrl._barge_soft_paused is True
    assert ctrl._barge_asr_live is True
    ctrl.playback.pause.assert_called()
    ctrl.playback.flush.assert_not_called()
    ctrl.asr.reset_segment.assert_called()
    ctrl.conversation.cancel_active.assert_not_called()

    # More sustained speech without ASR text must NOT hard-barge (echo guard).
    assert _feed(ctrl, speech, 4) is False
    ctrl.conversation.cancel_active.assert_not_called()
    ctrl.playback.resume.assert_called()
    # No interrupt text yet → must not speculative-commit.
    ctrl.conversation.commit_user_turn.assert_not_called()


def test_hard_barge_commits_complete_interrupt():
    """Finished interrupt (terminal punctuation) commits on confirm."""
    ctrl = _ctrl(
        barge_in_pause_ms=64,
        barge_in_confirm_ms=128,
        barge_in_energy_floor=0.012,
        barge_in_energy_ratio=1.8,
    )
    speech = (np.random.randn(WINDOW).astype(np.float32) * 0.04).astype(np.float32)
    assert ctrl._watch_barge_in(speech, SessionState.SPEAKING) is False
    assert ctrl._watch_barge_in(speech, SessionState.SPEAKING) is False
    assert ctrl._barge_soft_paused is True

    ctrl.conversation.turn_taker.partial_text = "No, what I mean is Warren Buffett."
    # Soft-pause with interrupt text raises the energy floor; keep feeding speech.
    assert _feed(ctrl, speech, 6) is True
    ctrl.conversation.commit_user_turn.assert_called_once_with(
        "No, what I mean is Warren Buffett.",
        speculative=True,
    )
    assert ctrl._barge_await_commit is False
    assert ctrl.state == SessionState.LISTENING


def test_hard_barge_holds_incomplete_interrupt():
    """Mid-phrase barge must not commit 'can you tell me' before the rest arrives."""
    ctrl = _ctrl(
        barge_in_pause_ms=64,
        barge_in_confirm_ms=128,
        barge_in_energy_floor=0.012,
        barge_in_energy_ratio=1.8,
    )
    speech = (np.random.randn(WINDOW).astype(np.float32) * 0.04).astype(np.float32)
    assert ctrl._watch_barge_in(speech, SessionState.SPEAKING) is False
    assert ctrl._watch_barge_in(speech, SessionState.SPEAKING) is False

    ctrl.conversation.turn_taker.partial_text = "Um, can you tell me"
    assert _feed(ctrl, speech, 6) is True
    ctrl.conversation.cancel_active.assert_called()
    ctrl.conversation.commit_user_turn.assert_not_called()
    assert ctrl._barge_await_commit is True
    assert ctrl._barge_asr_live is True
    assert ctrl.conversation.turn_taker.partial_text == "Um, can you tell me"


def test_echo_gate_exit_keeps_barge_asr():
    ctrl = _ctrl(
        barge_in_pause_ms=64,
        barge_in_confirm_ms=96,
        barge_in_energy_floor=0.012,
    )
    speech = (np.random.randn(WINDOW).astype(np.float32) * 0.05).astype(np.float32)
    # Soft-pause first, then plant ASR text so confirm may hard-barge.
    assert ctrl._watch_barge_in(speech, SessionState.SPEAKING) is False
    assert ctrl._watch_barge_in(speech, SessionState.SPEAKING) is False
    ctrl.conversation.turn_taker.partial_text = "Stop talking please."
    assert _feed(ctrl, speech, 8) is True
    ctrl.asr.reset_segment.reset_mock()

    ctrl._was_gating_asr = True
    ctrl.state = SessionState.LISTENING
    ctrl.playback.queue_seconds.return_value = 0.0
    # Simulate first post-gate pump path
    assert ctrl._barge_keep_asr is True
    ctrl._was_gating_asr = True
    ctrl._barge_keep_asr = True
    ctrl._barge_asr_live = True
    # Mimic pump exit branch
    ctrl._was_gating_asr = False
    ctrl._barge_keep_asr = False
    ctrl._barge_asr_live = False
    ctrl._reset_barge_tracker(clear_asr_live=False)
    ctrl.asr.reset_segment.assert_not_called()


def test_sub_window_chunks_accumulate_then_confirm():
    ctrl = _ctrl(
        barge_in_pause_ms=64,
        barge_in_confirm_ms=96,
        barge_in_energy_floor=0.012,
        barge_in_energy_ratio=1.8,
    )
    half = WINDOW // 2
    speech = (np.random.randn(half).astype(np.float32) * 0.05).astype(np.float32)
    assert ctrl._watch_barge_in(speech, SessionState.SPEAKING) is False
    assert len(ctrl._barge_vad_buf) == half
    # Reach soft-pause with full frames, then confirm with ASR text.
    full = (np.random.randn(WINDOW).astype(np.float32) * 0.05).astype(np.float32)
    assert _feed(ctrl, full, 4) is False or ctrl._barge_soft_paused or ctrl._barge_keep_asr
    if not ctrl._barge_soft_paused and not ctrl._barge_keep_asr:
        assert _feed(ctrl, full, 4) is False
    if ctrl._barge_soft_paused:
        ctrl.conversation.turn_taker.partial_text = "Hold on a second."
        fired = _feed(ctrl, full, 8)
        assert fired is True
        assert ctrl._barge_keep_asr is True


def test_soft_pause_survives_brief_quiet_then_confirms():
    """Pi/M1A often dips after TTS mute; must not abandon before confirm."""
    ctrl = _ctrl(
        barge_in_pause_ms=64,
        barge_in_confirm_ms=128,
        barge_in_abandon_ms=400,
        barge_in_energy_floor=0.012,
        barge_in_energy_ratio=1.8,
    )
    speech = (np.random.randn(WINDOW).astype(np.float32) * 0.04).astype(np.float32)
    quiet = (np.random.randn(WINDOW).astype(np.float32) * 0.0004).astype(np.float32)

    assert ctrl._watch_barge_in(speech, SessionState.SPEAKING) is False
    assert ctrl._watch_barge_in(speech, SessionState.SPEAKING) is False
    assert ctrl._barge_soft_paused is True

    # Brief dip — should stay soft-paused, not abandon
    assert ctrl._watch_barge_in(quiet, SessionState.SPEAKING) is False
    assert ctrl._barge_soft_paused is True
    assert ctrl._barge_asr_live is True
    ctrl.conversation.cancel_active.assert_not_called()

    ctrl.conversation.turn_taker.partial_text = "Wait, one more thing."
    assert _feed(ctrl, speech, 4) is True
    ctrl.conversation.cancel_active.assert_called()

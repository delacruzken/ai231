"""OpenCode model catalog validation + fallback."""

from __future__ import annotations

from unittest.mock import MagicMock

from me3.delegation.opencode import (
    OpenCodeClient,
    pick_available_model,
    parse_model_ref,
)


def test_pick_preferred_when_available():
    avail = ["anthropic/claude-haiku-4-5", "opencode/big-pickle"]
    assert pick_available_model("anthropic/claude-haiku-4-5", avail) == "anthropic/claude-haiku-4-5"


def test_pick_falls_back_to_free_opencode():
    avail = ["opencode/big-pickle", "opencode/deepseek-v4.1-flash-free"]
    assert (
        pick_available_model("anthropic/claude-haiku-4-5", avail) == "opencode/big-pickle"
    )


def test_pick_uses_first_available_when_no_fallback_hits():
    avail = ["opencode/custom-only"]
    assert pick_available_model("anthropic/claude-haiku-4-5", avail) == "opencode/custom-only"


def test_pick_empty_catalog():
    assert pick_available_model("anthropic/claude-haiku-4-5", []) is None


def test_resolve_and_set_model_falls_back(monkeypatch):
    client = OpenCodeClient("http://127.0.0.1:4096", password="x")
    monkeypatch.setattr(
        client,
        "list_models",
        lambda: ["opencode/big-pickle", "opencode/deepseek-v4.1-flash-free"],
    )
    set_calls: list[str] = []

    def fake_set(session_id: str, model: str | dict) -> bool:
        ref = model if isinstance(model, dict) else parse_model_ref(model)
        set_calls.append(f"{ref['providerID']}/{ref['id']}")
        return True

    monkeypatch.setattr(client, "set_model", fake_set)
    chosen = client.resolve_and_set_model("ses_1", "anthropic/claude-haiku-4-5")
    assert chosen == "opencode/big-pickle"
    assert set_calls == ["opencode/big-pickle"]


def test_resolve_and_set_model_keeps_preferred(monkeypatch):
    client = OpenCodeClient("http://127.0.0.1:4096", password="x")
    monkeypatch.setattr(
        client,
        "list_models",
        lambda: ["anthropic/claude-haiku-4-5", "opencode/big-pickle"],
    )
    monkeypatch.setattr(client, "set_model", MagicMock(return_value=True))
    chosen = client.resolve_and_set_model("ses_1", "anthropic/claude-haiku-4-5")
    assert chosen == "anthropic/claude-haiku-4-5"
    client.set_model.assert_called_once()

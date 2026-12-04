"""OpenCode sidecar autostart helpers."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from me3.delegation.opencode_sidecar import OpenCodeSidecar, _port_from_url, ensure_opencode_running


def test_port_from_url():
    assert _port_from_url("http://127.0.0.1:4096") == 4096
    assert _port_from_url("http://127.0.0.1") == 4096


def test_ensure_skips_when_already_healthy():
    side = OpenCodeSidecar(url="http://127.0.0.1:4096", password="secret")
    with patch("me3.delegation.opencode_sidecar.OpenCodeClient") as cls:
        cls.return_value.health.return_value = {"healthy": True}
        assert side.ensure() is True
        assert side.started_by_us is False


def test_ensure_opencode_running_respects_force_mock():
    secrets = SimpleNamespace(
        opencode_url="http://127.0.0.1:4096",
        resolved_opencode_password=lambda: "x",
        opencode_force_mock=True,
    )
    side = ensure_opencode_running(secrets)
    assert side.started_by_us is False


def test_ensure_starts_when_unhealthy(monkeypatch):
    side = OpenCodeSidecar(url="http://127.0.0.1:4096", password="secret")
    proc = MagicMock()
    proc.poll.side_effect = [None, None, None]
    proc.pid = 4242
    healthy = {"healthy": False}

    def _health():
        return dict(healthy)

    with (
        patch("me3.delegation.opencode_sidecar.OpenCodeClient") as cls,
        patch("me3.delegation.opencode_sidecar.shutil.which", return_value="/usr/bin/opencode"),
        patch("me3.delegation.opencode_sidecar.subprocess.Popen", return_value=proc) as popen,
        patch("me3.delegation.opencode_sidecar.time.sleep"),
        patch("me3.delegation.opencode_sidecar.atexit.register"),
    ):
        client = cls.return_value
        client.health.side_effect = _health

        def _flip():
            healthy["healthy"] = True
            return {"healthy": True}

        # First health in ensure() → unhealthy; after spawn, become healthy.
        calls = {"n": 0}

        def health_seq():
            calls["n"] += 1
            if calls["n"] >= 2:
                return {"healthy": True}
            return {"healthy": False}

        client.health.side_effect = health_seq
        assert side.ensure(timeout_s=5) is True
        assert side.started_by_us is True
        popen.assert_called_once()
        args, kwargs = popen.call_args
        assert args[0][:3] == ["/usr/bin/opencode", "serve", "--port"]
        assert kwargs["env"]["OPENCODE_PASSWORD"] == "secret"

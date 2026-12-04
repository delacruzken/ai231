"""Start local ``opencode serve`` alongside ME3 when it is not already healthy."""

from __future__ import annotations

import atexit
import logging
import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from me3.delegation.opencode import OpenCodeClient

logger = logging.getLogger("me3.delegation.opencode_sidecar")


def _port_from_url(url: str, default: int = 4096) -> int:
    try:
        port = urlparse(url).port
        return int(port) if port else default
    except Exception:
        return default


@dataclass
class OpenCodeSidecar:
    """Owns an OpenCode child process only if this process started it."""

    url: str = "http://127.0.0.1:4096"
    password: str = ""
    proc: subprocess.Popen[Any] | None = None
    started_by_us: bool = False
    _atexit_registered: bool = field(default=False, repr=False)

    def ensure(self, *, timeout_s: float = 45.0) -> bool:
        """Return True when OpenCode is healthy (already up or freshly started)."""
        client = OpenCodeClient(self.url, password=self.password)
        health = client.health()
        if health.get("healthy"):
            logger.info("OpenCode already healthy at %s", self.url)
            return True

        if os.environ.get("ME3_OPENCODE_AUTOSTART", "1").strip().lower() in (
            "0",
            "false",
            "no",
            "off",
        ):
            logger.info("OpenCode autostart disabled (ME3_OPENCODE_AUTOSTART)")
            return False

        if not self.password:
            logger.warning(
                "OpenCode not reachable and OPENCODE_PASSWORD is empty; "
                "start it manually: opencode serve --port %d",
                _port_from_url(self.url),
            )
            return False

        exe = shutil.which("opencode")
        if not exe:
            logger.warning(
                "opencode binary not on PATH; install it on this host or start serve manually"
            )
            return False

        port = _port_from_url(self.url)
        env = os.environ.copy()
        env["OPENCODE_PASSWORD"] = self.password
        # Keep legacy alias in sync for older OpenCode builds.
        env.setdefault("OPENCODE_SERVER_PASSWORD", self.password)
        logger.info("Starting OpenCode: %s serve --port %d", exe, port)
        try:
            self.proc = subprocess.Popen(
                [exe, "serve", "--port", str(port)],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError:
            logger.exception("failed to spawn opencode serve")
            return False

        self.started_by_us = True
        if not self._atexit_registered:
            atexit.register(self.stop)
            self._atexit_registered = True

        deadline = time.monotonic() + max(5.0, float(timeout_s))
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                err = ""
                try:
                    err = (self.proc.stderr.read() or b"").decode("utf-8", "replace")[:400]
                except Exception:
                    pass
                logger.error(
                    "OpenCode exited early code=%s stderr=%s",
                    self.proc.returncode,
                    err or "(empty)",
                )
                self.started_by_us = False
                self.proc = None
                return False
            health = client.health()
            if health.get("healthy"):
                logger.info("OpenCode healthy after autostart (%s)", self.url)
                return True
            time.sleep(0.4)

        logger.error("OpenCode did not become healthy within %.0fs", timeout_s)
        self.stop()
        return False

    def stop(self) -> None:
        """Stop only a child we started."""
        proc = self.proc
        if not self.started_by_us or proc is None:
            return
        self.started_by_us = False
        self.proc = None
        if proc.poll() is not None:
            return
        logger.info("Stopping OpenCode sidecar pid=%s", proc.pid)
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.kill()
                except Exception:
                    pass


def ensure_opencode_running(secrets: Any, *, timeout_s: float = 45.0) -> OpenCodeSidecar:
    """Idempotent helper used by ``python -m me3.app.main --serve``."""
    url = (getattr(secrets, "opencode_url", None) or "").strip() or "http://127.0.0.1:4096"
    if hasattr(secrets, "resolved_opencode_password"):
        password = secrets.resolved_opencode_password()
    else:
        password = (
            getattr(secrets, "opencode_password", None)
            or getattr(secrets, "opencode_server_password", None)
            or ""
        )
    if getattr(secrets, "opencode_force_mock", False):
        logger.info("OPENCODE_FORCE_MOCK set; skipping OpenCode autostart")
        return OpenCodeSidecar(url=url, password=password or "")

    side = OpenCodeSidecar(url=url, password=(password or "").strip())
    side.ensure(timeout_s=timeout_s)
    return side

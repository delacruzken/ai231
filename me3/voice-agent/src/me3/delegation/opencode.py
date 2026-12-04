"""HTTP adapter for OpenCode serve v2 (/api/* + basic auth)."""

from __future__ import annotations

import base64
import json
import logging
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urljoin

logger = logging.getLogger("me3.delegation.opencode")

# Preferred when Anthropic BYOK is connected; otherwise we fall back to free OpenCode models.
DEFAULT_OPENCODE_MODEL = "anthropic/claude-haiku-4-5"

# Tried in order when the preferred model is missing from GET /api/model.
OPENCODE_MODEL_FALLBACKS: tuple[str, ...] = (
    "anthropic/claude-haiku-4-5",
    "anthropic/claude-sonnet-4-5",
    "opencode/big-pickle",
    "opencode/deepseek-v4.1-flash-free",
    "opencode/hy4-flash-free",
    "opencode/mimo-v2.6-flash-free",
    "opencode/flint-40b-free",
    "opencode/iceman-free",
    "opencode/tidepool-alpha-free",
    "opencode/seaglass-alpha-free",
    "opencode/nemotron-3.5-lightning-free",
    "opencode/nemotron-3.5-super-vl-free",
)


def parse_model_ref(model: str | None) -> dict[str, str] | None:
    """Parse ``provider/model`` (or bare model id) into OpenCode Model.Ref fields."""
    raw = (model or "").strip()
    if not raw:
        return None
    if "/" in raw:
        provider_id, model_id = raw.split("/", 1)
        provider_id = provider_id.strip()
        model_id = model_id.strip()
        if provider_id and model_id:
            return {"id": model_id, "providerID": provider_id}
        return None
    # Bare Anthropic-style ids still used in ME3 settings.
    if raw.startswith("claude-") or raw.startswith("anthropic."):
        return {"id": raw, "providerID": "anthropic"}
    return {"id": raw, "providerID": "opencode"}


def format_model_ref(ref: dict[str, str] | None) -> str:
    if not ref:
        return ""
    return f"{ref['providerID']}/{ref['id']}"


def pick_available_model(
    preferred: str | None,
    available: list[str],
    *,
    fallbacks: tuple[str, ...] = OPENCODE_MODEL_FALLBACKS,
) -> str | None:
    """Return preferred if listed, else first fallback hit, else first available chat model."""
    avail = []
    seen: set[str] = set()
    for item in available:
        key = (item or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        avail.append(key)
    if not avail:
        return None
    avail_set = set(avail)
    candidates: list[str] = []
    for cand in ((preferred or "").strip(), *fallbacks):
        if cand and cand not in candidates:
            candidates.append(cand)
    for cand in candidates:
        if cand in avail_set:
            return cand
    return avail[0]


class OpenCodeClient:
    """OpenCode 2.x HTTP API (paths under /api/)."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:4096",
        *,
        username: str = "opencode",
        password: str = "",
        timeout_s: float = 60.0,
    ):
        self.base_url = base_url.rstrip("/") + "/"
        self.username = username or "opencode"
        self.password = password or ""
        self.timeout_s = timeout_s

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if self.password:
            token = base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
            headers["Authorization"] = f"Basic {token}"
        return headers

    def request(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        url = urljoin(self.base_url, path.lstrip("/"))
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=self._headers(), method=method.upper())
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read()
                if not raw:
                    return None
                parsed = json.loads(raw.decode("utf-8"))
                # v2 wraps many payloads as {"data": ...}
                if isinstance(parsed, dict) and "data" in parsed and len(parsed.keys()) <= 3:
                    return parsed["data"]
                return parsed
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"OpenCode {method} {path} HTTP {exc.code}: {detail}") from exc
        except Exception as exc:
            raise RuntimeError(f"OpenCode {method} {path} failed: {exc}") from exc

    def health(self) -> dict[str, Any]:
        """v2 has no /global/health; probe an authenticated API route instead."""
        try:
            # Prefer session list — exists on v2 and requires auth when password set.
            self.request("GET", "/api/session")
            return {"healthy": True, "provider": "opencode", "api": "v2"}
        except Exception as exc:
            # Fallback: older docs path (v1)
            try:
                data = self.request("GET", "/global/health")
                if isinstance(data, dict) and data.get("healthy"):
                    return {"healthy": True, "provider": "opencode", "api": "v1", "version": data.get("version")}
            except Exception:
                pass
            return {"healthy": False, "provider": "opencode", "error": str(exc)[:200]}

    def create_session(
        self,
        title: str | None = None,
        *,
        directory: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if title:
            body["title"] = title
        # OpenCode v2: pin the session to an absolute project directory so the
        # agent does not root at $HOME and stall on worktree discovery.
        if directory:
            body["location"] = {"directory": str(directory)}
        data = self.request("POST", "/api/session", body)
        if not isinstance(data, dict):
            raise RuntimeError(f"unexpected create session response: {data!r}")
        return data

    def list_models(self) -> list[str]:
        """Return ``providerID/modelID`` strings from GET /api/model (chat models only)."""
        try:
            data = self.request("GET", "/api/model")
        except RuntimeError:
            logger.exception("opencode list_models failed")
            return []
        rows = data if isinstance(data, list) else []
        out: list[str] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            # Prefer chat; skip unknown non-chat types when present.
            row_type = (row.get("type") or "chat").strip().lower()
            if row_type and row_type != "chat":
                continue
            provider = (row.get("providerID") or "").strip()
            model_id = (row.get("id") or row.get("modelID") or "").strip()
            if provider and model_id:
                out.append(f"{provider}/{model_id}")
        return out

    def set_model(self, session_id: str, model: str | dict[str, str]) -> bool:
        """Pin the session model (POST /api/session/:id/model). Returns True on success."""
        ref = model if isinstance(model, dict) else parse_model_ref(model)
        if not ref:
            return False
        body = {"model": {"id": ref["id"], "providerID": ref["providerID"]}}
        try:
            self.request("POST", f"/api/session/{session_id}/model", body)
            return True
        except RuntimeError:
            logger.exception("opencode set_model failed session=%s model=%s", session_id, body)
            return False

    def resolve_and_set_model(self, session_id: str, preferred: str | None = None) -> str:
        """Pin an available model: preferred if listed, else fallback chain, else first chat model.

        OpenCode accepts set_model for providers that are not connected (HTTP 204) and then
        shows "Model unavailable" in the UI — so we must validate against GET /api/model.
        """
        preferred_s = (preferred or "").strip() or DEFAULT_OPENCODE_MODEL
        available = self.list_models()
        chosen = pick_available_model(preferred_s, available)
        if not chosen:
            # Catalog empty / unreachable — still try preferred so callers get a clear failure.
            if self.set_model(session_id, preferred_s):
                logger.warning(
                    "opencode model catalog empty; pinned preferred without validation session=%s model=%s",
                    session_id,
                    preferred_s,
                )
                return preferred_s
            raise RuntimeError(
                f"OpenCode has no available models and refused preferred {preferred_s!r}"
            )
        if chosen != preferred_s:
            logger.warning(
                "opencode model %s unavailable; falling back to %s (catalog=%s)",
                preferred_s,
                chosen,
                available[:8],
            )
        if not self.set_model(session_id, chosen):
            raise RuntimeError(f"OpenCode refused model {chosen!r}")
        return chosen

    def send_message_async(self, session_id: str, text: str, *, system: str | None = None) -> None:
        # v2 prompt API uses {text}; system prepended into text if provided.
        payload_text = text
        if system:
            payload_text = f"{system.strip()}\n\n{text}"
        body: dict[str, Any] = {"text": payload_text}
        # Prefer async-friendly prompt; v2 prompt returns when accepted / completed per server.
        try:
            self.request("POST", f"/api/session/{session_id}/prompt", body)
        except RuntimeError:
            # v1 fallback
            parts = [{"type": "text", "text": text}]
            legacy = {"parts": parts}
            if system:
                legacy["system"] = system
            self.request("POST", f"/session/{session_id}/prompt_async", legacy)

    def abort(self, session_id: str) -> bool:
        try:
            self.request("POST", f"/api/session/{session_id}/interrupt")
            return True
        except RuntimeError:
            try:
                return bool(self.request("POST", f"/session/{session_id}/abort"))
            except RuntimeError:
                return False

    def respond_permission(self, session_id: str, permission_id: str, response: str) -> bool:
        decision = "allow" if response.lower() in ("allow", "approve", "yes", "approved") else "deny"
        try:
            self.request(
                "POST",
                f"/api/session/{session_id}/permission/{permission_id}/reply",
                {"decision": decision, "message": response},
            )
            return True
        except RuntimeError:
            try:
                return bool(
                    self.request(
                        "POST",
                        f"/session/{session_id}/permissions/{permission_id}",
                        {"response": response},
                    )
                )
            except RuntimeError:
                return False

    def get_session(self, session_id: str) -> dict[str, Any]:
        try:
            data = self.request("GET", f"/api/session/{session_id}")
        except RuntimeError:
            data = self.request("GET", f"/session/{session_id}")
        if isinstance(data, dict):
            return data
        return {}

    def list_messages(self, session_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        try:
            data = self.request("GET", f"/api/session/{session_id}/message?limit={limit}")
        except RuntimeError:
            data = self.request("GET", f"/session/{session_id}/message?limit={limit}")
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            # possible shapes: {items:[]} or nested
            for key in ("items", "messages", "data"):
                if isinstance(data.get(key), list):
                    return data[key]
        return []

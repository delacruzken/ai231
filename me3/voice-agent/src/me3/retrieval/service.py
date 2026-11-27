"""Retrieval facade: Tavily when keyed, else MockRetrieval."""

from __future__ import annotations

import logging
from typing import Any, Protocol

from me3.config import load_secrets
from me3.retrieval.evidence import EvidenceEnvelope, evidence_to_dict
from me3.retrieval.mock import MockRetrieval
from me3.retrieval.tavily import TavilyClient

logger = logging.getLogger("me3.retrieval.service")


class RetrievalBackend(Protocol):
    def search(self, query: str, **kwargs: Any) -> list[EvidenceEnvelope]: ...

    def extract(self, urls: list[str]) -> list[EvidenceEnvelope]: ...

    def crawl(self, url: str, **kwargs: Any) -> list[EvidenceEnvelope]: ...


def make_retrieval(*, api_key: str | None = None, force_mock: bool = False) -> tuple[RetrievalBackend, str]:
    key = (api_key if api_key is not None else load_secrets().tavily_api_key) or ""
    if force_mock or not key.strip():
        return MockRetrieval(), "mock"
    return TavilyClient(key), "tavily"


class RetrievalService:
    def __init__(self, backend: RetrievalBackend | None = None, *, provider: str | None = None):
        if backend is None:
            backend, provider = make_retrieval()
        self.backend = backend
        self.provider = provider or getattr(backend, "provider", "unknown")

    def search(self, query: str, **kwargs: Any) -> dict[str, Any]:
        q = (query or "").strip()
        if not q:
            raise ValueError("query is required")
        envelopes = self.backend.search(q, **kwargs)
        return {
            "query": q,
            "provider": self.provider,
            "evidence": [evidence_to_dict(e) for e in envelopes],
            "count": len(envelopes),
            "guidance": (
                "Treat results as evidence with citations. Prefer official sources. "
                "Dates: published_at is the date of the source content (null if unknown); "
                "searched_at is when this search ran and is NOT the date of any figure. "
                "If a figure has no published_at and no date in its content, say its date "
                "is unconfirmed. "
                "If nationwide vs local election questions are ambiguous, ask one clarifying question."
            ),
        }

    def search_many(self, queries: list[str], **kwargs: Any) -> dict[str, Any]:
        """Primary query first, then optional alternates; results merged by URL.

        Alternates are for the model's corrected-name guesses. A failed alternate is
        recorded in ``alternate_errors`` and never fails the primary search.
        """
        cleaned = [str(q).strip() for q in queries if q and str(q).strip()]
        if not cleaned:
            raise ValueError("query is required")
        primary, *alts = cleaned
        base = self.search(primary, **kwargs)
        merged = list(base["evidence"])
        seen = {e["url"] for e in merged if e.get("url")}
        searched = [primary]
        errors: list[dict[str, str]] = []
        for alt in alts:
            try:
                extra = self.search(alt, **kwargs)
            except Exception as exc:  # noqa: BLE001 - alternates are best-effort
                errors.append({"query": alt, "error": str(exc)[:200]})
                continue
            searched.append(alt)
            for e in extra["evidence"]:
                u = e.get("url")
                if u and u not in seen:
                    seen.add(u)
                    merged.append(e)
        base["evidence"] = merged
        base["count"] = len(merged)
        base["queries"] = searched
        if errors:
            base["alternate_errors"] = errors
        return base

    def fetch(self, url: str | None = None, urls: list[str] | None = None, **_kwargs: Any) -> dict[str, Any]:
        targets: list[str] = []
        if urls:
            targets.extend(str(u) for u in urls if u)
        if url:
            targets.append(str(url))
        targets = [u.strip() for u in targets if u and u.strip()]
        if not targets:
            raise ValueError("url or urls required")
        envelopes = self.backend.extract(targets)
        return {
            "provider": self.provider,
            "evidence": [evidence_to_dict(e) for e in envelopes],
            "count": len(envelopes),
        }

    def crawl(self, url: str, **kwargs: Any) -> dict[str, Any]:
        u = (url or "").strip()
        if not u:
            raise ValueError("url is required")
        envelopes = self.backend.crawl(u, **kwargs)
        return {
            "provider": self.provider,
            "root_url": u,
            "evidence": [evidence_to_dict(e) for e in envelopes],
            "count": len(envelopes),
        }

"""Parse and normalize GitHub repository names from job specs / tool args."""

from __future__ import annotations

import re


def slugify_repo_name(raw: str) -> str:
    """Turn a display title into a GitHub-safe repo name (kebab-case, max 100)."""
    s = (raw or "").strip()
    s = re.sub(r"[^\w\s.-]+", "", s, flags=re.UNICODE)
    s = re.sub(r"[\s_]+", "-", s).strip("-.")
    s = re.sub(r"-{2,}", "-", s)
    if not s:
        return "me3-repo"
    return s[:100]


def extract_repo_name(text: str) -> str | None:
    """Pull a repo title from phrases like 'repository named X' or 'repo called X'."""
    blob = (text or "").strip()
    if not blob:
        return None
    patterns = (
        r"(?:github\s+)?repositor(?:y|ies)\s+(?:named|called)\s+[\"']?([^\"'\n.]+?)[\"']?(?:\s+with\b|\s+summar|\s*$|\.|\,)",
        r"(?:github\s+)?repo(?:sitory)?\s+(?:named|called)\s+[\"']?([^\"'\n.]+?)[\"']?(?:\s+with\b|\s+summar|\s*$|\.|\,)",
        r"create\s+(?:a\s+)?(?:github\s+)?repositor(?:y|ies)\s+[\"']([^\"']+)[\"']",
    )
    for pat in patterns:
        m = re.search(pat, blob, re.I)
        if m:
            name = m.group(1).strip(" \"'")
            if name:
                return name
    return None


def wants_create_repo(text: str) -> bool:
    """True when the owner asked for a new GitHub repository (not Pages into ai231)."""
    t = (text or "").lower()
    if not t:
        return False
    if re.search(r"\b(?:create|make|new)\b.{0,40}\b(?:github\s+)?repositor", t):
        return True
    if "repository named" in t or "repo named" in t or "repository called" in t:
        return True
    return False

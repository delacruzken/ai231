"""Anthropic tool schemas and dispatcher for Phase 4 timer/note tools."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from typing import TYPE_CHECKING

from me3.mcp.common import RequestMeta
from me3.tasks.service import TaskService

if TYPE_CHECKING:
    from me3.delegation.service import DelegationService
    from me3.publication.service import PublicationService

# Anthropic tool definitions (snake names map to MCP tool ids)
TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "timer_create",
        "description": "Create a countdown timer. Prefer duration_seconds for relative timers.",
        "input_schema": {
            "type": "object",
            "properties": {
                "label": {"type": "string", "description": "Short label for the timer"},
                "duration_seconds": {
                    "type": "integer",
                    "description": "Seconds until the timer fires",
                },
                "duration": {
                    "type": "string",
                    "description": "Human duration like '5 minutes' if seconds unknown",
                },
            },
        },
    },
    {
        "name": "timer_list",
        "description": "List active timers.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "timer_cancel",
        "description": "Cancel an active timer by id.",
        "input_schema": {
            "type": "object",
            "properties": {"timer_id": {"type": "string"}},
            "required": ["timer_id"],
        },
    },
    {
        "name": "notes_add",
        "description": "Save a persistent note.",
        "input_schema": {
            "type": "object",
            "properties": {
                "body": {"type": "string"},
                "title": {"type": "string"},
            },
            "required": ["body"],
        },
    },
    {
        "name": "notes_search",
        "description": "Search saved notes by text.",
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
        },
    },
    {
        "name": "notes_edit",
        "description": "Edit an existing note by id.",
        "input_schema": {
            "type": "object",
            "properties": {
                "note_id": {"type": "string"},
                "body": {"type": "string"},
                "title": {"type": "string"},
            },
            "required": ["note_id"],
        },
    },
    {
        "name": "notes_delete",
        "description": "Soft-delete a note by id.",
        "input_schema": {
            "type": "object",
            "properties": {"note_id": {"type": "string"}},
            "required": ["note_id"],
        },
    },
    {
        "name": "web_search",
        "description": (
            "Search the web via Tavily. Returns evidence envelopes with URL/title/content. "
            "Required for any external/world fact that can change over time — not only "
            "politics. Call it before answering; never use training memory for those "
            "facts and never ask permission to search. "
            "Query: use the full entity name as the owner most likely meant it (reconstruct "
            "it first if the transcript looks misheard), plus the specific datapoint wanted "
            "(e.g. 'current price', 'latest result') and 'today' or the current date. "
            "Leave topic unset for almost every question; topic 'finance' returns news "
            "articles, not live quote or data pages. "
            "After results return, check they are about the entity the owner meant and that "
            "their dates fit the question. If they are about a different entity or are stale, "
            "search again with a more specific query before answering. Speak from evidence "
            "only; if results conflict or stay unclear, ask one short clarifier."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "alternate_queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 2,
                    "description": (
                        "Optional, up to 2. Use when the transcript may be misheard: the most "
                        "likely correctly spelled name or phrasing, searched in the same call "
                        "and merged with the primary results. Leave empty when the query is clear."
                    ),
                },
                "max_results": {"type": "integer"},
                "topic": {
                    "type": "string",
                    "enum": ["general", "news", "finance"],
                    "description": (
                        "Tavily topic. Omit for most questions (general web, including quote and "
                        "data pages). Use 'news' only for news events. Avoid 'finance' unless "
                        "the owner asks for financial news coverage."
                    ),
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "web_fetch",
        "description": "Extract readable content from one or more URLs (evidence envelopes).",
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "urls": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    {
        "name": "web_crawl",
        "description": "Bounded crawl from a root URL when linked exploration is needed.",
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "max_depth": {"type": "integer"},
                "limit": {"type": "integer"},
                "instructions": {"type": "string"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "doc_search",
        "description": (
            "Search the reference documents the owner loaded (any industry or subject). Returns "
            "matching passages with a file and location (page, slide, sheet rows, lines) used only "
            "for doc_read; never say them aloud. Call it first for any question that is not about "
            "timers, notes, jobs, publishing, or the clock. Put the owner's key words in query, "
            "exactly as spoken for names, codes, and numbers. The owner often words things "
            "differently from the documents, so also pass alternate_queries: up to 3 other "
            "phrasings using synonyms, formal or technical terms, abbreviations, and likely "
            "related words. When the owner describes something loosely, name the specific "
            "technical, legal, medical, or trade term for it in the alternates (what a "
            "document about that subject would actually call it). If the passages returned are "
            "not about the question, search again with different, more specific terms once, "
            "then use web_search. If a hit has a code or figures but the store/branch/course "
            "title looks cut off or missing, call doc_read on that file/location before naming it."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "alternate_queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Up to 3 alternative phrasings (synonyms, formal terms)",
                },
                "limit": {"type": "integer", "description": "Optional, 1 to 10"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "doc_read",
        "description": (
            "Read one loaded document by file name, optionally one section. Use after doc_search "
            "when a passage is cut off, or when a figure needs its whole table or sheet to be "
            "read correctly. Pass location as a section label from a search hit or from the "
            "not-found list, such as 'page 3', 'slide 2', or 'sheet Sales'."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "file": {"type": "string", "description": "File name or path inside the set"},
                "location": {"type": "string", "description": "Optional section label"},
            },
            "required": ["file"],
        },
    },
    {
        "name": "doc_list",
        "description": (
            "List every file in the loaded document set (name, format, size). Call this when the "
            "owner asks what files are loaded, how many files, or for the file names. Prefer this "
            "over guessing from search hits. You may say the file names aloud for this request."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Optional max files to return (default 200, max 500)",
                },
            },
        },
    },
    {
        "name": "jobs_submit",
        "description": (
            "Submit a coding/build job to the OpenCode worker. Call this whenever the owner "
            "wants a site, website, landing page, app, coding job, OR a new GitHub repository "
            "with a README / summary. Only one active job is allowed — if busy, report that "
            "instead of pretending to submit. Confirm submission by describing the work — "
            "never read the job id aloud. Do not claim finished until jobs_status says completed. "
            "If they asked to create a GitHub repository named X (with a README/summary), set "
            "create_repo_when_done=true and repo_name=X — do NOT set publish_when_done (that "
            "pushes into the existing Pages site). If they asked to publish a site to GitHub "
            "Pages, set publish_when_done=true instead."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "specification": {
                    "type": "string",
                    "description": (
                        "Clear build brief for the worker (what to build, key pages/features, "
                        "README/summary content, and any owner constraints). Reconstruct from "
                        "messy ASR if needed. For news/summary repos, include the factual "
                        "points in the specification so the README can carry them."
                    ),
                },
                "instructions": {"type": "string"},
                "publish_when_done": {
                    "type": "boolean",
                    "description": (
                        "True when the owner asked to publish this build to the existing "
                        "GitHub Pages site (e.g. 'put it on my Pages'). Not for new repos."
                    ),
                },
                "create_repo_when_done": {
                    "type": "boolean",
                    "description": (
                        "True when the owner asked to create a separate GitHub repository "
                        "(e.g. 'create a GitHub repository named Project Brief Weekly'). "
                        "On completion the session creates that repo and pushes README.md."
                    ),
                },
                "repo_name": {
                    "type": "string",
                    "description": (
                        "Display or slug name for the new repository when create_repo_when_done "
                        "is true (e.g. 'Project Brief Weekly')."
                    ),
                },
            },
            "required": ["specification"],
        },
    },
    {
        "name": "jobs_status",
        "description": (
            "Get the active job (if any) and recent jobs including completed/failed ones. "
            "When the owner asks if a build is done / status / progress, call this with NO "
            "job_id. Prefer the active job and summary fields; never tell the owner a job "
            "id. Do not assume 'no jobs' without calling this."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "job_id": {
                    "type": "string",
                    "description": "Optional. Omit for active/recent status checks.",
                }
            },
        },
    },
    {
        "name": "jobs_update",
        "description": "Respond to needs_input/needs_approval on a job.",
        "input_schema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "response": {"type": "string"},
                "approve": {"type": "boolean"},
            },
            "required": ["job_id"],
        },
    },
    {
        "name": "jobs_cancel",
        "description": "Cancel an active job.",
        "input_schema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
        },
    },
    {
        "name": "jobs_result",
        "description": "Fetch job outcome, artifacts, and revisions.",
        "input_schema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
        },
    },
    {
        "name": "publish_validate",
        "description": (
            "Validate a site folder before GitHub Pages publish. "
            "source_dir is optional — if omitted, uses the latest completed job workspace "
            "that contains index.html (or job_id / hint to pick one). "
            "Rejects .env, keys, tokens, and other private files."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "source_dir": {
                    "type": "string",
                    "description": "Optional local folder; auto-resolved from completed jobs when omitted",
                },
                "job_id": {"type": "string", "description": "Optional completed job id to publish"},
                "hint": {
                    "type": "string",
                    "description": "Optional keyword to match a job (e.g. games, portfolio)",
                },
            },
        },
    },
    {
        "name": "publish_site",
        "description": (
            "Publish a site to the owner's existing GitHub Pages docs root (not a new repo). "
            "source_dir is optional — omit it to auto-use the matching completed job workspace. "
            "Requires confirm=true after owner approval. Never publish secrets. "
            "Do not ask the owner for a folder path when a completed job workspace exists. "
            "Do not use this when the owner asked to create a new GitHub repository — use "
            "publish_repo or jobs_submit with create_repo_when_done instead."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "source_dir": {
                    "type": "string",
                    "description": "Optional; auto-resolved from completed jobs when omitted",
                },
                "job_id": {"type": "string"},
                "hint": {
                    "type": "string",
                    "description": (
                        "Required when several jobs exist — keywords from the page "
                        "(e.g. 'Edward Hyde'). Refuses unrelated newer/older sites."
                    ),
                },
                "message": {"type": "string", "description": "Commit message"},
                "confirm": {
                    "type": "boolean",
                    "description": "Must be true to perform the live commit",
                },
                "expect_substring": {
                    "type": "string",
                    "description": "Optional text that should appear on the live Pages URL",
                },
            },
        },
    },
    {
        "name": "publish_repo",
        "description": (
            "Create a NEW GitHub repository under the owner's account and push README.md. "
            "Use when the owner wants a separate repo (not the existing Pages site). "
            "Prefer jobs_submit with create_repo_when_done for build+create flows; use this "
            "directly when README markdown is already ready. Requires confirm=true."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Repository name or title (e.g. Project Brief Weekly)",
                },
                "readme": {
                    "type": "string",
                    "description": "Full README.md markdown content to commit",
                },
                "description": {"type": "string"},
                "job_id": {
                    "type": "string",
                    "description": "Optional completed job — README/name can be taken from it",
                },
                "confirm": {
                    "type": "boolean",
                    "description": "Must be true to create the repository",
                },
            },
            "required": ["confirm"],
        },
    },
    {
        "name": "publish_status",
        "description": "Check publication provider health, Pages URL, and recent publishes.",
        "input_schema": {
            "type": "object",
            "properties": {"publication_id": {"type": "string"}},
        },
    },
]

_NAME_TO_MCP = {
    "timer_create": "timer.create",
    "timer_list": "timer.list",
    "timer_cancel": "timer.cancel",
    "notes_add": "notes.add",
    "notes_search": "notes.search",
    "notes_edit": "notes.edit",
    "notes_delete": "notes.delete",
    "web_search": "web.search",
    "web_fetch": "web.fetch",
    "web_crawl": "web.crawl",
    "doc_search": "doc.search",
    "doc_read": "doc.read",
    "doc_list": "doc.list",
    "jobs_submit": "jobs.submit",
    "jobs_status": "jobs.status",
    "jobs_update": "jobs.update",
    "jobs_cancel": "jobs.cancel",
    "jobs_result": "jobs.result",
    "publish_validate": "publish.validate",
    "publish_site": "publish.site",
    "publish_repo": "publish.repo",
    "publish_status": "publish.status",
}


def dispatch_tool(
    service: TaskService,
    name: str,
    arguments: dict[str, Any],
    *,
    turn_id: str | None = None,
    idempotency_key: str | None = None,
    delegation: "DelegationService | None" = None,
    publication: "PublicationService | None" = None,
) -> dict[str, Any]:
    mcp_name = _NAME_TO_MCP.get(name)
    if not mcp_name:
        return {"ok": False, "error": f"unknown tool: {name}"}
    key = idempotency_key or f"{turn_id or 'x'}:{name}:{uuid4()}"
    # Stable idempotency when caller supplies one; otherwise unique per call
    if idempotency_key is None and turn_id:
        # Deterministic within a turn for identical tool+args retries
        import hashlib
        import json

        digest = hashlib.sha256(
            f"{turn_id}|{name}|{json.dumps(arguments, sort_keys=True)}".encode()
        ).hexdigest()[:24]
        key = f"turn:{digest}"

    meta = RequestMeta(idempotency_key=key, turn_id=turn_id)
    if mcp_name.startswith("jobs."):
        if delegation is None:
            return {"ok": False, "error": "delegation service unavailable"}
        result = delegation.handle(mcp_name, meta=meta, **(arguments or {}))
    elif mcp_name.startswith("publish."):
        if publication is None:
            return {"ok": False, "error": "publication service unavailable"}
        result = publication.handle(mcp_name, meta=meta, **(arguments or {}))
    else:
        result = service.handle(mcp_name, meta=meta, **(arguments or {}))
    if result.ok:
        return {"ok": True, "tool": mcp_name, **result.data}
    err = result.error.message if result.error else "failed"
    return {"ok": False, "tool": mcp_name, "error": err}

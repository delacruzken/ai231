"""Publication service: validate → commit → Pages check."""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from me3.config import ROOT, load_secrets, resolve_path
from me3.mcp.common import ErrorKind, RequestMeta, ToolError, ToolResult
from me3.publication.github import GitHubPublisher
from me3.publication.mock import MockPublisher
from me3.publication.repo_name import extract_repo_name, slugify_repo_name
from me3.publication.sanitize import validate_source

logger = logging.getLogger("me3.publication.service")

Publisher = GitHubPublisher | MockPublisher


def make_publication(
    *,
    force_mock: bool | None = None,
    db_path: Path | None = None,
) -> tuple[Publisher, str]:
    secrets = load_secrets()
    pat = (secrets.github_pat or "").strip()
    owner = (secrets.github_owner or "").strip()
    repo = (secrets.github_repo or "").strip()
    branch = (secrets.github_branch or "main").strip() or "main"
    site_root = (getattr(secrets, "github_site_root", None) or "docs").strip() or "docs"
    pages_url = (getattr(secrets, "github_pages_url", None) or "").strip() or None

    use_mock = force_mock if force_mock is not None else not (pat and owner and repo)
    if use_mock:
        return MockPublisher(owner=owner or "mock-owner", repo=repo or "mock-site", site_root=site_root), "mock"
    return (
        GitHubPublisher(
            token=pat,
            owner=owner,
            repo=repo,
            branch=branch,
            site_root=site_root,
            pages_url=pages_url,
        ),
        "github",
    )


class PublicationService:
    def __init__(
        self,
        *,
        force_mock: bool | None = None,
        db_path: Path | None = None,
        publisher: Publisher | None = None,
        provider: str | None = None,
    ):
        if publisher is not None:
            self.backend = publisher
            self.provider = provider or getattr(publisher, "provider", "mock")
        else:
            self.backend, self.provider = make_publication(force_mock=force_mock)
        self.db_path = db_path or resolve_path("data/me3.sqlite")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._ensure_schema()
        logger.info("publication provider=%s", self.provider)

    def _ensure_schema(self) -> None:
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS publications (
                    id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    source_dir TEXT,
                    commit_sha TEXT,
                    pages_url TEXT,
                    status TEXT NOT NULL,
                    file_count INTEGER DEFAULT 0,
                    message TEXT,
                    meta_json TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def health(self) -> dict[str, Any]:
        h = self.backend.health()
        h["provider"] = self.provider
        return h

    def handle(self, tool: str, meta: RequestMeta | None = None, **kwargs: Any) -> ToolResult:
        meta = meta or RequestMeta()
        try:
            data = self._dispatch(tool, meta=meta, **kwargs)
        except ValueError as exc:
            return ToolResult(
                ok=False,
                request_id=meta.request_id,
                error=ToolError(kind=ErrorKind.NEEDS_INPUT, message=str(exc)),
            )
        except RuntimeError as exc:
            kind = ErrorKind.NEEDS_APPROVAL if "confirm=true" in str(exc) else ErrorKind.FAILED
            if "private content" in str(exc).lower() or "blocked name" in str(exc).lower():
                kind = ErrorKind.FAILED
            return ToolResult(
                ok=False,
                request_id=meta.request_id,
                error=ToolError(kind=kind, message=str(exc)),
            )
        except Exception as exc:
            logger.exception("publication %s failed", tool)
            return ToolResult(
                ok=False,
                request_id=meta.request_id,
                error=ToolError(kind=ErrorKind.FAILED, message=str(exc)),
            )
        return ToolResult(ok=True, request_id=meta.request_id, data=data)

    def _dispatch(self, tool: str, *, meta: RequestMeta, **kwargs: Any) -> dict[str, Any]:
        if tool == "publish.validate":
            source = self._resolve_source_dir(
                kwargs.get("source_dir") or kwargs.get("path") or "",
                job_id=kwargs.get("job_id"),
                hint=kwargs.get("hint") or kwargs.get("query") or "",
            )
            report = validate_source(Path(source))
            report["provider"] = self.provider
            report["source_dir"] = source
            return report
        if tool == "publish.status":
            pub_id = kwargs.get("publication_id") or kwargs.get("id")
            if pub_id:
                row = self._get(pub_id)
                if not row:
                    raise RuntimeError(f"publication not found: {pub_id}")
                return {"publication": row, "provider": self.provider, "health": self.health()}
            return {
                "provider": self.provider,
                "health": self.health(),
                "pages": self.backend.pages_info(),
                "recent": self.list_recent(limit=5),
            }
        if tool == "publish.site":
            return self.publish_site(
                source_dir=kwargs.get("source_dir") or kwargs.get("path") or "",
                message=kwargs.get("message"),
                confirm=bool(kwargs.get("confirm", False)),
                expect_substring=kwargs.get("expect_substring"),
                idempotency_key=meta.idempotency_key,
                job_id=kwargs.get("job_id"),
                hint=kwargs.get("hint") or kwargs.get("query") or "",
            )
        if tool == "publish.repo":
            return self.create_repository(
                name=kwargs.get("name") or kwargs.get("repo") or kwargs.get("repository") or "",
                readme=kwargs.get("readme") or kwargs.get("content") or kwargs.get("body") or "",
                description=kwargs.get("description") or "",
                private=bool(kwargs.get("private", False)),
                confirm=bool(kwargs.get("confirm", False)),
                job_id=kwargs.get("job_id"),
                idempotency_key=meta.idempotency_key,
            )
        raise ValueError(f"unsupported tool: {tool}")

    def _resolve_source_dir(
        self,
        source_dir: str,
        *,
        job_id: str | None = None,
        hint: str = "",
    ) -> str:
        """Prefer explicit path; otherwise pick a completed job workspace with index.html."""
        raw = (source_dir or "").strip()
        if raw:
            src = Path(raw)
            if not src.is_absolute():
                src = (ROOT / src).resolve()
            else:
                src = src.resolve()
            if not src.is_dir():
                raise ValueError(f"source_dir is not a directory: {src}")
            return str(src)

        candidates = _completed_job_workspaces(job_id=job_id, hint=hint)
        if not candidates:
            if (hint or "").strip():
                raise ValueError(
                    f"No publishable workspace matched hint {hint!r}. "
                    "The latest completed job may lack index.html (e.g. mock stub before "
                    "fix), or OpenCode was offline. Rebuild that page, then publish again."
                )
            raise ValueError(
                "No publishable job workspace found. Complete a build job first, "
                "or pass source_dir explicitly."
            )
        chosen = candidates[0]
        logger.info(
            "auto-resolved publish source_dir=%s job=%s hint=%r",
            chosen["workspace_path"],
            chosen.get("id"),
            hint,
        )
        return chosen["workspace_path"]

    def create_repository(
        self,
        *,
        name: str,
        readme: str,
        description: str = "",
        private: bool = False,
        confirm: bool = False,
        job_id: str | None = None,
        idempotency_key: str | None = None,
        enable_pages: bool = True,
    ) -> dict[str, Any]:
        """Create a new GitHub repository with README (+ site UI) and optional Pages."""
        display = (name or "").strip()
        readme_text = (readme or "").strip()
        site_files: dict[str, str] = {}
        workspace: Path | None = None
        if job_id:
            from me3.state.db import connect, database_path

            try:
                conn = connect(database_path())
                row = conn.execute(
                    "SELECT specification, workspace_path, budget_json FROM jobs WHERE id = ?",
                    (job_id,),
                ).fetchone()
            except Exception:
                row = None
            else:
                conn.close()
            if row:
                spec = str(row["specification"] or "")
                budget = {}
                try:
                    import json

                    budget = json.loads(row["budget_json"] or "{}")
                except Exception:
                    budget = {}
                if not display:
                    display = (
                        str(budget.get("repo_name") or "").strip()
                        or extract_repo_name(spec)
                        or "me3-repo"
                    )
                ws = Path(str(row["workspace_path"] or "")).expanduser()
                if ws.is_dir():
                    workspace = ws
                    site_files = _site_files_from_workspace(ws)
                if not readme_text:
                    if "README.md" in site_files:
                        readme_text = site_files["README.md"]
                    else:
                        readme_text = f"# {display}\n\n{spec.strip()}\n"

        if not display:
            raise ValueError("repository name is required")
        if not readme_text.strip():
            raise ValueError("readme content is required")
        if not confirm:
            raise RuntimeError(
                "Creating a repository needs confirmation. "
                "Re-call publish.repo with confirm=true after the owner agrees."
            )
        if idempotency_key:
            existing = self._get_by_message_key(idempotency_key)
            if existing:
                return {"publication": existing, "idempotent_replay": True, "provider": self.provider}

        site_files.setdefault("README.md", readme_text)
        result = self.backend.create_repository_with_readme(
            display,
            readme=readme_text,
            description=description or f"Created by ME3 for {slugify_repo_name(display)}",
            private=private,
            confirm=True,
            files=site_files,
            enable_pages=enable_pages and not private,
        )
        pub_id = uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        pages_url = result.get("pages_url") or ""
        row = {
            "id": pub_id,
            "provider": self.provider,
            "source_dir": str(workspace or ""),
            "commit_sha": result.get("commit_sha"),
            "pages_url": pages_url or result.get("html_url"),
            "status": "repo_created",
            "file_count": int(result.get("file_count") or len(site_files) or 1),
            "message": f"create repo {result.get('repo')}",
            "meta_json": _json(
                {
                    "action": "create_repository",
                    "repo": result,
                    "idempotency_key": idempotency_key,
                    "job_id": job_id,
                    "files": result.get("files") or sorted(site_files.keys()),
                }
            ),
            "created_at": now,
        }
        self._insert(row)
        return {"publication": row, "repository": result, "provider": self.provider}

    def publish_site(
        self,
        *,
        source_dir: str,
        message: str | None = None,
        confirm: bool = False,
        expect_substring: str | None = None,
        idempotency_key: str | None = None,
        job_id: str | None = None,
        hint: str = "",
    ) -> dict[str, Any]:
        resolved = self._resolve_source_dir(source_dir, job_id=job_id, hint=hint)
        src = Path(resolved)

        # Always validate first (also surfaces private-data rejects)
        report = validate_source(src)
        if not report["ok"]:
            raise RuntimeError(
                "publish blocked by validation: " + "; ".join(report.get("rejects") or ["unknown"])
            )

        if not confirm:
            raise RuntimeError(
                "Publication needs confirmation. Re-call publish.site with confirm=true "
                f"after reviewing {report['file_count']} file(s)."
            )

        if idempotency_key:
            existing = self._get_by_message_key(idempotency_key)
            if existing:
                return {"publication": existing, "idempotent_replay": True, "provider": self.provider}

        result = self.backend.publish_directory(src, message=message, confirm=True)
        # Best-effort Pages probe only — do not block the voice turn for GH build lag.
        pages_check = self.backend.validate_pages(
            expect_substring=expect_substring,
            retries=1,
            delay_s=0.0,
            timeout_s=6.0,
        )
        pub_id = uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        status = "published" if pages_check.get("ok") or self.provider == "mock" else "committed_pages_pending"
        if self.provider == "mock":
            status = "published"
            pages_check["ok"] = True

        row = {
            "id": pub_id,
            "provider": self.provider,
            "source_dir": str(src),
            "commit_sha": result.get("commit_sha"),
            "pages_url": result.get("pages_url"),
            "status": status,
            "file_count": result.get("file_count") or 0,
            "message": message or result.get("message") or "",
            "meta_json": _json(
                {
                    "files": result.get("files"),
                    "commit_url": result.get("commit_url"),
                    "pages_check": pages_check,
                    "idempotency_key": idempotency_key,
                    "validation": report,
                }
            ),
            "created_at": now,
        }
        self._insert(row)
        return {
            "publication": row,
            "commit": {
                "sha": result.get("commit_sha"),
                "url": result.get("commit_url"),
                "files": result.get("files"),
            },
            "pages": pages_check,
            "provider": self.provider,
            "validation": report,
        }

    def list_recent(self, limit: int = 5) -> list[dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT * FROM publications ORDER BY created_at DESC LIMIT ?",
                (limit,),
            )
            return [dict(r) for r in cur.fetchall()]

    def _insert(self, row: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO publications
                (id, provider, source_dir, commit_sha, pages_url, status, file_count, message, meta_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    row["provider"],
                    row["source_dir"],
                    row["commit_sha"],
                    row["pages_url"],
                    row["status"],
                    row["file_count"],
                    row["message"],
                    row["meta_json"],
                    row["created_at"],
                ),
            )
            self._conn.commit()

    def _get(self, pub_id: str) -> dict[str, Any] | None:
        with self._lock:
            cur = self._conn.execute("SELECT * FROM publications WHERE id = ?", (pub_id,))
            row = cur.fetchone()
            return dict(row) if row else None

    def _get_by_message_key(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            cur = self._conn.execute(
                "SELECT * FROM publications WHERE meta_json LIKE ? ORDER BY created_at DESC LIMIT 1",
                (f'%\"idempotency_key\": \"{key}\"%',),
            )
            row = cur.fetchone()
            return dict(row) if row else None


def _completed_job_workspaces(
    *,
    job_id: str | None = None,
    hint: str = "",
) -> list[dict[str, Any]]:
    """Completed jobs whose workspace contains index.html, newest first."""
    from me3.state.db import connect, database_path

    hint_l = (hint or "").lower().strip()
    jid = (job_id or "").strip()
    out: list[dict[str, Any]] = []
    try:
        conn = connect(database_path())
    except Exception:
        logger.exception("cannot open job db for publish resolve")
        return out
    try:
        if jid:
            rows = conn.execute(
                "SELECT id, specification, workspace_path, status FROM jobs WHERE id = ?",
                (jid,),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, specification, workspace_path, status
                FROM jobs
                WHERE status = 'completed'
                ORDER BY updated_at DESC
                LIMIT 20
                """
            ).fetchall()
        for row in rows:
            ws = Path(str(row["workspace_path"] or "")).expanduser()
            if not ws.is_dir() or not (ws / "index.html").is_file():
                continue
            out.append(
                {
                    "id": row["id"],
                    "specification": str(row["specification"] or ""),
                    "workspace_path": str(ws.resolve()),
                    "status": row["status"],
                }
            )
        if not hint_l:
            return out
        # Tokenize hint so "Edward Hyde" matches specs mentioning both words.
        tokens = [t for t in re.findall(r"[a-z0-9]+", hint_l) if len(t) > 2]
        if not tokens:
            tokens = [hint_l]

        def _score(item: dict[str, Any]) -> int:
            blob = f"{item.get('specification') or ''} {item.get('workspace_path') or ''}".lower()
            return sum(1 for t in tokens if t in blob)

        matched = [i for i in out if _score(i) > 0]
        if matched:
            matched.sort(key=lambda i: (-_score(i),))
            return matched
        # Hint provided but nothing matched — do NOT fall back to an unrelated site.
        return []
    finally:
        conn.close()


_SITE_ROOT_FILES = (
    "README.md",
    "index.html",
    "styles.css",
    "style.css",
    "main.css",
    "app.js",
    "main.js",
)


def _site_files_from_workspace(ws: Path) -> dict[str, str]:
    """Collect root-level site/README files from a job workspace."""
    out: dict[str, str] = {}
    for name in _SITE_ROOT_FILES:
        path = ws / name
        if path.is_file() and path.stat().st_size <= 1_500_000:
            out[name] = path.read_text(encoding="utf-8", errors="replace")
    # Prefer a docs/index.html fallback if root has no index.
    if "index.html" not in out:
        nested = ws / "docs" / "index.html"
        if nested.is_file() and nested.stat().st_size <= 1_500_000:
            out["index.html"] = nested.read_text(encoding="utf-8", errors="replace")
            css = ws / "docs" / "styles.css"
            if css.is_file() and "styles.css" not in out:
                out["styles.css"] = css.read_text(encoding="utf-8", errors="replace")
    return out


def _json(obj: Any) -> str:
    import json

    return json.dumps(obj, default=str)

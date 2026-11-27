"""SQLite storage for MEX4 document sets: chunks with provenance and an FTS5 index.

Only one set is active at a time. Activating a set removes the older sets, so the
database holds the current check-day material and nothing else.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from me3.state.db import apply_migrations, connect, database_path

_STOP = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for", "from", "how",
    "i", "in", "is", "it", "its", "me", "my", "of", "on", "or", "tell", "that", "the", "their",
    "this", "to", "was", "what", "when", "where", "which", "who", "why", "with", "you", "your",
}


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def fts_query(text: str) -> str:
    """Quote each content word and OR them together, so punctuation cannot break MATCH."""
    words = [w for w in re.findall(r"[A-Za-z0-9]+", text or "") if w.lower() not in _STOP]
    seen: list[str] = []
    for w in words:
        if w.lower() not in seen:
            seen.append(w.lower())
    return " OR ".join(f'"{w}"' for w in seen)


class DocumentStore:
    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path or database_path()
        self._lock = threading.RLock()
        self.conn = connect(self.db_path)
        apply_migrations(self.conn)

    def close(self) -> None:
        with self._lock:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass

    # --- ingest writes ---

    def create_set(self, name: str) -> str:
        set_id = str(uuid4())
        now = _utcnow()
        with self._lock:
            self.conn.execute(
                "INSERT INTO document_sets (id, name, status, active, created_at, updated_at) VALUES (?, ?, 'indexing', 0, ?, ?)",
                (set_id, name, now, now),
            )
            self.conn.commit()
        return set_id

    def add_document(self, set_id: str, path: str, fmt: str, nbytes: int, chunks: list[tuple[str, str]]) -> str:
        doc_id = str(uuid4())
        with self._lock:
            self.conn.execute(
                "INSERT INTO documents (id, set_id, path, format, bytes, chunk_count) VALUES (?, ?, ?, ?, ?, ?)",
                (doc_id, set_id, path, fmt, nbytes, len(chunks)),
            )
            for ordinal, (location, text) in enumerate(chunks):
                cur = self.conn.execute(
                    "INSERT INTO doc_chunks (set_id, document_id, ordinal, location, text) VALUES (?, ?, ?, ?, ?)",
                    (set_id, doc_id, ordinal, location, text),
                )
                self.conn.execute(
                    "INSERT INTO doc_fts (text, chunk_id, set_id) VALUES (?, ?, ?)",
                    (text, cur.lastrowid, set_id),
                )
            self.conn.commit()
        return doc_id

    def finish_set(
        self,
        set_id: str,
        *,
        status: str,
        skipped: list[dict[str, str]],
        error: str | None = None,
    ) -> None:
        with self._lock:
            row = self.conn.execute(
                "SELECT (SELECT COUNT(*) FROM documents WHERE set_id = ?) AS files,"
                " (SELECT COUNT(*) FROM doc_chunks WHERE set_id = ?) AS chunks",
                (set_id, set_id),
            ).fetchone()
            self.conn.execute(
                """UPDATE document_sets SET status = ?, file_count = ?, chunk_count = ?,
                   skipped_json = ?, error = ?, updated_at = ? WHERE id = ?""",
                (status, row["files"], row["chunks"], json.dumps(skipped), error, _utcnow(), set_id),
            )
            self.conn.commit()

    def discard_set(self, set_id: str) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM doc_fts WHERE set_id = ?", (set_id,))
            self.conn.execute("DELETE FROM document_sets WHERE id = ?", (set_id,))
            self.conn.commit()

    def activate_set(self, set_id: str) -> None:
        """Make ``set_id`` the only set, active. Older sets and their chunks are removed."""
        with self._lock:
            row = self.conn.execute("SELECT status FROM document_sets WHERE id = ?", (set_id,)).fetchone()
            if not row or row["status"] != "ready":
                raise ValueError("only a ready document set can be activated")
            stale = [r["id"] for r in self.conn.execute("SELECT id FROM document_sets WHERE id != ?", (set_id,))]
            for sid in stale:
                self.conn.execute("DELETE FROM doc_fts WHERE set_id = ?", (sid,))
                self.conn.execute("DELETE FROM document_sets WHERE id = ?", (sid,))
            self.conn.execute("UPDATE document_sets SET active = 1, updated_at = ? WHERE id = ?", (_utcnow(), set_id))
            self.conn.commit()

    def clear_active(self) -> int:
        with self._lock:
            ids = [r["id"] for r in self.conn.execute("SELECT id FROM document_sets")]
            for sid in ids:
                self.conn.execute("DELETE FROM doc_fts WHERE set_id = ?", (sid,))
                self.conn.execute("DELETE FROM document_sets WHERE id = ?", (sid,))
            self.conn.commit()
            return len(ids)

    # --- reads ---

    def get_set(self, set_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM document_sets WHERE id = ?", (set_id,)).fetchone()
            return self._set_dict(row) if row else None

    def active_set(self) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM document_sets WHERE active = 1 AND status = 'ready'").fetchone()
            if not row:
                return None
            data = self._set_dict(row)
            data["documents"] = [
                dict(r)
                for r in self.conn.execute(
                    "SELECT path, format, bytes, chunk_count FROM documents WHERE set_id = ? ORDER BY path",
                    (row["id"],),
                )
            ]
            return data

    def active_summary(self) -> dict[str, Any] | None:
        """Compact view for the system prompt: no file contents."""
        data = self.active_set()
        if not data:
            return None
        return {
            "name": data["name"],
            "file_count": data["file_count"],
            "chunk_count": data["chunk_count"],
            "files": [d["path"] for d in data["documents"][:40]],
            "skipped": len(data["skipped"]),
        }

    def search(self, query: str, *, limit: int = 5, max_chars: int = 900) -> list[dict[str, Any]]:
        q = fts_query(query)
        if not q:
            return []
        with self._lock:
            active = self.conn.execute("SELECT id FROM document_sets WHERE active = 1 AND status = 'ready'").fetchone()
            if not active:
                return []
            rows = self.conn.execute(
                """
                SELECT c.id AS chunk_id, d.path AS file, d.format AS format, c.location AS location,
                       c.ordinal AS ordinal, c.text AS text, bm25(doc_fts) AS score
                FROM doc_fts
                JOIN doc_chunks c ON c.id = doc_fts.chunk_id
                JOIN documents d ON d.id = c.document_id
                WHERE doc_fts MATCH ? AND doc_fts.set_id = ?
                ORDER BY score
                LIMIT ?
                """,
                (q, active["id"], int(limit)),
            ).fetchall()
        return [
            {
                "chunk_id": r["chunk_id"],
                "file": r["file"],
                "format": r["format"],
                "location": r["location"],
                "score": round(-float(r["score"]), 3),
                "text": r["text"][:max_chars],
                "truncated": len(r["text"]) > max_chars,
            }
            for r in rows
        ]

    def read(self, file: str, *, location: str = "", max_chars: int = 4000) -> dict[str, Any]:
        """Return text from one document. ``location`` filters chunks by substring."""
        needle = (file or "").strip().lower()
        with self._lock:
            active = self.conn.execute("SELECT id FROM document_sets WHERE active = 1 AND status = 'ready'").fetchone()
            if not active:
                return {"found": False, "reason": "no document set is loaded"}
            docs = self.conn.execute(
                "SELECT id, path FROM documents WHERE set_id = ?", (active["id"],)
            ).fetchall()
            matches = [d for d in docs if needle and (needle == d["path"].lower() or d["path"].lower().endswith("/" + needle) or needle in d["path"].lower())]
            if not matches:
                return {"found": False, "reason": "no document matches that name", "files": [d["path"] for d in docs][:60]}
            if len(matches) > 1:
                exact = [d for d in matches if d["path"].lower().split("/")[-1] == needle]
                if len(exact) == 1:
                    matches = exact
                else:
                    return {"found": False, "reason": "several documents match; name one exactly", "files": [d["path"] for d in matches][:20]}
            doc = matches[0]
            chunks = self.conn.execute(
                "SELECT location, text FROM doc_chunks WHERE document_id = ? ORDER BY ordinal", (doc["id"],)
            ).fetchall()
        loc = (location or "").strip().lower()
        if loc:
            picked = [c for c in chunks if loc in c["location"].lower()]
            if not picked:
                return {"found": True, "file": doc["path"], "reason": "no section matches that location", "locations": [c["location"] for c in chunks][:80]}
        else:
            picked = chunks
        out, used = [], 0
        for c in picked:
            block = f"[{c['location']}]\n{c['text']}"
            if used + len(block) > max_chars and out:
                break
            out.append(block)
            used += len(block)
        return {
            "found": True,
            "file": doc["path"],
            "text": "\n\n".join(out)[:max_chars],
            "sections_returned": len(out),
            "sections_total": len(picked),
            "truncated": len(out) < len(picked),
        }

    @staticmethod
    def _set_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "status": row["status"],
            "active": bool(row["active"]),
            "file_count": row["file_count"],
            "chunk_count": row["chunk_count"],
            "skipped": json.loads(row["skipped_json"] or "[]"),
            "error": row["error"],
            "created_at": row["created_at"],
        }

"""SQLite storage for MEX4 document sets: chunks with provenance and an FTS5 index.

Sized for check-day material of about 1 GB zipped:

- ``doc_fts`` is an external-content FTS5 index over ``doc_chunks`` (text stored once).
- Writes are batched in one transaction and the database runs in WAL mode, so the
  voice pipeline can search a set while it is still being indexed.
- Only one set exists as the active set. Activating a set removes the older sets.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import uuid4

from me3.state.db import apply_migrations, connect, database_path

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for", "from", "how",
    "i", "in", "is", "it", "its", "me", "my", "of", "on", "or", "tell", "that", "the", "their",
    "this", "to", "was", "what", "when", "where", "which", "who", "why", "with", "you", "your",
}
_STOP = STOPWORDS
_ACTIVE = "active = 1 AND status IN ('ready', 'indexing')"
_RRF_K = 60


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def content_terms(text: str) -> list[str]:
    """Distinct lowercase content words (stopwords removed), in first-seen order."""
    seen: list[str] = []
    for w in re.findall(r"[A-Za-z0-9]+", text or ""):
        lw = w.lower()
        if lw not in STOPWORDS and lw not in seen:
            seen.append(lw)
    return seen


def fts_query(text: str) -> str:
    """Quote each content word and OR them together, so punctuation cannot break MATCH."""
    return " OR ".join(f'"{w}"' for w in content_terms(text))


def coverage(terms: list[str], text: str) -> float:
    """Fraction of ``terms`` found in ``text`` (prefix match, so plurals and tenses count)."""
    if not terms:
        return 1.0
    low = (text or "").lower()
    hit = sum(1 for t in terms if t[: max(4, len(t) - 2)] in low)
    return hit / len(terms)


class DocumentStore:
    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path or database_path()
        self._lock = threading.RLock()
        self.conn = connect(self.db_path)
        # WAL lets searches read while an ingest writes; NORMAL sync is safe in WAL and fast.
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA synchronous = NORMAL")
        self.conn.execute("PRAGMA cache_size = -65536")
        apply_migrations(self.conn)
        self._summary_cache: tuple[tuple[str, int, str], dict[str, Any]] | None = None

    def close(self) -> None:
        with self._lock:
            try:
                self.conn.close()
            except sqlite3.Error:
                pass

    # --- ingest writes ---

    def create_set(self, name: str, *, expected_files: int = 0, activate: bool = False) -> str:
        """Start a set. ``activate=True`` replaces the active set now so it is searchable
        while it indexes."""
        set_id = str(uuid4())
        now = _utcnow()
        with self._lock:
            if activate:
                self._purge_all_locked()
            self.conn.execute(
                """INSERT INTO document_sets (id, name, status, active, expected_files, created_at, updated_at)
                   VALUES (?, ?, 'indexing', ?, ?, ?, ?)""",
                (set_id, name, 1 if activate else 0, expected_files, now, now),
            )
            self.conn.commit()
        return set_id

    def add_document(
        self,
        set_id: str,
        path: str,
        fmt: str,
        nbytes: int,
        chunks: list[tuple[str, str]],
        *,
        commit: bool = True,
    ) -> str:
        """Store one document and its chunks. With ``commit=False`` the caller batches."""
        doc_id = str(uuid4())
        with self._lock:
            if not self.conn.in_transaction:
                self.conn.execute("BEGIN IMMEDIATE")
            base = self.conn.execute("SELECT COALESCE(MAX(id), 0) FROM doc_chunks").fetchone()[0]
            self.conn.execute(
                "INSERT INTO documents (id, set_id, path, format, bytes, chunk_count) VALUES (?, ?, ?, ?, ?, ?)",
                (doc_id, set_id, path, fmt, nbytes, len(chunks)),
            )
            rows = [
                (base + i + 1, set_id, doc_id, i, location, text)
                for i, (location, text) in enumerate(chunks)
            ]
            self.conn.executemany(
                "INSERT INTO doc_chunks (id, set_id, document_id, ordinal, location, text) VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
            self.conn.executemany(
                "INSERT INTO doc_fts (rowid, text) VALUES (?, ?)",
                [(r[0], r[5]) for r in rows],
            )
            if commit:
                self.conn.commit()
        return doc_id

    def commit(self) -> None:
        with self._lock:
            if self.conn.in_transaction:
                self.conn.commit()

    def finish_set(
        self,
        set_id: str,
        *,
        status: str,
        skipped: list[dict[str, str]],
        error: str | None = None,
    ) -> None:
        with self._lock:
            if self.conn.in_transaction:
                self.conn.commit()
            row = self.conn.execute(
                "SELECT COUNT(*) AS files, COALESCE(SUM(chunk_count), 0) AS chunks FROM documents WHERE set_id = ?",
                (set_id,),
            ).fetchone()
            self.conn.execute(
                """UPDATE document_sets SET status = ?, file_count = ?, chunk_count = ?,
                   skipped_json = ?, error = ?, updated_at = ? WHERE id = ?""",
                (status, row["files"], row["chunks"], json.dumps(skipped), error, _utcnow(), set_id),
            )
            self.conn.commit()

    def recover_interrupted(self) -> int:
        """A set left 'indexing' by a crash keeps what was indexed and becomes searchable as ready.
        Call once at server start, before any ingest runs in this process."""
        with self._lock:
            cur = self.conn.execute(
                """UPDATE document_sets SET status = 'ready', error = 'indexing was interrupted; partial set',
                   file_count = (SELECT COUNT(*) FROM documents WHERE set_id = document_sets.id),
                   chunk_count = (SELECT COALESCE(SUM(chunk_count), 0) FROM documents WHERE set_id = document_sets.id)
                   WHERE status = 'indexing'"""
            )
            self.conn.commit()
            return cur.rowcount

    def _purge_set_locked(self, set_id: str) -> None:
        """Remove a set. External-content FTS needs its rows deleted through the index first."""
        if self.conn.in_transaction:
            self.conn.commit()
        self.conn.execute(
            "INSERT INTO doc_fts (doc_fts, rowid, text) SELECT 'delete', id, text FROM doc_chunks WHERE set_id = ?",
            (set_id,),
        )
        self.conn.execute("DELETE FROM document_sets WHERE id = ?", (set_id,))
        self.conn.commit()

    def _purge_all_locked(self) -> int:
        if self.conn.in_transaction:
            self.conn.commit()
        ids = [r["id"] for r in self.conn.execute("SELECT id FROM document_sets")]
        if ids:
            self.conn.execute("INSERT INTO doc_fts (doc_fts) VALUES ('delete-all')")
            self.conn.execute("DELETE FROM document_sets")
            self.conn.commit()
        self._summary_cache = None
        return len(ids)

    def discard_set(self, set_id: str) -> None:
        with self._lock:
            self._purge_set_locked(set_id)
            self._summary_cache = None

    def activate_set(self, set_id: str) -> None:
        """Make ``set_id`` the only set, active. Older sets and their chunks are removed."""
        with self._lock:
            row = self.conn.execute("SELECT status FROM document_sets WHERE id = ?", (set_id,)).fetchone()
            if not row or row["status"] not in ("ready", "indexing"):
                raise ValueError("only a ready or indexing document set can be activated")
            for r in self.conn.execute("SELECT id FROM document_sets WHERE id != ?", (set_id,)).fetchall():
                self._purge_set_locked(r["id"])
            self.conn.execute("UPDATE document_sets SET active = 1, updated_at = ? WHERE id = ?", (_utcnow(), set_id))
            self.conn.commit()
            self._summary_cache = None

    def clear_active(self) -> int:
        with self._lock:
            return self._purge_all_locked()

    # --- reads ---

    def get_set(self, set_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self.conn.execute("SELECT * FROM document_sets WHERE id = ?", (set_id,)).fetchone()
            return self._set_dict(row) if row else None

    def _active_row(self) -> sqlite3.Row | None:
        return self.conn.execute(f"SELECT * FROM document_sets WHERE {_ACTIVE}").fetchone()

    def active_set(self, *, documents_limit: int = 200) -> dict[str, Any] | None:
        with self._lock:
            row = self._active_row()
            if not row:
                return None
            data = self._set_dict(row)
            live = self.conn.execute(
                "SELECT COUNT(*) AS files, COALESCE(SUM(chunk_count), 0) AS chunks FROM documents WHERE set_id = ?",
                (row["id"],),
            ).fetchone()
            data["file_count"], data["chunk_count"] = live["files"], live["chunks"]
            data["expected_files"] = row["expected_files"]
            data["documents"] = [
                dict(r)
                for r in self.conn.execute(
                    "SELECT path, format, bytes, chunk_count FROM documents WHERE set_id = ? ORDER BY path LIMIT ?",
                    (row["id"], int(documents_limit)),
                )
            ]
            return data

    def active_summary(self) -> dict[str, Any] | None:
        """Compact view for the system prompt: counts, formats, top-level folders. No file names."""
        with self._lock:
            row = self._active_row()
            if not row:
                return None
            files = self.conn.execute("SELECT COUNT(*) FROM documents WHERE set_id = ?", (row["id"],)).fetchone()[0]
            key = (row["id"], files, row["status"])
            if self._summary_cache and self._summary_cache[0] == key:
                return dict(self._summary_cache[1])
            formats = Counter()
            folders: Counter[str] = Counter()
            for r in self.conn.execute("SELECT path, format FROM documents WHERE set_id = ?", (row["id"],)):
                formats[r["format"]] += 1
                parts = PurePosixPath(r["path"]).parts
                if len(parts) > 1:
                    folders[parts[0]] += 1
            summary = {
                "name": row["name"],
                "status": row["status"],
                "file_count": files,
                "expected_files": row["expected_files"],
                "chunk_count": self.conn.execute(
                    "SELECT COALESCE(SUM(chunk_count), 0) FROM documents WHERE set_id = ?", (row["id"],)
                ).fetchone()[0],
                "formats": dict(formats),
                "folders": [f for f, _ in folders.most_common(15)],
                "skipped": len(json.loads(row["skipped_json"] or "[]")),
            }
            self._summary_cache = (key, summary)
            return dict(summary)

    def search(self, query: str, *, limit: int = 5, max_chars: int = 900) -> list[dict[str, Any]]:
        q = fts_query(query)
        if not q:
            return []
        with self._lock:
            active = self._active_row()
            if not active:
                return []
            rows = self.conn.execute(
                """
                SELECT c.id AS chunk_id, d.path AS file, d.format AS format, c.location AS location,
                       c.text AS text, bm25(doc_fts) AS score
                FROM doc_fts
                JOIN doc_chunks c ON c.id = doc_fts.rowid
                JOIN documents d ON d.id = c.document_id
                WHERE doc_fts MATCH ? AND c.set_id = ?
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

    def search_multi(
        self, queries: list[str], *, limit: int = 5, max_chars: int = 900
    ) -> list[dict[str, Any]]:
        """Search several phrasings and merge by reciprocal-rank fusion.

        A passage found by more than one phrasing ranks higher, which suits a model that
        tries synonyms or a corrected name alongside the literal words.
        """
        queries = [q for q in dict.fromkeys(q.strip() for q in queries if q and q.strip())]
        if len(queries) <= 1:
            return self.search(queries[0], limit=limit, max_chars=max_chars) if queries else []
        pool = max(limit * 2, 10)
        fused: dict[int, float] = {}
        best: dict[int, dict[str, Any]] = {}
        for q in queries:
            for rank, hit in enumerate(self.search(q, limit=pool, max_chars=max_chars)):
                fused[hit["chunk_id"]] = fused.get(hit["chunk_id"], 0.0) + 1.0 / (_RRF_K + rank + 1)
                best.setdefault(hit["chunk_id"], hit)
        ordered = sorted(fused, key=lambda cid: fused[cid], reverse=True)[:limit]
        out = []
        for cid in ordered:
            hit = dict(best[cid])
            hit["score"] = round(fused[cid] * 100, 3)
            out.append(hit)
        return out

    def read(self, file: str, *, location: str = "", max_chars: int = 4000) -> dict[str, Any]:
        """Return text from one document. ``location`` filters chunks by substring."""
        needle = (file or "").strip().lower()
        with self._lock:
            active = self._active_row()
            if not active:
                return {"found": False, "reason": "no document set is loaded"}
            if not needle:
                return {"found": False, "reason": "no document name given"}
            esc = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            matches = self.conn.execute(
                """SELECT id, path FROM documents WHERE set_id = ?
                   AND (lower(path) = ? OR lower(path) LIKE ? ESCAPE '\\' OR lower(path) LIKE ? ESCAPE '\\')
                   ORDER BY path LIMIT 25""",
                (active["id"], needle, "%/" + esc, "%" + esc + "%"),
            ).fetchall()
            if not matches:
                names = self.conn.execute(
                    "SELECT path FROM documents WHERE set_id = ? ORDER BY path LIMIT 60", (active["id"],)
                ).fetchall()
                return {"found": False, "reason": "no document matches that name", "files": [r["path"] for r in names]}
            if len(matches) > 1:
                exact = [d for d in matches if d["path"].lower().split("/")[-1] == needle or d["path"].lower() == needle]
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
            "expected_files": row["expected_files"],
            "skipped": json.loads(row["skipped_json"] or "[]"),
            "error": row["error"],
            "created_at": row["created_at"],
        }

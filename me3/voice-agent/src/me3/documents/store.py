"""SQLite storage for MEX4 document sets: chunks with provenance and an FTS5 index.

Sized for check-day material of about 1 GB zipped:

- ``doc_fts`` is an external-content FTS5 index over ``doc_chunks`` (text stored once).
- Writes are batched in one transaction and the database runs in WAL mode, so the
  voice pipeline can search a set while it is still being indexed.
- Only one set exists as the active set. Activating a set removes the older sets.
"""

from __future__ import annotations

import json
import math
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
_COVERAGE_WEIGHT = 2.0
_COMMON_DF = 3000  # a word in this many sections or more is 'common' for candidate selection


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


def _counts_as_user_skip(entry: dict[str, Any] | None) -> bool:
    """True for skips worth showing in the Documents UI summary."""
    if not entry:
        return False
    reason = str(entry.get("reason") or "")
    path = str(entry.get("path") or "").replace("\\", "/")
    if reason.startswith("note:"):
        return False
    if reason == "hidden or system file":
        return False
    parts = [p for p in path.split("/") if p]
    if any(p == "__MACOSX" or p.startswith("._") for p in parts):
        return False
    return True


def fts_query(text: str) -> str:
    """Quote each content word and OR them together, so punctuation cannot break MATCH."""
    return " OR ".join(f'"{w}"' for w in content_terms(text))


def term_pattern(term: str) -> re.Pattern[str]:
    """Word-boundary match for a term. Codes and numbers must match whole; plain words match
    as a prefix of their stem, so plurals and tenses count ('service' finds 'services')."""
    if any(ch.isdigit() for ch in term):
        return re.compile(r"\b" + re.escape(term) + r"\b")
    return re.compile(r"\b" + re.escape(term[: max(4, len(term) - 2)]))


def coverage(terms: list[str], text: str) -> float:
    """Fraction of ``terms`` found in ``text``."""
    if not terms:
        return 1.0
    low = (text or "").lower()
    return sum(1 for t in terms if term_pattern(t).search(low)) / len(terms)


def _rerank(
    hits: list[dict[str, Any]],
    rows: list[sqlite3.Row],
    terms: list[str],
    freq: dict[str, int],
    total: int,
) -> list[dict[str, Any]]:
    """Blend bm25 with rare-term coverage. bm25 length-normalizes, so a short passage with
    some of the words can outrank the passage holding all of them, including the one rare
    word (a code, a name) that identifies what the owner asked about. Coverage weighted by
    inverse document frequency restores that."""
    if len(hits) < 2:
        return hits
    idf = {t: math.log((total + 1) / (max(freq.get(t, 0), 1) + 0.5)) for t in terms if freq.get(t, 0) > 0}
    if not idf:
        return hits
    full = sum(idf.values())
    patterns = {t: term_pattern(t) for t in idf}
    bm = [h["score"] for h in hits]
    top = max(bm) or 1.0
    scored = []
    for h, r in zip(hits, rows):
        low = f"{r['file']} {r['text']}".lower()
        cov = sum(w for t, w in idf.items() if patterns[t].search(low)) / full
        scored.append((h["score"] / top + _COVERAGE_WEIGHT * cov, h))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [h for _s, h in scored]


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
        """Compact view for the system prompt: counts, formats, folders.

        Large check-day sets omit paths (thousands of names are noise). Small ready
        sets include basenames so the agent can answer "what files are loaded?"
        without a separate tool call.
        """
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
            paths: list[str] = []
            for r in self.conn.execute(
                "SELECT path, format FROM documents WHERE set_id = ? ORDER BY path",
                (row["id"],),
            ):
                formats[r["format"]] += 1
                parts = PurePosixPath(r["path"]).parts
                if len(parts) > 1:
                    folders[parts[0]] += 1
                paths.append(str(r["path"]))
            # Cosmetic skips (OCR notes, macOS __MACOSX/._* junk) stay in DB for logs
            # but must not inflate the Documents UI "N skipped" count.
            raw_skipped = json.loads(row["skipped_json"] or "[]")
            real_skipped = [s for s in raw_skipped if _counts_as_user_skip(s)]
            summary: dict[str, Any] = {
                "name": row["name"],
                "status": row["status"],
                "file_count": files,
                "expected_files": row["expected_files"],
                "chunk_count": self.conn.execute(
                    "SELECT COALESCE(SUM(chunk_count), 0) FROM documents WHERE set_id = ?", (row["id"],)
                ).fetchone()[0],
                "formats": dict(formats),
                "folders": [f for f, _ in folders.most_common(15)],
                "skipped": len(real_skipped),
            }
            # Ready + small: expose basenames in the prompt. Large / still-indexing sets
            # stay path-free here; use doc_list for an explicit inventory.
            if row["status"] == "ready" and 0 < files <= 24:
                summary["files"] = [PurePosixPath(p).name for p in paths]
            self._summary_cache = (key, summary)
            return dict(summary)

    def list_files(self, *, limit: int = 200) -> dict[str, Any]:
        """Return paths in the active set (for doc_list / inventory questions)."""
        with self._lock:
            row = self._active_row()
            if not row:
                return {"loaded": False, "files": [], "file_count": 0}
            limit = max(1, min(int(limit or 200), 500))
            docs = [
                {
                    "path": r["path"],
                    "name": PurePosixPath(r["path"]).name,
                    "format": r["format"],
                    "bytes": r["bytes"],
                    "chunk_count": r["chunk_count"],
                }
                for r in self.conn.execute(
                    "SELECT path, format, bytes, chunk_count FROM documents WHERE set_id = ? ORDER BY path LIMIT ?",
                    (row["id"], limit),
                )
            ]
            total = self.conn.execute(
                "SELECT COUNT(*) FROM documents WHERE set_id = ?", (row["id"],)
            ).fetchone()[0]
            return {
                "loaded": True,
                "document_set": row["name"],
                "status": row["status"],
                "file_count": total,
                "files": docs,
                "truncated": total > len(docs),
            }

    def _doc_freq(self, term: str) -> int:
        """Number of sections containing ``term``, counted only up to ``_COMMON_DF``."""
        return self.conn.execute(
            "SELECT count(*) FROM (SELECT 1 FROM doc_fts WHERE doc_fts MATCH ? LIMIT ?)",
            (f'"{term}"', _COMMON_DF),
        ).fetchone()[0]

    def _match_expression(self, terms: list[str]) -> tuple[list[str], dict[str, int]]:
        """FTS expressions to try, best first. Scoring every section that contains an everyday
        word costs hundreds of milliseconds on a big index, so candidates come from the
        selective words and bm25 still ranks them with all words. Words that occur nowhere
        are dropped; all-common queries try the conjunction before the full disjunction."""
        freq = {t: self._doc_freq(t) for t in terms}
        present = [t for t in terms if freq[t] > 0]
        if not present:
            return [], freq
        quoted = {t: f'"{t}"' for t in present}
        everything = " OR ".join(quoted.values())
        selective = [t for t in present if freq[t] < _COMMON_DF]
        if not selective:
            return ([" AND ".join(quoted.values()), everything] if len(present) > 1 else [everything]), freq
        if len(selective) == len(present):
            return [everything], freq
        return [f"({' OR '.join(quoted[t] for t in selective)}) AND ({everything})"], freq

    def search(self, query: str, *, limit: int = 5, max_chars: int = 900) -> list[dict[str, Any]]:
        terms = content_terms(query)
        if not terms:
            return []
        with self._lock:
            active = self._active_row()
            if not active:
                return []
            rows: list[sqlite3.Row] = []
            exprs, freq = self._match_expression(terms)
            pool = max(int(limit) * 40, 200)
            for q in exprs:
                rows = self._run_match(q, active["id"], pool)
                if len(rows) >= min(limit, 3):
                    break
            total = self.conn.execute("SELECT COALESCE(MAX(id), 1) FROM doc_chunks").fetchone()[0]
            hits = self._hits(rows, max_chars)
            ranked = _rerank(hits, rows, terms, freq, total)[: int(limit)]
            return self._stitch_neighbors(ranked, max_chars=max_chars)

    def _run_match(self, q: str, set_id: str, limit: int) -> list[sqlite3.Row]:
        # FTS first, then join in that order (CROSS JOIN pins it, +set_id keeps the planner off the
        # set_id index): a plain JOIN lets SQLite scan every chunk and re-run the MATCH per row,
        # which is quadratic on a large index (minutes, not milliseconds).
        return self.conn.execute(
            """
            WITH m AS MATERIALIZED (
                SELECT rowid AS id, bm25(doc_fts) AS score FROM doc_fts
                WHERE doc_fts MATCH ? ORDER BY score LIMIT ?
            )
            SELECT c.id AS chunk_id, c.document_id AS document_id, c.ordinal AS ordinal,
                   d.path AS file, d.format AS format, c.location AS location,
                   c.text AS text, m.score AS score
            FROM m
            CROSS JOIN doc_chunks c ON c.id = m.id
            CROSS JOIN documents d ON d.id = c.document_id
            WHERE +c.set_id = ?
            ORDER BY m.score
            LIMIT ?
            """,
            (q, max(int(limit) * 40, 200), set_id, int(limit)),
        ).fetchall()

    @staticmethod
    def _hits(rows: list[sqlite3.Row], max_chars: int) -> list[dict[str, Any]]:
        return [
            {
                "chunk_id": r["chunk_id"],
                "document_id": r["document_id"],
                "ordinal": int(r["ordinal"]),
                "file": r["file"],
                "format": r["format"],
                "location": r["location"],
                "score": round(-float(r["score"]), 3),
                "text": r["text"][:max_chars],
                "truncated": len(r["text"]) > max_chars,
            }
            for r in rows
        ]

    def _stitch_neighbors(
        self, hits: list[dict[str, Any]], *, max_chars: int
    ) -> list[dict[str, Any]]:
        """Attach ±1 ordinal from the same file so entity headers stay with their bodies.

        Directory / curriculum rows often split across pack() boundaries: the branch title
        and code land in chunk N, staff/POS (or prerequisites) in chunk N+1. Without the
        neighbor, the model invents a name for correct figures (e.g. PHB-5524 → wrong store).
        """
        if not hits:
            return hits
        # Center chunk stays intact; neighbors fill the remaining budget.
        budget = max(int(max_chars), min(int(max_chars) * 2, 1800))
        out: list[dict[str, Any]] = []
        with self._lock:
            for hit in hits:
                doc_id = hit.get("document_id")
                ordinal = hit.get("ordinal")
                if doc_id is None or ordinal is None:
                    out.append(hit)
                    continue
                neighbors = self.conn.execute(
                    """
                    SELECT ordinal, location, text FROM doc_chunks
                    WHERE document_id = ? AND ordinal BETWEEN ? AND ?
                    ORDER BY ordinal
                    """,
                    (doc_id, int(ordinal) - 1, int(ordinal) + 1),
                ).fetchall()
                by_ord = {int(r["ordinal"]): r for r in neighbors}
                center = by_ord.get(int(ordinal))
                if center is None:
                    out.append(hit)
                    continue
                center_text = str(center["text"] or "")
                prev = by_ord.get(int(ordinal) - 1)
                nxt = by_ord.get(int(ordinal) + 1)
                remain = max(0, budget - len(center_text) - 2)
                prev_take = remain // 2 if prev and nxt else remain
                next_take = remain - prev_take
                prev_text = ""
                next_text = ""
                locs = [str(center["location"] or hit.get("location") or "")]
                if prev and prev_take > 0:
                    raw = str(prev["text"] or "")
                    prev_text = raw[-prev_take:] if len(raw) > prev_take else raw
                    locs.insert(0, str(prev["location"] or ""))
                if nxt and next_take > 0:
                    raw = str(nxt["text"] or "")
                    next_text = raw[:next_take] if len(raw) > next_take else raw
                    locs.append(str(nxt["location"] or ""))
                pieces = [p for p in (prev_text, center_text, next_text) if p]
                merged = "\n".join(pieces)
                stitched = dict(hit)
                stitched["text"] = merged[:budget]
                stitched["truncated"] = len(merged) > budget or bool(hit.get("truncated"))
                # Dedupe identical location labels while preserving order.
                seen_loc: list[str] = []
                for loc in locs:
                    if loc and loc not in seen_loc:
                        seen_loc.append(loc)
                if len(seen_loc) > 1:
                    stitched["location"] = f"{seen_loc[0]} … {seen_loc[-1]}"
                # Drop internal join keys from the tool payload.
                stitched.pop("document_id", None)
                stitched.pop("ordinal", None)
                out.append(stitched)
        return out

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

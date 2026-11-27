"""Zip ingest for MEX4 document sets. The zip is untrusted input.

Rejected for the whole upload: unsafe member paths (absolute, drive letters, ``..``),
too many members, total uncompressed size over the cap, or a suspicious compression
ratio (zip bomb). Skipped per member, with a reason: symlinks, hidden or system files,
nested archives, unsupported or legacy formats, members over the per-file cap, and
files with no extractable text. Nothing is written to disk except the upload itself;
document text is parsed in memory and stored in SQLite.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from uuid import uuid4

from me3.config import DocumentsConfig
from me3.documents.extract import extract, format_for, pack
from me3.documents.store import DocumentStore

logger = logging.getLogger("me3.documents.ingest")

_NESTED = (".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".rar", ".7z")
_MIN_RATIO_CHECK_BYTES = 10 * 1024 * 1024


class IngestRejected(ValueError):
    """The whole archive is refused; the message is safe to show the owner."""


@dataclass
class _Member:
    name: str
    size: int


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0o170000
    return mode == 0o120000


def _check_member_path(name: str) -> None:
    if "\\" in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise IngestRejected(f"unsafe path in archive: {name!r}")
    if any(part == ".." for part in PurePosixPath(name).parts):
        raise IngestRejected(f"unsafe path in archive: {name!r}")


def plan_members(zf: zipfile.ZipFile, cfg: DocumentsConfig) -> tuple[list[_Member], list[dict[str, str]]]:
    """Validate every member. Returns (members to read, skipped with reasons)."""
    infos = [i for i in zf.infolist() if not i.is_dir()]
    if len(infos) > cfg.max_members:
        raise IngestRejected(f"archive has {len(infos)} files; the limit is {cfg.max_members}")
    total = sum(i.file_size for i in infos)
    if total > cfg.max_uncompressed_mb * 1024 * 1024:
        raise IngestRejected(f"archive expands to {total // (1024 * 1024)} MB; the limit is {cfg.max_uncompressed_mb} MB")

    keep: list[_Member] = []
    skipped: list[dict[str, str]] = []
    for info in infos:
        _check_member_path(info.filename)
        if info.file_size >= _MIN_RATIO_CHECK_BYTES and info.compress_size > 0:
            if info.file_size / info.compress_size > cfg.max_compression_ratio:
                raise IngestRejected(f"suspicious compression ratio in {info.filename!r}")
        name = info.filename
        parts = PurePosixPath(name).parts
        if _is_symlink(info):
            skipped.append({"path": name, "reason": "symlink ignored"})
            continue
        if any(p.startswith(".") or p == "__MACOSX" for p in parts):
            skipped.append({"path": name, "reason": "hidden or system file"})
            continue
        if name.lower().endswith(_NESTED):
            skipped.append({"path": name, "reason": "nested archive not extracted"})
            continue
        if info.file_size > cfg.max_member_mb * 1024 * 1024:
            skipped.append({"path": name, "reason": f"larger than {cfg.max_member_mb} MB"})
            continue
        fmt, reason = format_for(name)
        if fmt is None:
            skipped.append({"path": name, "reason": reason or "unsupported"})
            continue
        keep.append(_Member(name=name, size=info.file_size))
    return keep, skipped


def ingest_zip(
    store: DocumentStore,
    zip_path: Path,
    *,
    name: str,
    cfg: DocumentsConfig,
    progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Index a zip as a new document set. Returns the set summary; activation is separate."""
    emit = progress or (lambda _p: None)
    if not zipfile.is_zipfile(zip_path):
        raise IngestRejected("upload is not a zip archive")
    t0 = time.monotonic()
    with zipfile.ZipFile(zip_path) as zf:
        members, skipped = plan_members(zf, cfg)
        set_id = store.create_set(name)
        emit({"state": "indexing", "set_id": set_id, "done": 0, "total": len(members), "current": ""})
        chunk_total = 0
        indexed_files = 0
        try:
            for i, member in enumerate(members, 1):
                emit({"state": "indexing", "set_id": set_id, "done": i - 1, "total": len(members), "current": member.name})
                fmt, _ = format_for(member.name)
                try:
                    data = zf.read(member.name)
                    res = extract(fmt or "", data, chunk_chars=cfg.chunk_chars)
                except Exception as exc:  # noqa: BLE001 - one bad file must not fail the set
                    logger.warning("could not read %s: %s", member.name, exc)
                    skipped.append({"path": member.name, "reason": f"could not read: {str(exc)[:160]}"})
                    continue
                for note in res.notes:
                    skipped.append({"path": member.name, "reason": f"note: {note}"})
                chunks = pack(res.items, cfg.chunk_chars)
                if not chunks:
                    skipped.append({"path": member.name, "reason": "no extractable text"})
                    continue
                chunk_total += len(chunks)
                if chunk_total > cfg.max_chunks:
                    raise IngestRejected(f"document set exceeds {cfg.max_chunks} sections")
                store.add_document(set_id, member.name, fmt or "", member.size, chunks)
                indexed_files += 1
            emit({"state": "indexing", "set_id": set_id, "done": len(members), "total": len(members), "current": ""})
            ready = indexed_files > 0
            store.finish_set(
                set_id,
                status="ready" if ready else "failed",
                skipped=skipped,
                error=None if ready else "no readable documents in the archive",
            )
        except Exception as exc:
            store.discard_set(set_id)
            raise IngestRejected(str(exc)) from exc
    summary = store.get_set(set_id) or {}
    summary["seconds"] = round(time.monotonic() - t0, 2)
    return summary


class IngestJobs:
    """Runs one ingest at a time in a background thread and keeps its progress."""

    def __init__(
        self,
        store: DocumentStore,
        cfg: DocumentsConfig,
        uploads_dir: Path,
        on_event: Callable[[dict[str, Any]], None] | None = None,
    ):
        self.store = store
        self.cfg = cfg
        self.uploads_dir = uploads_dir
        self.on_event = on_event or (lambda _e: None)
        self._lock = threading.Lock()
        self._job: dict[str, Any] | None = None

    def status(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._job) if self._job else None

    def busy(self) -> bool:
        job = self.status()
        return bool(job and job["state"] in ("queued", "indexing"))

    def submit(self, upload: Path, name: str) -> dict[str, Any]:
        job_id = str(uuid4())
        with self._lock:
            if self._job and self._job["state"] in ("queued", "indexing"):
                upload.unlink(missing_ok=True)
                raise IngestRejected("another document set is still indexing")
            self._job = {"id": job_id, "state": "queued", "name": name, "done": 0, "total": 0, "current": "", "set_id": None, "error": None, "skipped": []}
        threading.Thread(target=self._run, args=(job_id, upload, name), name="doc-ingest", daemon=True).start()
        return self.status() or {}

    def _update(self, **fields: Any) -> None:
        with self._lock:
            if self._job:
                self._job.update(fields)
            snap = dict(self._job) if self._job else {}
        self.on_event({"type": "documents", **snap})

    def _run(self, job_id: str, upload: Path, name: str) -> None:
        try:
            def progress(p: dict[str, Any]) -> None:
                self._update(state=p["state"], done=p["done"], total=p["total"], current=p["current"], set_id=p["set_id"])

            summary = ingest_zip(self.store, upload, name=name, cfg=self.cfg, progress=progress)
            if summary.get("status") == "ready":
                self.store.activate_set(summary["id"])
                self._update(state="ready", set_id=summary["id"], skipped=summary.get("skipped", []), current="")
            else:
                self.store.discard_set(summary["id"])
                self._update(state="failed", error=summary.get("error") or "indexing failed", skipped=summary.get("skipped", []), current="")
        except IngestRejected as exc:
            self._update(state="failed", error=str(exc), current="")
        except Exception as exc:  # noqa: BLE001 - surface any unexpected failure to the UI
            logger.exception("document ingest failed")
            self._update(state="failed", error=f"internal error: {type(exc).__name__}", current="")
        finally:
            upload.unlink(missing_ok=True)

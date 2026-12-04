"""Zip ingest for MEX4 document sets. The zip is untrusted input.

Rejected for the whole upload: unsafe member paths (absolute, drive letters, ``..``),
too many members, total uncompressed size over the cap, or a suspicious compression
ratio (zip bomb). Skipped per member, with a reason: symlinks, hidden or system files,
nested archives, unsupported or legacy formats, members over the per-file cap, and
files with no extractable text. Nothing is written to disk except the upload itself;
document text is parsed in memory and stored in SQLite.

Sized for about 1 GB zipped: members are extracted in parallel worker processes (spawned,
so a crashing parser cannot take the server down), results are written in batched
transactions, and the set is searchable while it is still indexing.
"""

from __future__ import annotations

import logging
import multiprocessing
import os
import re
import threading
import time
import zipfile
from collections import deque
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Callable
from uuid import uuid4

from me3.config import DocumentsConfig
from me3.documents.extract import format_for
from me3.documents.media import MediaOptions
from me3.documents.store import DocumentStore
from me3.documents.worker import close_zips, process_member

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


def clean_upload_path(name: str) -> str:
    """Normalize a browser-supplied relative path for packing into a zip. Rejects anything
    that could escape the archive; the zip is validated again at ingest."""
    cleaned = (name or "").replace("\\", "/").strip().lstrip("/")
    parts = [p for p in PurePosixPath(cleaned).parts if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts) or re.match(r"^[A-Za-z]:", parts[0]):
        raise IngestRejected(f"unsafe file path: {name!r}")
    return "/".join(parts)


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


_MAX_SKIP_LIST = 500


class _Skips:
    """Skip reasons for the report. The list is capped so 50k files cannot bloat the row."""

    def __init__(self, initial: list[dict[str, str]]):
        self.items = list(initial[:_MAX_SKIP_LIST])
        self.total = len(initial)

    def add(self, path: str, reason: str) -> None:
        self.total += 1
        if len(self.items) < _MAX_SKIP_LIST:
            self.items.append({"path": path, "reason": reason})

    def report(self) -> list[dict[str, str]]:
        extra = self.total - len(self.items)
        return self.items + ([{"path": "(more)", "reason": f"{extra} more not listed"}] if extra > 0 else [])


def _worker_count(cfg: DocumentsConfig) -> int:
    return cfg.workers if cfg.workers > 0 else max(1, (os.cpu_count() or 2) - 1)


def _results(
    zip_path: Path,
    members: list[_Member],
    cfg: DocumentsConfig,
    *,
    media: dict[str, Any] | None = None,
    on_start: Callable[[str], None] | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield extraction results in zip order, inline or from a pool of spawned workers."""
    workers = _worker_count(cfg)
    started = on_start or (lambda _name: None)

    def args(m: _Member) -> tuple:
        fmt, _ = format_for(m.name)
        return (
            str(zip_path),
            m.name,
            fmt or "",
            cfg.chunk_chars,
            cfg.max_file_seconds,
            cfg.max_file_chars,
            media,
        )

    if workers <= 1 or len(members) < cfg.parallel_min_members:
        try:
            for m in members:
                started(m.name)
                yield process_member(*args(m))
        finally:
            close_zips()
        return

    ctx = multiprocessing.get_context("spawn")
    pool = ProcessPoolExecutor(max_workers=workers, mp_context=ctx)
    queue: deque[tuple[_Member, int]] = deque((m, 0) for m in members)
    window: deque[tuple[_Member, int, Any]] = deque()
    try:
        while queue or window:
            # After a crash, run the suspects one at a time so only the guilty file is lost.
            limit = 1 if queue and queue[0][1] > 0 else workers * 3
            while queue and len(window) < limit:
                m, attempt = queue.popleft()
                started(m.name)
                window.append((m, attempt, pool.submit(process_member, *args(m))))
            m, attempt, fut = window.popleft()
            try:
                yield fut.result()
            except BrokenProcessPool:
                logger.warning("extraction worker crashed on or near %s", m.name)
                pool.shutdown(wait=False, cancel_futures=True)
                pool = ProcessPoolExecutor(max_workers=workers, mp_context=ctx)
                suspects = [(m, attempt)] + [(w[0], w[1]) for w in window]
                window.clear()
                for sm, sattempt in reversed(suspects):
                    if sattempt == 0:
                        queue.appendleft((sm, 1))
                    else:
                        yield {"name": sm.name, "fmt": "", "chunks": [], "notes": [], "error": "extraction worker crashed"}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def ingest_zip(
    store: DocumentStore,
    zip_path: Path,
    *,
    name: str,
    cfg: DocumentsConfig,
    progress: Callable[[dict[str, Any]], None] | None = None,
    activate_early: bool = False,
    anthropic_api_key: str = "",
    anthropic_model: str = "claude-haiku-4-5",
) -> dict[str, Any]:
    """Index a zip as a new document set and return its summary.

    With ``activate_early`` the set replaces the active set at once and is searchable while
    it indexes. Otherwise the caller activates it after it is ready.
    """
    emit = progress or (lambda _p: None)
    if not zipfile.is_zipfile(zip_path):
        raise IngestRejected("upload is not a zip archive")
    t0 = time.monotonic()
    with zipfile.ZipFile(zip_path) as zf:
        members, skipped_list = plan_members(zf, cfg)
    skips = _Skips(skipped_list)
    sizes = {m.name: m.size for m in members}
    set_id = store.create_set(name, expected_files=len(members), activate=activate_early)
    chunk_total = indexed_files = done = batch = 0
    last_commit = last_emit = time.monotonic()
    media_opts = MediaOptions.from_documents_config(
        cfg,
        anthropic_api_key=anthropic_api_key,
        anthropic_model=anthropic_model,
    )
    media = media_opts.to_dict()
    workers = _worker_count(cfg)
    parallel = workers > 1 and len(members) >= cfg.parallel_min_members
    logger.info(
        "document ingest start name=%s set=%s members=%d plan_skipped=%d workers=%d parallel=%s "
        "media_enabled=%s ocr=%s/%s caption=%s/%s",
        name,
        set_id,
        len(members),
        len(skipped_list),
        workers,
        parallel,
        media_opts.enabled,
        media_opts.ocr,
        media_opts.ocr_backend,
        media_opts.caption,
        media_opts.caption_backend,
    )
    for item in skipped_list[:20]:
        logger.info("document plan skip path=%s reason=%s", item.get("path"), item.get("reason"))
    if len(skipped_list) > 20:
        logger.info("document plan skip … %d more", len(skipped_list) - 20)

    def report(state: str, current: str, *, force: bool = False) -> None:
        nonlocal last_emit
        now = time.monotonic()
        if force or now - last_emit >= 0.5:
            last_emit = now
            emit({"state": state, "set_id": set_id, "done": done, "total": len(members), "current": current,
                  "files_indexed": indexed_files, "chunks": chunk_total})

    report("indexing", "", force=True)
    try:
        def on_start(member_name: str) -> None:
            # Emit before a slow OCR/parse so the UI does not sit at 0% with no filename.
            logger.info(
                "document extract start file=%s (%d/%d pending)",
                member_name,
                done + 1,
                len(members),
            )
            report("indexing", member_name)

        for res in _results(zip_path, members, cfg, media=media, on_start=on_start):
            done += 1
            member_name = res["name"]
            if res["error"]:
                logger.warning("document extract fail file=%s error=%s", member_name, res["error"])
                skips.add(member_name, f"could not read: {res['error']}")
            else:
                for note in res["notes"]:
                    # Notes are diagnostics (e.g. OCR hits), not skipped files.
                    logger.info("document extract note file=%s note=%s", member_name, note)
                chunks = res["chunks"]
                if not chunks:
                    logger.info("document extract empty file=%s", member_name)
                    skips.add(member_name, "no extractable text")
                elif chunk_total + len(chunks) > cfg.max_chunks:
                    logger.warning(
                        "document ingest stopped at section limit max_chunks=%d file=%s",
                        cfg.max_chunks,
                        member_name,
                    )
                    skips.add("(rest of archive)", f"stopped at the {cfg.max_chunks} section limit")
                    break
                else:
                    store.add_document(set_id, member_name, res["fmt"], sizes.get(member_name, 0), chunks, commit=False)
                    chunk_total += len(chunks)
                    indexed_files += 1
                    batch += 1
                    logger.info(
                        "document extract ok file=%s fmt=%s chunks=%d total_chunks=%d done=%d/%d",
                        member_name,
                        res["fmt"],
                        len(chunks),
                        chunk_total,
                        done,
                        len(members),
                    )
            if batch >= 300 or (batch and time.monotonic() - last_commit >= 1.0):
                store.commit()
                batch, last_commit = 0, time.monotonic()
            report("indexing", member_name, force=True)
        store.commit()
        report("indexing", "", force=True)
        ready = indexed_files > 0
        store.finish_set(
            set_id,
            status="ready" if ready else "failed",
            skipped=skips.report(),
            error=None if ready else "no readable documents in the archive",
        )
    except Exception as exc:
        store.discard_set(set_id)
        if isinstance(exc, IngestRejected):
            raise
        raise IngestRejected(str(exc)) from exc
    summary = store.get_set(set_id) or {}
    summary["seconds"] = round(time.monotonic() - t0, 2)
    logger.info(
        "document ingest done name=%s set=%s status=%s files=%s chunks=%s skipped=%d seconds=%.2f",
        name,
        set_id,
        summary.get("status"),
        summary.get("file_count"),
        summary.get("chunk_count"),
        len(skips.report()),
        summary["seconds"],
    )
    return summary


class IngestJobs:
    """Runs one ingest at a time in a background thread and keeps its progress."""

    def __init__(
        self,
        store: DocumentStore,
        cfg: DocumentsConfig,
        uploads_dir: Path,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        *,
        anthropic_api_key: str = "",
        anthropic_model: str = "claude-haiku-4-5",
    ):
        self.store = store
        self.cfg = cfg
        self.uploads_dir = uploads_dir
        self.on_event = on_event or (lambda _e: None)
        self.anthropic_api_key = anthropic_api_key
        self.anthropic_model = anthropic_model
        self._lock = threading.Lock()
        self._job: dict[str, Any] | None = None

    def status(self) -> dict[str, Any] | None:
        with self._lock:
            return dict(self._job) if self._job else None

    def busy(self) -> bool:
        job = self.status()
        return bool(job and job["state"] in ("queued", "indexing"))

    def clear(self) -> None:
        """Drop in-memory ingest status (does not stop a running worker thread mid-file)."""
        with self._lock:
            self._job = None

    def submit(self, upload: Path, name: str, *, delete_after: bool = True) -> dict[str, Any]:
        job_id = str(uuid4())
        with self._lock:
            if self._job and self._job["state"] in ("queued", "indexing"):
                if delete_after:
                    upload.unlink(missing_ok=True)
                raise IngestRejected("another document set is still indexing")
            self._job = {
                "id": job_id, "state": "queued", "name": name, "done": 0, "total": 0, "current": "",
                "set_id": None, "error": None, "skipped": [], "files_indexed": 0, "chunks": 0,
            }
        threading.Thread(target=self._run, args=(job_id, upload, name, delete_after), name="doc-ingest", daemon=True).start()
        return self.status() or {}

    def _update(self, **fields: Any) -> None:
        with self._lock:
            if self._job:
                self._job.update(fields)
            snap = dict(self._job) if self._job else {}
        self.on_event({"type": "documents", **snap})

    def _run(self, job_id: str, upload: Path, name: str, delete_after: bool) -> None:
        logger.info("document job start id=%s name=%s upload=%s", job_id, name, upload)
        try:
            def progress(p: dict[str, Any]) -> None:
                self._update(
                    state=p["state"], done=p["done"], total=p["total"], current=p["current"], set_id=p["set_id"],
                    files_indexed=p.get("files_indexed", 0), chunks=p.get("chunks", 0),
                )

            summary = ingest_zip(
                self.store,
                upload,
                name=name,
                cfg=self.cfg,
                progress=progress,
                activate_early=True,
                anthropic_api_key=self.anthropic_api_key,
                anthropic_model=self.anthropic_model,
            )
            if summary.get("status") == "ready":
                self._update(state="ready", set_id=summary["id"], skipped=summary.get("skipped", [])[:50], current="")
            else:
                self.store.discard_set(summary["id"])
                self._update(state="failed", error=summary.get("error") or "indexing failed", skipped=summary.get("skipped", [])[:50], current="")
        except IngestRejected as exc:
            self._update(state="failed", error=str(exc), current="")
        except Exception as exc:  # noqa: BLE001 - surface any unexpected failure to the UI
            logger.exception("document ingest failed")
            self._update(state="failed", error=f"internal error: {type(exc).__name__}", current="")
        finally:
            if delete_after:
                upload.unlink(missing_ok=True)

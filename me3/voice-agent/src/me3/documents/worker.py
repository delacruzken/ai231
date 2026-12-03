"""Per-member extraction that runs in a worker process (or inline for small sets).

Kept free of heavy imports so a spawned worker starts fast. Workers open the zip themselves
and cache the handle, so only small arguments go in and only extracted text comes back.
"""

from __future__ import annotations

import zipfile
from typing import Any

from me3.documents.extract import extract, pack

_ZIPS: dict[str, zipfile.ZipFile] = {}


def _zip(path: str) -> zipfile.ZipFile:
    zf = _ZIPS.get(path)
    if zf is None:
        zf = _ZIPS[path] = zipfile.ZipFile(path)
    return zf


def close_zips() -> None:
    for zf in _ZIPS.values():
        try:
            zf.close()
        except Exception:  # noqa: BLE001
            pass
    _ZIPS.clear()


def process_member(
    zip_path: str,
    name: str,
    fmt: str,
    chunk_chars: int,
    max_seconds: float,
    max_file_chars: int,
    media: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read one member and return its chunks. Never raises: errors come back as data."""
    out: dict[str, Any] = {"name": name, "fmt": fmt, "chunks": [], "notes": [], "error": None}
    try:
        data = _zip(zip_path).read(name)
        res = extract(
            fmt,
            data,
            chunk_chars=chunk_chars,
            max_seconds=max_seconds,
            max_file_chars=max_file_chars,
            media=media,
        )
        out["chunks"] = pack(res.items, chunk_chars)
        out["notes"] = res.notes
    except Exception as exc:  # noqa: BLE001 - one bad file must not fail the set
        out["error"] = f"{type(exc).__name__}: {str(exc)[:140]}"
    return out

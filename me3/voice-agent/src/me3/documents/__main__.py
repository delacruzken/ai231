"""Load a zip of reference documents from the command line.

    python -m me3.documents /path/to/documents.zip [--name NAME] [--workers N] [--db PATH]

Runs the same ingest as the server, with progress on stderr. Safe to run while the server is
up: SQLite is in WAL mode and the new set is searchable while it indexes. It replaces the
active set. Prints a one-line JSON summary when done.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from me3.config import DocumentsConfig, load_config, load_secrets
from me3.documents.ingest import IngestRejected, ingest_zip
from me3.documents.store import DocumentStore


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m me3.documents", description=__doc__.split("\n\n")[0])
    ap.add_argument("zip", type=Path)
    ap.add_argument("--name", default="")
    ap.add_argument("--workers", type=int, default=None, help="extraction processes (default from config)")
    ap.add_argument("--db", type=Path, default=None, help="SQLite path (default: data/me3.db)")
    args = ap.parse_args(argv)

    try:
        app_cfg = load_config()
        cfg = app_cfg.documents
        model = app_cfg.models.llm
    except Exception:  # noqa: BLE001 - no settings file: use defaults
        cfg = DocumentsConfig()
        model = "claude-haiku-4-5"
    try:
        api_key = load_secrets().anthropic_api_key
    except Exception:  # noqa: BLE001
        api_key = ""
    if args.workers is not None:
        cfg = cfg.model_copy(update={"workers": args.workers})
    store = DocumentStore(args.db)
    last = [0.0]

    def progress(p: dict) -> None:
        line = f"\r{p['state']}: {p['done']}/{p['total']} files, {p.get('chunks', 0)} sections"
        sys.stderr.write(line.ljust(60))
        sys.stderr.flush()
        last[0] = p["done"]

    try:
        summary = ingest_zip(
            store,
            args.zip,
            name=args.name or args.zip.stem,
            cfg=cfg,
            progress=progress,
            activate_early=True,
            anthropic_api_key=api_key,
            anthropic_model=model,
        )
    except IngestRejected as exc:
        sys.stderr.write(f"\nrejected: {exc}\n")
        return 2
    sys.stderr.write("\n")
    if summary.get("status") != "ready":
        store.discard_set(summary["id"])
        sys.stderr.write(f"failed: {summary.get('error')}\n")
        return 1
    print(json.dumps({k: summary.get(k) for k in ("name", "file_count", "chunk_count", "seconds")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Timing for MEX4 document ingest and retrieval, meant to run on the target device too.

Builds a synthetic zip of mixed formats (size set by --scale), then measures:
- per-format extraction + packing time
- end-to-end ingest_zip time (zip read, extract, chunk, SQLite + FTS5 write)
- FTS search latency (p50 / p95 over the query set)
- doc_read latency
- peak RSS of this process

Run on a laptop for a baseline, and on the Raspberry Pi 5 with the same command:

    PYTHONPATH=src:tests/eval .venv/bin/python tests/eval/doc_timing.py --scale 1

Output goes to artifacts/evals/doc_timing_<host>_<timestamp>.json. Record the device
model, OS, and power state with the numbers; the script records CPU and RAM only.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import random
import resource
import statistics
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from doc_corpus import _docx, _pdf, _pptx, _xlsx, write_zip

from me3.config import ROOT, DocumentsConfig
from me3.documents.extract import extract, format_for, pack
from me3.documents.ingest import ingest_zip
from me3.documents.store import DocumentStore

WORDS = (
    "warranty freight invoice pallet shelf bin aisle dock receipt supplier stock margin "
    "refund policy shift overtime audit inspection fire exit signage budget forecast "
    "region quarter revenue units customer order return handling safety training"
).split()

QUERIES = [
    "warranty policy for power tools",
    "fire exit signage inspection",
    "overtime pay rate",
    "supplier invoice margin",
    "Manila store revenue units",
    "dock receipt aisle",
    "budget overrun logistics",
    "refund handling returns",
]


def _sentence(rng: random.Random, n: int) -> str:
    return " ".join(rng.choice(WORDS) for _ in range(n)).capitalize() + "."


def build_synthetic_zip(path: Path, scale: int) -> dict[str, int]:
    rng = random.Random(7)
    files: dict[str, bytes] = {}
    counts: dict[str, int] = {}
    for i in range(20 * scale):
        paras = [_sentence(rng, 18) for _ in range(40)]
        files[f"notes/note_{i:03d}.md"] = ("# Note\n\n" + "\n\n".join(paras)).encode()
    for i in range(10 * scale):
        rows = ["Store,Region,Units,Revenue"] + [
            f"{rng.choice(WORDS).title()} {j},{rng.choice(WORDS)},{rng.randint(1, 999)},{rng.randint(1000, 999999)}"
            for j in range(400)
        ]
        files[f"sales/sheet_{i:03d}.csv"] = ("\n".join(rows) + "\n").encode()
    for i in range(10 * scale):
        files[f"hr/memo_{i:03d}.docx"] = _docx([_sentence(rng, 16) for _ in range(60)])
    for i in range(5 * scale):
        files[f"ops/deck_{i:03d}.pptx"] = _pptx([[_sentence(rng, 12), _sentence(rng, 12)] for _ in range(25)])
    for i in range(3 * scale):
        sheets = {
            f"S{k}": [["Item", "Qty", "Note"]] + [[f"item {j}", rng.randint(1, 500), _sentence(rng, 5)] for j in range(500)]
            for k in range(3)
        }
        files[f"finance/book_{i:03d}.xlsx"] = _xlsx(sheets)
    for i in range(10 * scale):
        files[f"ops/report_{i:03d}.pdf"] = _pdf([_sentence(rng, 30) for _ in range(6)])
    for name, data in files.items():
        ext = name.rsplit(".", 1)[-1]
        counts[ext] = counts.get(ext, 0) + 1
    write_zip(path, files)
    return counts


def per_format_extraction(path: Path, cfg: DocumentsConfig) -> dict[str, Any]:
    import zipfile

    timings: dict[str, list[float]] = {}
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            fmt, _ = format_for(info.filename)
            if fmt is None:
                continue
            data = zf.read(info.filename)
            t0 = time.perf_counter()
            res = extract(fmt, data, chunk_chars=cfg.chunk_chars)
            pack(res.items, cfg.chunk_chars)
            timings.setdefault(fmt, []).append(time.perf_counter() - t0)
    return {
        fmt: {
            "files": len(vals),
            "total_s": round(sum(vals), 3),
            "median_ms": round(statistics.median(vals) * 1000, 2),
        }
        for fmt, vals in sorted(timings.items())
    }


def pct(values: list[float], p: float) -> float:
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(p * (len(ordered) - 1)))))
    return ordered[idx]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--scale", type=int, default=1, help="1 = 60 files, 3 = ~180 files")
    parser.add_argument("--search-rounds", type=int, default=20, help="repeats of the query set")
    parser.add_argument("--out", default="")
    args = parser.parse_args(argv)

    cfg = DocumentsConfig()
    with tempfile.TemporaryDirectory() as tmp:
        zip_path = Path(tmp) / "timing_pack.zip"
        counts = build_synthetic_zip(zip_path, args.scale)
        zip_mb = round(zip_path.stat().st_size / (1024 * 1024), 2)

        per_fmt = per_format_extraction(zip_path, cfg)

        store = DocumentStore(Path(tmp) / "timing.db")
        t0 = time.perf_counter()
        summary = ingest_zip(store, zip_path, name="timing pack", cfg=cfg)
        ingest_s = time.perf_counter() - t0
        if summary.get("status") != "ready":
            print("ingest failed:", summary.get("error"), file=sys.stderr)
            return 1
        store.activate_set(summary["id"])

        search_ms: list[float] = []
        for _ in range(args.search_rounds):
            for q in QUERIES:
                t = time.perf_counter()
                store.search(q, limit=5)
                search_ms.append((time.perf_counter() - t) * 1000)

        read_ms: list[float] = []
        for _ in range(args.search_rounds):
            t = time.perf_counter()
            store.read("sheet_000.csv", location="rows 1-50")
            read_ms.append((time.perf_counter() - t) * 1000)

        report = {
            "host": platform.node(),
            "machine": platform.machine(),
            "platform": platform.platform(),
            "python": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "scale": args.scale,
            "file_counts": counts,
            "zip_mb": zip_mb,
            "chunks": summary.get("chunk_count"),
            "ingest_s": round(ingest_s, 2),
            "ingest_files_per_s": round(summary.get("file_count", 0) / ingest_s, 2) if ingest_s else None,
            "per_format": per_fmt,
            "search_ms": {
                "n": len(search_ms),
                "p50": round(statistics.median(search_ms), 2),
                "p95": round(pct(search_ms, 0.95), 2),
            },
            "read_ms": {"p50": round(statistics.median(read_ms), 2), "p95": round(pct(read_ms, 0.95), 2)},
            "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024 if sys.platform == "darwin" else 1024), 1),
            "measured_at": datetime.now().isoformat(timespec="seconds"),
        }
        store.close()

    host = platform.node().split(".")[0] or "host"
    out = Path(args.out) if args.out else ROOT / "artifacts" / "evals" / f"doc_timing_{host}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))
    print("wrote", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())

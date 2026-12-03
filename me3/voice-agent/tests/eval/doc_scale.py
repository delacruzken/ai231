"""Scale test for MEX4 document ingest and search (check-day zip of mixed documents).

Generates a synthetic corpus with realistic term statistics (Zipf-distributed vocabulary whose
most frequent words are everyday domain words, so common-word queries hit a large share of the
index), plants facts with rare terms across formats, then measures:

- ingest throughput (zip -> extract -> chunk -> SQLite + FTS5) with parallel workers
- database size, process memory
- search latency for rare-term, common-term, and long natural-language queries
- planted-fact recall in the top 5

    PYTHONPATH=src:tests/eval .venv/bin/python tests/eval/doc_scale.py --mb 300 --workers 3

--mb is the target volume of extracted text, not the zip size. A real 1 GB zip of PDFs and
Office files usually holds much less text than 1 GB (those formats are compressed and carry
layout), so 300 MB of text is a deliberately heavy stand-in; plain-text-heavy zips go further.
The same command runs on the Raspberry Pi. Output: artifacts/evals/doc_scale_<host>_<ts>.json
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
import zipfile
from datetime import datetime
from pathlib import Path

from doc_corpus import _docx, _pdf, _xlsx

from me3.config import ROOT, DocumentsConfig
from me3.documents.ingest import ingest_zip
from me3.documents.store import DocumentStore

COMMON = (
    "report system service policy customer order process team data review plan project "
    "support quality safety budget schedule contract meeting update request change risk "
    "management training performance cost market sales delivery product standard record "
    "access control approval document client department manager employee staff office "
    "payment invoice supplier inventory shipment region quarter revenue growth target "
    "operation maintenance inspection compliance incident audit procedure requirement"
).split()

_SYL = ["ba", "ko", "ri", "ta", "mu", "len", "sar", "vo", "ni", "dex", "pho", "tre", "gal", "wi", "zen", "qua", "lor", "mer", "fit", "dun"]


def _vocab(rng: random.Random, n: int) -> tuple[list[str], list[float]]:
    words = list(COMMON)
    seen = set(words)
    while len(words) < n:
        w = "".join(rng.choice(_SYL) for _ in range(rng.randint(2, 4)))
        if w not in seen:
            seen.add(w)
            words.append(w)
    cum, total = [], 0.0
    for rank in range(1, len(words) + 1):
        total += 1.0 / rank**1.0
        cum.append(total)
    return words, cum


class Gen:
    def __init__(self, seed: int = 7):
        self.rng = random.Random(seed)
        self.words, self.cum = _vocab(self.rng, 40_000)

    def sentence(self) -> str:
        n = self.rng.randint(8, 18)
        ws = self.rng.choices(self.words, cum_weights=self.cum, k=n)
        return " ".join(ws).capitalize() + "."

    def paragraph(self) -> str:
        return " ".join(self.sentence() for _ in range(self.rng.randint(3, 7)))

    def text(self, nbytes: int) -> list[str]:
        out, size = [], 0
        while size < nbytes:
            p = self.paragraph()
            out.append(p)
            size += len(p) + 2
        return out


def planted_facts(n: int) -> list[dict[str, str]]:
    facts = []
    for i in range(n):
        code = f"Orion{i + 11}"
        hours = 1000 + i * 37
        facts.append({
            "sentence": f"The calibration interval for the {code} valve assembly is {hours} operating hours.",
            "query": f"{code} valve calibration interval",
            "answer": str(hours),
        })
    return facts


def build(out: Path, target_mb: int, gen: Gen, facts: list[dict[str, str]]) -> dict[str, int]:
    rng = gen.rng
    files: dict[str, int] = {}
    target = target_mb * 1024 * 1024
    produced = 0
    slots = rng.sample(range(max(60, len(facts) * 3)), len(facts))  # unique file positions
    fact_files = dict(zip(slots, facts))
    idx = 0
    kinds = ["md"] * 35 + ["txt"] * 10 + ["csv"] * 15 + ["html"] * 12 + ["json"] * 8 + ["docx"] * 10 + ["xlsx"] * 5 + ["pdf"] * 5
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        while produced < target or len(fact_files) > 0:
            kind = rng.choice(kinds)
            size = rng.randint(40_000, 900_000) if kind in ("md", "txt", "csv", "html", "json") else rng.randint(20_000, 250_000)
            paras = gen.text(size)
            if kind == "pdf":
                paras = paras[:120]  # one page per paragraph; keep room for a planted fact
            fact = fact_files.pop(idx, None) if idx in fact_files else None
            if fact is None and produced >= target and fact_files:
                # volume reached: flush remaining planted facts into small files
                _i, fact = fact_files.popitem()
                paras = paras[:3]
            if fact:
                paras.insert(len(paras) // 2, fact["sentence"])
            folder = f"area{rng.randint(1, 30)}/unit{rng.randint(1, 12)}"
            name = f"{folder}/file{idx:05d}.{kind}"
            if kind in ("md", "txt"):
                data = ("# Notes\n\n" + "\n\n".join(paras)).encode()
            elif kind == "csv":
                rows = ["id,region,category,description,amount"]
                for j, p in enumerate(paras):
                    rows.append(f"{j},{rng.choice(['north', 'south', 'east', 'west'])},{rng.choice(COMMON)},\"{p[:160]}\",{rng.randint(1, 9999)}")
                data = "\n".join(rows).encode()
            elif kind == "html":
                data = ("<html><body>" + "".join(f"<p>{p}</p>" for p in paras) + "</body></html>").encode()
            elif kind == "json":
                data = json.dumps([{"id": j, "title": p[:40], "notes": p} for j, p in enumerate(paras)]).encode()
            elif kind == "docx":
                data = _docx(paras)
            elif kind == "xlsx":
                data = _xlsx({"Data": [["id", "note"]] + [[j, p] for j, p in enumerate(paras)]})
            else:
                data = _pdf([p[:900].replace("(", " ").replace(")", " ").replace("\\", " ") for p in paras])
            z.writestr(name, data)
            files[kind] = files.get(kind, 0) + 1
            produced += len(data) if kind in ("md", "txt", "csv", "html", "json") else size
            idx += 1
    return files


def pct(vals: list[float], p: float) -> float:
    s = sorted(vals)
    return s[min(len(s) - 1, int(len(s) * p))]


def bench(store: DocumentStore, queries: list[str], *, multi: bool = False, repeat: int = 3) -> dict[str, float]:
    times = []
    for q in queries * repeat:
        t = time.perf_counter()
        if multi:
            store.search_multi([q, " ".join(q.split()[::-1])], limit=5)
        else:
            store.search(q, limit=5)
        times.append((time.perf_counter() - t) * 1000)
    return {"p50_ms": round(statistics.median(times), 1), "p95_ms": round(pct(times, 0.95), 1), "max_ms": round(max(times), 1)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mb", type=int, default=300, help="target MB of extracted text")
    ap.add_argument("--workers", type=int, default=0)
    ap.add_argument("--facts", type=int, default=40)
    ap.add_argument("--keep", type=Path, default=None, help="reuse/write the zip here")
    args = ap.parse_args()

    gen = Gen()
    facts = planted_facts(args.facts)
    tmp = Path(tempfile.mkdtemp(prefix="doc_scale_"))
    zpath = args.keep or tmp / "corpus.zip"
    t0 = time.monotonic()
    kinds = {}
    if not zpath.exists():
        kinds = build(zpath, args.mb, gen, facts)
    gen_s = time.monotonic() - t0
    zip_mb = zpath.stat().st_size / 1e6
    print(f"corpus: {zip_mb:.0f} MB zip, files {kinds} (built in {gen_s:.0f}s)", flush=True)

    cfg = DocumentsConfig(workers=args.workers)
    store = DocumentStore(tmp / "scale.db")
    state = {"last": 0.0}

    def progress(p: dict) -> None:
        if time.monotonic() - state["last"] > 5:
            state["last"] = time.monotonic()
            print(f"  indexing {p['done']}/{p['total']} files, {p.get('chunks', 0)} sections", flush=True)

    t = time.monotonic()
    summary = ingest_zip(store, zpath, name="scale", cfg=cfg, progress=progress, activate_early=True)
    ingest_s = time.monotonic() - t
    db_bytes = sum(f.stat().st_size for f in tmp.glob("scale.db*"))

    recalled = 0
    misses = []
    for f in facts:
        hits = store.search(f["query"], limit=5)
        if any(f["answer"] in h["text"] for h in hits):
            recalled += 1
        else:
            misses.append(f["query"])

    rare = [f["query"] for f in facts[:20]]
    common = ["report system service policy", "customer order process team", "data review plan project", "quality safety budget schedule"]
    natural = [
        "what is the approval requirement for a change to the supplier payment procedure in the sales department",
        "how often does the maintenance team inspection record need an update for the delivery standard",
        "tell me about the risk management training performance target for each region this quarter",
    ]
    result = {
        "host": platform.node(),
        "cpu_count": os.cpu_count(),
        "zip_mb": round(zip_mb, 1),
        "target_text_mb": args.mb,
        "files": summary["file_count"],
        "sections": summary["chunk_count"],
        "ingest_seconds": round(ingest_s, 1),
        "ingest_mb_per_s_zip": round(zip_mb / ingest_s, 2),
        "db_mb": round(db_bytes / 1e6, 1),
        "db_mb_per_zip_mb": round(db_bytes / 1e6 / zip_mb, 2),
        "peak_rss_mb_main": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024 if sys.platform == "darwin" else 1024), 0),
        "peak_rss_mb_largest_child": round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / (1024 * 1024 if sys.platform == "darwin" else 1024), 0),
        "planted_recall_top5": f"{recalled}/{len(facts)}",
        "planted_misses": misses[:5],
        "search_rare": bench(store, rare),
        "search_common": bench(store, common),
        "search_natural": bench(store, natural),
        "search_multi_natural": bench(store, natural, multi=True),
        "skipped": len(summary.get("skipped", [])),
    }
    print(json.dumps(result, indent=2))
    out_dir = ROOT / "artifacts" / "evals"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"doc_scale_{platform.node()}_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(result, indent=2))
    print(f"wrote {out}")
    store.close()


if __name__ == "__main__":
    main()

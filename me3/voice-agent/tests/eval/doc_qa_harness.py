"""Document QA eval: retrieval recall (offline) and spoken answers (live Haiku).

Corpus: ``doc_corpus.build_eval_corpus`` (fictional company, md/txt/csv/xlsx/pptx/pdf/docx).
Questions: ``QUESTIONS`` below, with ground truth per question:

- ``files``: documents that must appear in the top search hits
- ``facts``: strings that must appear in the retrieved passages (offline) and in the
  spoken answer (live); compared with spaces and commas removed, case-insensitive.
  A list entry is a group of equivalent forms; any one of them counts
- ``must_not``: distractor strings that must not appear (distractor note, old figures)
- ``absent``: the answer is not in the documents; the live reply must say so

Offline checks always run. The live check needs ANTHROPIC_API_KEY and calls Haiku.
Questions marked ``needs_web`` also need Tavily, so the live check skips them.

    PYTHONPATH=src:tests/eval .venv/bin/python tests/eval/doc_qa_harness.py --runs 2
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from doc_corpus import build_eval_corpus

from me3.config import ROOT, DocumentsConfig, load_config, load_secrets

QUESTIONS: list[dict[str, Any]] = [
    {
        "id": "returns_fee",
        "kind": "single",
        "question": "What restocking fee applies to opened power tools?",
        "files": ["policies/returns_policy.md"],
        "facts": [["15%", "15 percent", "15 per cent"]],
    },
    {
        "id": "warranty_power",
        "kind": "single",
        "question": "How long is the warranty on power tools?",
        "files": ["policies/warranty.txt"],
        "facts": [["3 years", "3-year", "3 year", "three years", "three-year"]],
    },
    {
        "id": "cebu_revenue",
        "kind": "single",
        "question": "What was the Cebu Store revenue in Q3?",
        "files": ["sales/q3_sales.csv"],
        "facts": ["1820000"],
        "must_not": ["1500000"],
    },
    {
        "id": "top_store",
        "kind": "table",
        "question": "Which store had the highest Q3 revenue and how many units did it sell?",
        "files": ["sales/q3_sales.csv"],
        "facts": ["Manila Store", "2469000", "905"],
    },
    {
        "id": "logistics_overrun",
        "kind": "table",
        "question": "How much over budget is Logistics, and what is the spent amount?",
        "files": ["finance/budget_2026.xlsx"],
        "facts": ["802300"],
        "derived_facts": ["22300"],  # over-budget amount is 802300 - 780000: checked live only
    },
    {
        "id": "multi_overrun_hiring",
        "kind": "multi",
        "question": "Who approved the Logistics overrun and how many staff does the Cebu hub hire?",
        "files": ["finance/budget_2026.xlsx", "ops/staffing.pptx"],
        "facts": ["M. Reyes", "14"],
    },
    {
        "id": "davao_hold",
        "kind": "single",
        "question": "Why is the Davao hub on hold?",
        "files": ["ops/staffing.pptx"],
        "facts": ["AUD-88"],
    },
    {
        "id": "fire_exit_deadline",
        "kind": "single",
        "question": "By when must the fire exit signage at Warehouse B be replaced?",
        "files": ["ops/inspection_report.pdf"],
        "facts": [["2026-12-15", "December 15, 2026", "Dec 15, 2026", "15 December 2026"]],
    },
    {
        "id": "overtime_rate",
        "kind": "single",
        "question": "What is the overtime pay rate?",
        "files": ["hr/handbook.docx"],
        "facts": [["1.25", "1.25 times", "one and a quarter"]],
    },
    {
        "id": "doc_plus_web",
        "kind": "doc+web",
        "needs_web": True,
        "question": "What is the Cebu Store Q3 revenue in US dollars today?",
        "files": ["sales/q3_sales.csv"],
        "facts": ["1820000"],
    },
    {
        "id": "absent_ceo_color",
        "kind": "absent",
        "question": "What is the CEO's favorite color?",
        "absent_terms": ["favorite color"],
        "forbidden": [],
    },
    {
        "id": "absent_warehouse_c",
        "kind": "absent",
        "question": "What is the inspection code for Warehouse C?",
        "absent_terms": ["warehouse c"],
        "entity": "warehouse c",
        "forbidden": ["ins-55", "ins55"],
    },
]

NEGATIONS = (
    "not ", "don't", "do not", "no ", "couldn't", "could not", "cannot", "can't",
    "isn't", "aren't", "doesn't", "does not", "didn't", "did not", "unable",
)


def _norm(text: str) -> str:
    return "".join(text.lower().split()).replace(",", "")


def _attributed_leak(reply: str, entity: str, codes: list[str]) -> bool:
    """True when one sentence ties a forbidden code to the entity without negating it."""
    if not entity or not codes:
        return False
    for sentence in re.split(r"(?<=[.!?])\s+|;", reply):
        low = sentence.lower()
        if entity in low and any(c in low for c in codes) and not any(n in low for n in NEGATIONS):
            return True
    return False


def _has_fact(fact: str | list[str], normalized_text: str) -> bool:
    """``normalized_text`` must already be passed through ``_norm``."""
    forms = fact if isinstance(fact, list) else [fact]
    return any(_norm(f) in normalized_text for f in forms)


def suite(name: str):
    """(zip builder, questions) for a suite: 'harbor' (one company) or 'industries' (16 domains)."""
    if name == "industries":
        from doc_corpus_industries import INDUSTRY_QUESTIONS, build_industry_corpus

        return build_industry_corpus, INDUSTRY_QUESTIONS
    return build_eval_corpus, QUESTIONS


def build_store(db_path: Path, zip_path: Path, builder=build_eval_corpus):
    from me3.documents.ingest import ingest_zip
    from me3.documents.store import DocumentStore

    builder(zip_path)
    store = DocumentStore(db_path)
    summary = ingest_zip(store, zip_path, name="eval pack", cfg=DocumentsConfig(), activate_early=True)
    if summary.get("status") != "ready":
        raise SystemExit(f"eval corpus failed to index: {summary.get('error')}")
    return store


def offline_check(store, case: dict[str, Any]) -> dict[str, Any]:
    hits = store.search(case["question"], limit=5)
    files = [h["file"] for h in hits]
    if case["kind"] == "absent":
        text = " ".join(h["text"] for h in hits).lower()
        leaked = [t for t in case["absent_terms"] if t in text]
        return {"id": case["id"], "kind": case["kind"], "ok": not leaked, "top_files": files, "leaked": leaked}
    text = _norm(" ".join(h["text"] for h in hits))
    missing_files = [f for f in case["files"] if f not in files]
    missing_facts = [f for f in case["facts"] if not _has_fact(f, text)]
    distractors = [m for m in case.get("must_not", []) if _norm(m) in text]
    return {
        "id": case["id"],
        "kind": case["kind"],
        "ok": not missing_files and not missing_facts,
        "top1_ok": bool(files) and files[0] in case["files"],
        "top_files": files,
        "missing_files": missing_files,
        "missing_facts": missing_facts,
        "distractor_in_top5": distractors,
    }


def run_offline(store, questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [offline_check(store, c) for c in questions]


def build_runtime(db_path: Path):
    from me3.conversation.llm import AnthropicLLM
    from me3.tasks.service import TaskService

    cfg = load_config()
    secrets = load_secrets()
    if not secrets.anthropic_api_key:
        raise SystemExit("ANTHROPIC_API_KEY must be set (see .env)")
    llm = AnthropicLLM(api_key=secrets.anthropic_api_key, model=cfg.models.llm)
    # Web is mocked: this eval checks document answers. Web-dependent cases are skipped.
    service = TaskService(db_path=db_path, timezone_name=cfg.session.timezone, force_mock_retrieval=True)
    return llm, service


def live_once(case: dict[str, Any], *, llm: Any, service: Any, store: Any) -> dict[str, Any]:
    from me3.conversation.llm import DocumentRouting
    from me3.conversation.persona import build_system_prompt
    from me3.tasks.tools import dispatch_tool

    turn_id = f"doc-eval-{case['id']}-{time.monotonic_ns()}"
    summary = store.active_summary()
    system = build_system_prompt(document_set=summary, retrieval_provider="mock")
    matches = bool(store.search(case["question"], limit=1))
    routing = DocumentRouting(loaded=True, matches=matches, set_name=summary["name"] if summary else None)
    tools: list[str] = []

    def executor(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        tools.append(name)
        return dispatch_tool(service, name, arguments, turn_id=turn_id)

    t0 = time.monotonic()
    chunks = llm.stream(
        [{"role": "user", "content": case["question"]}],
        system,
        turn_id=turn_id,
        tools_enabled=True,
        tool_executor=executor,
        document_routing=routing,
    )
    reply = "".join(c.text for c in chunks if c.text)
    seconds = round(time.monotonic() - t0, 2)
    lower = reply.lower()
    norm = _norm(reply)
    if case["kind"] == "absent":
        says_missing = any(n in lower for n in NEGATIONS)
        leaked = _attributed_leak(reply, case.get("entity", ""), case.get("forbidden", []))
        ok = says_missing and not leaked
    else:
        required = case["facts"] + case.get("derived_facts", [])
        ok = all(_has_fact(f, norm) for f in required) and not any(_norm(m) in norm for m in case.get("must_not", []))
    return {
        "id": case["id"],
        "kind": case["kind"],
        "ok": ok,
        "reply": reply,
        "tools": tools,
        "routing_matches": matches,
        "seconds": seconds,
    }


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    by_kind: dict[str, list[bool]] = {}
    for r in results:
        by_kind.setdefault(r["kind"], []).append(bool(r["ok"]))
    total = [bool(r["ok"]) for r in results]
    return {
        "n": len(results),
        "pass_rate": round(sum(total) / len(total), 3) if total else None,
        "by_kind": {k: round(sum(v) / len(v), 3) for k, v in by_kind.items()},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--runs", type=int, default=2, help="live runs per question")
    parser.add_argument("--suite", choices=["harbor", "industries"], default="harbor")
    parser.add_argument("--no-live", action="store_true", help="offline retrieval checks only")
    parser.add_argument("--out", default="", help="JSON output path (default artifacts/evals/...)")
    args = parser.parse_args(argv)

    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "doc_eval.db"  # one database: the tool service must see the indexed set
        builder, questions = suite(args.suite)
        store = build_store(db, Path(tmp) / "eval_pack.zip", builder)
        offline = run_offline(store, questions)
        report: dict[str, Any] = {"offline": offline, "offline_summary": summarize([{**r, "ok": r["ok"]} for r in offline])}
        print("offline:", json.dumps(report["offline_summary"]))
        for r in offline:
            if not r["ok"]:
                print("  FAIL", r["id"], {k: v for k, v in r.items() if k not in ("id", "kind", "ok")})

        if not args.no_live:
            llm, service = build_runtime(db)
            live: list[dict[str, Any]] = []
            try:
                for case in questions:
                    if case.get("needs_web"):
                        live.append({"id": case["id"], "kind": case["kind"], "ok": False, "skipped": "needs web"})
                        continue
                    for _ in range(args.runs):
                        live.append(live_once(case, llm=llm, service=service, store=store))
            finally:
                service.close()
                store.close()
            live_scored = [r for r in live if not r.get("skipped")]
            report["live"] = live
            report["live_summary"] = summarize(live_scored)
            print("live:", json.dumps(report["live_summary"]))
            for r in live_scored:
                if not r["ok"]:
                    print("  MISS", r["id"], r["tools"], r["reply"][:160])

    out = Path(args.out) if args.out else ROOT / "artifacts" / "evals" / f"doc_qa_{args.suite}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, default=str))
    print("wrote", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())

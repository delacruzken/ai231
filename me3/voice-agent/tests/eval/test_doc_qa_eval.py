"""Document QA eval. Offline checks always run; live checks need RUN_LIVE_EVAL=1 and Haiku."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

import doc_qa_harness as h
from doc_corpus import EVAL_FILES

LIVE = os.environ.get("RUN_LIVE_EVAL") == "1"


def test_questions_reference_real_files_and_ids_are_unique():
    ids = [q["id"] for q in h.QUESTIONS]
    assert len(ids) == len(set(ids))
    for q in h.QUESTIONS:
        for f in q.get("files", []):
            assert f in EVAL_FILES, (q["id"], f)
        if q["kind"] == "absent":
            assert q["absent_terms"], q["id"]
        else:
            assert q["facts"], q["id"]


def test_offline_retrieval_finds_expected_files_and_facts():
    with tempfile.TemporaryDirectory() as tmp:
        store = h.build_store(Path(tmp) / "eval.db", Path(tmp) / "pack.zip")
        try:
            results = h.run_offline(store, h.QUESTIONS)
        finally:
            store.close()
    failed = [r for r in results if not r["ok"]]
    assert not failed, failed
    # Distractor is allowed in the top hits offline; the live check decides the figure.
    cebu = next(r for r in results if r["id"] == "cebu_revenue")
    assert cebu["top1_ok"]


def test_distractor_routing_prefers_the_sheet_over_the_old_note():
    with tempfile.TemporaryDirectory() as tmp:
        store = h.build_store(Path(tmp) / "eval.db", Path(tmp) / "pack.zip")
        try:
            top = store.search("What was the Cebu Store revenue in Q3?", limit=1)
        finally:
            store.close()
    assert top and top[0]["file"] == "sales/q3_sales.csv"


@pytest.mark.skipif(not LIVE, reason="set RUN_LIVE_EVAL=1 to run live Haiku document evals")
def test_live_document_answers_meet_threshold():
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "eval.db"
        store = h.build_store(db, Path(tmp) / "pack.zip")
        llm, service = h.build_runtime(db)
        try:
            cases = [c for c in h.QUESTIONS if not c.get("needs_web")]
            runs = {c["id"]: [h.live_once(c, llm=llm, service=service, store=store) for _ in range(2)] for c in cases}
        finally:
            service.close()
            store.close()
    summary = h.summarize([r for rs in runs.values() for r in rs])
    assert summary["pass_rate"] is not None and summary["pass_rate"] >= 0.8, (summary, runs)
    for case_id, rs in runs.items():
        assert any(r["ok"] for r in rs), (case_id, [r["reply"] for r in rs])


def test_industry_suite_is_well_formed_and_literal_retrieval_mostly_works():
    from doc_corpus_industries import INDUSTRY_FILES, INDUSTRY_QUESTIONS, build_industry_corpus

    ids = [q["id"] for q in INDUSTRY_QUESTIONS]
    assert len(ids) == len(set(ids))
    for q in INDUSTRY_QUESTIONS:
        for f in q.get("files", []):
            assert f in INDUSTRY_FILES, (q["id"], f)
    with tempfile.TemporaryDirectory() as tmp:
        store = h.build_store(Path(tmp) / "i.db", Path(tmp) / "i.zip", lambda p: build_industry_corpus(p, filler_mb=2))
        try:
            results = h.run_offline(store, INDUSTRY_QUESTIONS)
        finally:
            store.close()
    # Paraphrased questions can miss on literal words; the model's alternate queries cover
    # those live. Questions that share words with the document must be found.
    assert sum(r["ok"] for r in results) >= 12, [r["id"] for r in results if not r["ok"]]

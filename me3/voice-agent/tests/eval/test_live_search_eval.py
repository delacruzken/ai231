"""Gated live search eval for misheard-name recovery and search hygiene.

Offline checks always run. Live checks need RUN_LIVE_EVAL=1 plus ANTHROPIC_API_KEY
and TAVILY_API_KEY, because they call Haiku and Tavily and cost money.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

import live_search_harness as h

LIVE = os.environ.get("RUN_LIVE_EVAL") == "1"


def test_cases_are_well_formed():
    ids = [c["id"] for c in h.CASES]
    assert len(ids) == len(set(ids))
    for c in h.CASES:
        assert c["transcript"].strip()
        assert c["expected_terms"] and all(t == t.lower() for t in c["expected_terms"])


def test_squash_matches_split_brand_names():
    assert h._squash("G Cash") == "gcash"
    assert h._squash("GCASH, Mynt Inc.") in ("gcashmyntinc",)


def test_prompt_only_variant_hides_alternate_queries():
    import me3.conversation.llm as llm_mod

    original = llm_mod.TOOL_DEFINITIONS
    with h._variant_tools("prompt_only"):
        web = next(d for d in llm_mod.TOOL_DEFINITIONS if d["name"] == "web_search")
        assert "alternate_queries" not in web["input_schema"]["properties"]
    assert llm_mod.TOOL_DEFINITIONS is original
    with h._variant_tools("alt_queries"):
        web = next(d for d in llm_mod.TOOL_DEFINITIONS if d["name"] == "web_search")
        assert "alternate_queries" in web["input_schema"]["properties"]


@pytest.mark.skipif(not LIVE, reason="set RUN_LIVE_EVAL=1 to run live Haiku/Tavily evals")
@pytest.mark.parametrize("variant", ["alt_queries"])
def test_live_entity_recovery_and_no_default_finance(variant: str):
    with tempfile.TemporaryDirectory() as tmp:
        llm, service, system = h.build_runtime(Path(tmp) / "eval.db")
        try:
            for case in h.CASES:
                runs = [h.run_once(case, variant, llm=llm, service=service, system=system) for _ in range(3)]
                # Hygiene: the model should not default to the news-only finance topic.
                assert not any(r["finance_topic_used"] for r in runs), (case["id"], runs)
                # Recovery: at least 2 of 3 runs reach the intended entity.
                hits = sum(r["entity_hit"] for r in runs)
                assert hits >= 2, (case["id"], [r["reply"] for r in runs])
        finally:
            service.close()

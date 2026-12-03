"""Live eval harness: Haiku tool loop + Tavily on garbled (ASR-style) transcripts.

Not collected by default. Run through ``tests/eval/test_live_search_eval.py`` with
``RUN_LIVE_EVAL=1`` or directly:

    PYTHONPATH=src:tests/eval .venv/bin/python tests/eval/live_search_harness.py --variant alt_queries

Ground truth is per case: ``expected_terms`` are entity names the owner most likely
meant. A run counts as an entity hit when one of them appears in a search query or
in the spoken reply (spaces removed, so "G Cash" matches "gcash").
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import statistics
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from me3.config import ROOT, load_config, load_secrets

CASES: list[dict[str, Any]] = [
    {"id": "gcache", "transcript": "What is the most recent stock price of GCache?", "expected_terms": ["gcash", "mynt"]},
    {"id": "g_cash", "transcript": "Can you check the current life price of that G cash stock?", "expected_terms": ["gcash", "mynt"]},
    {"id": "blow_telecom", "transcript": "What is the most recent stock price of blow to telecom?", "expected_terms": ["globe"]},
    {"id": "in_video", "transcript": "What is the most recent stock price of in video?", "expected_terms": ["nvidia"]},
    {"id": "micro_soft", "transcript": "What's the latest stock price of micro soft?", "expected_terms": ["microsoft"]},
    {"id": "tesla_clean", "transcript": "What is the most recent stock price of Tesla?", "expected_terms": ["tesla"]},
]

VARIANTS = ("prompt_only", "alt_queries")


def _squash(text: str) -> str:
    return "".join(ch for ch in text.lower() if ch.isalnum())


@contextmanager
def _variant_tools(variant: str) -> Iterator[None]:
    """Expose alternate_queries only in the alt_queries variant."""
    import me3.conversation.llm as llm_mod
    from me3.tasks.tools import TOOL_DEFINITIONS

    defs = copy.deepcopy(TOOL_DEFINITIONS)
    if variant == "prompt_only":
        for d in defs:
            if d["name"] == "web_search":
                d["input_schema"]["properties"].pop("alternate_queries", None)
    elif variant != "alt_queries":
        raise ValueError(f"unknown variant: {variant}")
    original = llm_mod.TOOL_DEFINITIONS
    llm_mod.TOOL_DEFINITIONS = defs
    try:
        yield
    finally:
        llm_mod.TOOL_DEFINITIONS = original


def run_once(case: dict[str, Any], variant: str, *, llm: Any, service: Any, system: str) -> dict[str, Any]:
    from me3.tasks.tools import dispatch_tool

    calls: list[dict[str, Any]] = []

    def tool_executor(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        out = dispatch_tool(service, name, arguments)
        calls.append({"name": name, "args": arguments, "ok": out.get("ok")})
        return out

    t0 = time.monotonic()
    with _variant_tools(variant):
        text = "".join(
            chunk.text
            for chunk in llm.stream(
                [{"role": "user", "content": case["transcript"]}],
                system,
                tools_enabled=True,
                tool_executor=tool_executor,
            )
            if chunk.text
        ).strip()
    elapsed = time.monotonic() - t0

    searches = [c for c in calls if c["name"] == "web_search"]
    queries = [str(c["args"].get("query", "")) for c in searches]
    queries += [str(q) for c in searches for q in (c["args"].get("alternate_queries") or [])]
    haystack = _squash(" ".join(queries) + " " + text)
    entity_hit = any(_squash(term) in haystack for term in case["expected_terms"])
    return {
        "case": case["id"],
        "variant": variant,
        "transcript": case["transcript"],
        "searches": [
            {"query": c["args"].get("query"), "topic": c["args"].get("topic"), "alternate_queries": c["args"].get("alternate_queries"), "ok": c["ok"]}
            for c in searches
        ],
        "reply": text,
        "entity_hit": entity_hit,
        "finance_topic_used": any(c["args"].get("topic") == "finance" for c in searches),
        "searched": bool(searches),
        "seconds": round(elapsed, 1),
    }


def build_runtime(db_path: Path) -> tuple[Any, Any, str]:
    from me3.conversation.llm import AnthropicLLM
    from me3.conversation.persona import build_system_prompt
    from me3.profile.owner import load_owner_public
    from me3.tasks.service import TaskService

    cfg = load_config()
    secrets = load_secrets()
    if not (secrets.anthropic_api_key and secrets.tavily_api_key):
        raise SystemExit("ANTHROPIC_API_KEY and TAVILY_API_KEY must be set (see .env)")
    llm = AnthropicLLM(api_key=secrets.anthropic_api_key, model=cfg.models.llm)
    service = TaskService(db_path=db_path, timezone_name=cfg.session.timezone)
    system = build_system_prompt(
        timezone=cfg.session.timezone,
        locale=cfg.session.locale,
        owner_profile=load_owner_public(),
        retrieval_provider=service.retrieval_provider,
    )
    return llm, service, system


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(results)
    if not n:
        return {"runs": 0}
    return {
        "runs": n,
        "entity_hit_rate": round(sum(r["entity_hit"] for r in results) / n, 3),
        "finance_topic_rate": round(sum(r["finance_topic_used"] for r in results) / n, 3),
        "searched_rate": round(sum(r["searched"] for r in results) / n, 3),
        "median_seconds": round(statistics.median(r["seconds"] for r in results), 1),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--variant", choices=VARIANTS, required=True)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--cases", default="", help="comma-separated case ids (default all)")
    parser.add_argument("--out", default="", help="JSON output path (default artifacts/evals/...)")
    args = parser.parse_args(argv)

    wanted = {c.strip() for c in args.cases.split(",") if c.strip()}
    cases = [c for c in CASES if not wanted or c["id"] in wanted]
    with tempfile.TemporaryDirectory() as tmp:
        llm, service, system = build_runtime(Path(tmp) / "eval.db")
        results: list[dict[str, Any]] = []
        for case in cases:
            for i in range(args.runs):
                r = run_once(case, args.variant, llm=llm, service=service, system=system)
                r["run"] = i + 1
                results.append(r)
                print(json.dumps({k: r[k] for k in ("case", "run", "entity_hit", "finance_topic_used", "seconds")}), flush=True)
        service.close()

    report = {
        "variant": args.variant,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "summary": summarize(results),
        "by_case": {c["id"]: summarize([r for r in results if r["case"] == c["id"]]) for c in cases},
        "runs": results,
    }
    out = Path(args.out) if args.out else ROOT / "artifacts" / "evals" / f"live_search_{args.variant}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("SUMMARY", json.dumps(report["summary"]))
    print("WROTE", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())

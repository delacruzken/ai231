"""MEX4: document extraction, zip safety, FTS retrieval, tools, and document-first routing."""

from __future__ import annotations

import io
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from me3.config import DocumentsConfig
from me3.conversation.llm import AnthropicLLM, DocumentRouting, MockLLM
from me3.conversation.persona import build_system_prompt
from me3.documents.extract import extract, format_for, pack
from me3.documents.ingest import IngestJobs, IngestRejected, ingest_zip, plan_members
from me3.documents.store import DocumentStore, fts_query
from me3.tasks.service import TaskService
from me3.tasks.tools import _NAME_TO_MCP, TOOL_DEFINITIONS, dispatch_tool

from doc_corpus import _docx, _pdf, _pptx, _sample_zip, _xlsx, _zip  # noqa: E402


def _wait_for(jobs: IngestJobs, states: tuple[str, ...], timeout: float = 15.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = jobs.status() or {}
        if job.get("state") in states:
            return job
        time.sleep(0.05)
    raise AssertionError(f"ingest did not reach {states}: {jobs.status()}")


# ---------- extraction ----------


def test_format_detection_and_legacy_skip():
    assert format_for("a/B.MD") == ("md", None)
    assert format_for("x.markdown") == ("md", None)
    fmt, reason = format_for("old.doc")
    assert fmt is None and "legacy" in reason and ".docx" in reason
    fmt, reason = format_for("image.png")
    assert fmt is None and "unsupported" in reason


def test_extract_markdown_and_csv_keep_provenance():
    md = extract("md", b"# T\n\nAlpha paragraph.\n\nBeta paragraph 9.\n", chunk_chars=900)
    chunks = pack(md.items, 900)
    assert chunks and "Beta paragraph 9." in chunks[0][1]
    assert chunks[0][0].startswith("line")

    csv = extract("csv", b"Product,Units\nWidget A,12\nGizmo,7\n", chunk_chars=900)
    text = pack(csv.items, 900)[0][1]
    assert text.startswith("Columns: Product | Units")
    assert "Product: Widget A | Units: 12" in text


def test_extract_docx_pptx_xlsx_pdf():
    docx = extract("docx", _docx(["Margin improved to 41 percent."]), chunk_chars=900)
    assert "41 percent" in pack(docx.items, 900)[0][1]

    pptx = extract("pptx", _pptx([["Roadmap"], ["Launch in March"]]), chunk_chars=900)
    assert [label for label, _ in pptx.items] == ["slide 1", "slide 2"]
    assert "Launch in March" in pptx.items[1][1]

    xlsx = extract("xlsx", _xlsx({"Sales": [["Item", "Price"], ["Widget A", 19]]}), chunk_chars=900)
    text = pack(xlsx.items, 900)[0][1]
    assert "Item: Widget A" in text and "Price: 19" in text
    assert pack(xlsx.items, 900)[0][0].startswith("sheet 'Sales' rows")

    pdf = extract("pdf", _pdf(["Warranty is two years", "Second page text"]), chunk_chars=900)
    labels = [label for label, _ in pdf.items]
    assert labels == ["page 1", "page 2"]
    assert "Warranty is two years" in pdf.items[0][1]


def test_pack_splits_by_size_and_labels_ranges():
    items = [(f"page {i}", "x" * 400) for i in range(1, 6)]
    chunks = pack(items, 900)
    assert len(chunks) == 3
    assert chunks[0][0] == "page 1 to page 2"


def test_fts_query_is_safe_for_punctuation():
    assert fts_query('what is "widget-A" price?') == '"widget" OR "price"'
    assert fts_query("the of and") == ""


# ---------- zip safety ----------


def test_zip_rejects_path_traversal_and_absolute_paths(tmp_path: Path):
    for bad in ("../escape.md", "/etc/passwd.md", "a/../../x.md", "C:/x.md", "dir\\x.md"):
        zpath = _zip(tmp_path / "bad.zip", {bad: b"hello"})
        with zipfile.ZipFile(zpath) as zf, pytest.raises(IngestRejected):
            plan_members(zf, DocumentsConfig())


def test_zip_skips_symlinks_nested_archives_and_hidden_files(tmp_path: Path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("keep.md", "kept text")
        link = zipfile.ZipInfo("link.md")
        link.external_attr = 0o120777 << 16
        z.writestr(link, "keep.md")
        z.writestr("inner.zip", b"PK")
        z.writestr(".DS_Store", b"\x00")
        z.writestr("__MACOSX/._keep.md", b"\x00")
        z.writestr("old.doc", b"\xd0\xcf")
    path = tmp_path / "mixed.zip"
    path.write_bytes(buf.getvalue())
    with zipfile.ZipFile(path) as zf:
        members, skipped = plan_members(zf, DocumentsConfig())
    assert [m.name for m in members] == ["keep.md"]
    reasons = {s["path"]: s["reason"] for s in skipped}
    assert reasons["link.md"] == "symlink ignored"
    assert reasons["inner.zip"] == "nested archive not extracted"
    assert reasons[".DS_Store"] == "hidden or system file"
    assert "legacy" in reasons["old.doc"]


def test_zip_enforces_member_and_ratio_limits(tmp_path: Path):
    many = _zip(tmp_path / "many.zip", {"a.md": b"a", "b.md": b"b", "c.md": b"c"})
    with zipfile.ZipFile(many) as zf, pytest.raises(IngestRejected, match="limit is 2"):
        plan_members(zf, DocumentsConfig(max_members=2))

    bomb = _zip(tmp_path / "bomb.zip", {"zeros.txt": b"\0" * (11 * 1024 * 1024)})
    with zipfile.ZipFile(bomb) as zf, pytest.raises(IngestRejected, match="compression ratio"):
        plan_members(zf, DocumentsConfig())


def test_not_a_zip_is_rejected(tmp_path: Path):
    bogus = tmp_path / "x.zip"
    bogus.write_bytes(b"this is not a zip")
    store = DocumentStore(tmp_path / "d.db")
    with pytest.raises(IngestRejected, match="not a zip"):
        ingest_zip(store, bogus, name="x", cfg=DocumentsConfig())
    store.close()


# ---------- ingest, retrieval, activation ----------


def test_ingest_search_read_and_single_active_set(tmp_path: Path):
    store = DocumentStore(tmp_path / "d.db")
    summary = ingest_zip(store, _sample_zip(tmp_path / "set1.zip"), name="set one", cfg=DocumentsConfig())
    assert summary["status"] == "ready"
    assert summary["file_count"] == 3
    store.activate_set(summary["id"])

    hits = store.search("South region units")
    assert hits and hits[0]["file"] == "sales/pricing.csv"
    assert hits[0]["location"].startswith("rows")

    hits = store.search("reference code 4471")
    assert hits and hits[0]["file"] == "docs/handbook.md"

    memo = store.search("margin 41 percent")
    assert memo and memo[0]["file"] == "docs/memo.docx"

    doc = store.read("handbook.md")
    assert doc["found"] and "warranty period is 24 months" in doc["text"]
    assert store.read("missing.md")["found"] is False
    assert store.read("pricing", location="rows 9-99")["reason"].startswith("no section")

    second = _zip(tmp_path / "set2.zip", {"only.md": b"Replacement material about bolts."})
    s2 = ingest_zip(store, second, name="set two", cfg=DocumentsConfig())
    store.activate_set(s2["id"])
    assert store.search("Widget A") == []
    assert store.search("bolts")[0]["file"] == "only.md"
    count = store.conn.execute("SELECT COUNT(*) FROM document_sets").fetchone()[0]
    assert count == 1, "activating a set removes older sets and their chunks"
    store.close()


def test_failed_set_is_discarded_and_jobs_run_in_background(tmp_path: Path):
    store = DocumentStore(tmp_path / "d.db")
    upload = _zip(tmp_path / "junk.zip", {"photo.png": b"\x89PNG", "old.xls": b"\xd0"})
    jobs = IngestJobs(store, DocumentsConfig(), tmp_path / "uploads")
    jobs.submit(upload, "junk")
    job = _wait_for(jobs, ("ready", "failed"))
    assert job["state"] == "failed"
    assert "no readable documents" in (job["error"] or "")
    assert not upload.exists(), "upload is removed after ingest"
    assert store.conn.execute("SELECT COUNT(*) FROM document_sets").fetchone()[0] == 0

    good = _sample_zip(tmp_path / "good.zip")
    jobs.submit(good, "good")
    job = _wait_for(jobs, ("ready", "failed"))
    assert job["state"] == "ready" and job["set_id"]
    assert store.active_summary()["file_count"] == 3
    skipped = {s["path"] for s in store.active_set()["skipped"]}
    assert skipped == set()
    store.close()


# ---------- tools ----------


def test_document_tools_are_registered_and_dispatch(tmp_path: Path):
    names = {t["name"] for t in TOOL_DEFINITIONS}
    assert {"doc_search", "doc_read"} <= names
    assert _NAME_TO_MCP["doc_search"] == "doc.search"

    svc = TaskService(db_path=tmp_path / "t.db", force_mock_retrieval=True, documents_cfg=DocumentsConfig())
    empty = dispatch_tool(svc, "doc_search", {"query": "widget"}, turn_id="t0")
    assert empty["ok"] and empty["loaded"] is False

    summary = ingest_zip(svc.documents, _sample_zip(tmp_path / "s.zip"), name="pack", cfg=DocumentsConfig())
    svc.documents.activate_set(summary["id"])

    out = dispatch_tool(svc, "doc_search", {"query": "Gizmo units"}, turn_id="t1")
    assert out["ok"] and out["loaded"] and out["source_kind"] == "document"
    assert out["hits"][0]["file"] == "sales/pricing.csv"

    read = dispatch_tool(svc, "doc_read", {"file": "pricing.csv", "location": "rows 2-4"}, turn_id="t2")
    assert read["ok"] and read["found"]
    assert "Widget A" in read["text"] and "Gizmo" in read["text"]
    bad_loc = dispatch_tool(svc, "doc_read", {"file": "pricing.csv", "location": "rows 90"}, turn_id="t2b")
    assert bad_loc["ok"] and bad_loc["found"] and "locations" in bad_loc

    missing = dispatch_tool(svc, "doc_read", {"file": ""}, turn_id="t3")
    assert missing["ok"] is False
    svc.close()


# ---------- routing and persona ----------


class _FakeMessages:
    def __init__(self, responses: list[SimpleNamespace]):
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> SimpleNamespace:
        self.calls.append(kwargs)
        return self.responses.pop(0)


def _tool_use(name: str, args: dict[str, Any], idx: int) -> SimpleNamespace:
    block = SimpleNamespace(type="tool_use", name=name, input=args, id=f"tu{idx}")
    return SimpleNamespace(stop_reason="tool_use", content=[block])


def _final(text: str) -> SimpleNamespace:
    return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)])


def _llm_with(responses: list[SimpleNamespace]) -> tuple[AnthropicLLM, _FakeMessages]:
    llm = AnthropicLLM(api_key="test-key", model="claude-haiku-4-5")
    fake = _FakeMessages(responses)
    llm._client = SimpleNamespace(messages=fake)  # type: ignore[assignment]
    return llm, fake


def _run(llm: AnthropicLLM, text: str, routing: DocumentRouting | None) -> tuple[str, list[str]]:
    executed: list[str] = []

    def executor(name: str, args: dict[str, Any]) -> dict[str, Any]:
        executed.append(name)
        return {"ok": True, "hits": [{"file": "f.csv", "location": "rows 1-2", "text": "x"}]}

    chunks = llm.stream(
        [{"role": "user", "content": text}],
        "system",
        turn_id="t-route",
        tools_enabled=True,
        tool_executor=executor,
        document_routing=routing,
    )
    spoken = "".join(c.text for c in chunks if c.text)
    return spoken, executed


def test_document_question_forces_doc_search_then_web_for_live_facts():
    llm, fake = _llm_with(
        [
            _tool_use("doc_search", {"query": "widget A price"}, 1),
            _tool_use("web_search", {"query": "widget A current price"}, 2),
            _final("Per the sheet, 19 pesos; the web shows the same today."),
        ]
    )
    spoken, executed = _run(
        llm,
        "What is the current price of widget A in the sheet?",
        DocumentRouting(loaded=True, matches=True, set_name="pack"),
    )
    assert executed == ["doc_search", "web_search"]
    assert fake.calls[0]["tool_choice"] == {"type": "tool", "name": "doc_search"}
    assert fake.calls[1]["tool_choice"] == {"type": "tool", "name": "web_search"}
    assert "tool_choice" not in fake.calls[2]
    assert "19 pesos" in spoken


def test_document_question_without_live_facts_forces_only_doc_search():
    llm, fake = _llm_with([_tool_use("doc_search", {"query": "warranty"}, 1), _final("24 months.")])
    spoken, executed = _run(llm, "Warranty for widgets?", DocumentRouting(True, True, "pack"))
    assert executed == ["doc_search"]
    assert fake.calls[0]["tool_choice"] == {"type": "tool", "name": "doc_search"}
    assert "tool_choice" not in fake.calls[1]
    assert spoken == "24 months."


def test_generic_question_answered_by_documents_skips_web():
    # "What is ...?" is an info ask, so it would force web search without documents.
    # When the loaded set matches, only time-sensitive wording still needs the web.
    llm, fake = _llm_with([_tool_use("doc_search", {"query": "overtime"}, 1), _final("1.25 times.")])
    _, executed = _run(llm, "What is the overtime pay rate?", DocumentRouting(True, True, "pack"))
    assert executed == ["doc_search"]
    assert "tool_choice" not in fake.calls[1]


def test_session_local_turn_is_not_routed_to_documents():
    llm, fake = _llm_with([_final("Okay.")])
    _, executed = _run(llm, "set a timer for five minutes", DocumentRouting(True, True, "pack"))
    assert executed == []
    assert "tool_choice" not in fake.calls[0]


def test_no_document_match_leaves_routing_to_the_model():
    llm, fake = _llm_with([_final("Hello there.")])
    _run(llm, "I just want to chat about nothing in particular", DocumentRouting(True, False, "pack"))
    assert "tool_choice" not in fake.calls[0]


def test_mock_llm_answers_from_document_hit(tmp_path: Path):
    svc = TaskService(db_path=tmp_path / "m.db", force_mock_retrieval=True, documents_cfg=DocumentsConfig())
    summary = ingest_zip(svc.documents, _sample_zip(tmp_path / "m.zip"), name="pack", cfg=DocumentsConfig())
    svc.documents.activate_set(summary["id"])
    chunks = MockLLM().stream(
        [{"role": "user", "content": "What is the warranty period?"}],
        "system",
        turn_id="m1",
        tools_enabled=True,
        tool_executor=lambda n, a: dispatch_tool(svc, n, a, turn_id="m1"),
        document_routing=DocumentRouting(True, True, "pack"),
    )
    spoken = "".join(c.text for c in chunks if c.text)
    assert "handbook.md" in spoken or "memo" in spoken or "pricing.csv" in spoken
    svc.close()


def test_persona_adds_document_first_rules_only_when_loaded():
    plain = build_system_prompt()
    assert "Reference documents" not in plain
    loaded = build_system_prompt(
        document_set={"name": "Q3 pack", "file_count": 2, "files": ["sales/pricing.csv", "docs/memo.docx"]}
    )
    assert "Reference documents" in loaded
    assert "call doc_search first" in loaded
    assert "sales/pricing.csv" in loaded
    assert "Never answer document questions from training" in loaded


def test_job_status_is_safe_before_any_upload(tmp_path: Path):
    jobs = IngestJobs(DocumentStore(tmp_path / "e.db"), DocumentsConfig(), tmp_path / "u")
    assert jobs.status() is None
    assert jobs.busy() is False

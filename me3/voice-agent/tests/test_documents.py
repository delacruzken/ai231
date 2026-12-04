"""MEX4: document extraction, zip safety, FTS retrieval, tools, and document-first routing."""

from __future__ import annotations

import io
import json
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


def test_format_detection_covers_common_document_types():
    assert format_for("a/B.MD") == ("md", None)
    assert format_for("x.markdown") == ("md", None)
    assert format_for("old.doc") == ("doc", None)  # legacy: best-effort text scan
    for path, fmt in [("a.htm", "html"), ("a.json", "json"), ("a.XML", "xml"), ("a.rtf", "rtf"),
                      ("a.odt", "odt"), ("a.ods", "ods"), ("a.odp", "odp"), ("a.epub", "epub"),
                      ("a.tsv", "tsv"), ("notes.log", "txt"), ("conf.yaml", "txt")]:
        assert format_for(path) == (fmt, None), path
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
    chunks = pack(items, 900, overlap_chars=0)
    assert len(chunks) == 3
    assert chunks[0][0] == "page 1 to page 2"
    # Default overlap may add chunks; first flush is still the opening pages.
    with_overlap = pack(items, 900)
    assert with_overlap[0][0] == "page 1 to page 2"
    assert len(with_overlap) >= 3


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
        z.writestr("tool.exe", b"MZ")
    path = tmp_path / "mixed.zip"
    path.write_bytes(buf.getvalue())
    with zipfile.ZipFile(path) as zf:
        members, skipped = plan_members(zf, DocumentsConfig())
    assert [m.name for m in members] == ["keep.md"]
    reasons = {s["path"]: s["reason"] for s in skipped}
    assert reasons["link.md"] == "symlink ignored"
    assert reasons["inner.zip"] == "nested archive not extracted"
    assert reasons[".DS_Store"] == "hidden or system file"
    assert "unsupported" in reasons["tool.exe"]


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
    assert {"doc_search", "doc_read", "doc_list"} <= names
    assert _NAME_TO_MCP["doc_search"] == "doc.search"
    assert _NAME_TO_MCP["doc_list"] == "doc.list"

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


def test_chit_chat_does_not_force_a_document_search():
    llm, fake = _llm_with([_final("Hello there.")])
    _run(llm, "Hello there", DocumentRouting(True, False, "pack"))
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
    assert "warranty period is 24 months" in spoken and "handbook" not in spoken
    svc.close()


def test_persona_adds_document_first_rules_only_when_loaded():
    plain = build_system_prompt()
    assert "Reference documents" not in plain
    loaded = build_system_prompt(
        document_set={
            "name": "Q3 pack",
            "status": "ready",
            "file_count": 2,
            "formats": {"csv": 1, "docx": 1},
            "folders": ["sales", "docs"],
        }
    )
    assert "Reference documents" in loaded
    assert "call doc_search first" in loaded
    assert "Top-level folders: sales, docs" in loaded
    assert "Do not volunteer file paths" in loaded
    assert "Never answer from training memory" in loaded
    assert "Indexing is still running" not in loaded


def test_persona_lists_small_ready_set_files():
    prompt = build_system_prompt(
        document_set={
            "name": "me4",
            "status": "ready",
            "file_count": 2,
            "formats": {"pdf": 1, "xlsx": 1},
            "folders": ["me4"],
            "files": ["Curriculum.pdf", "Inventory.xlsx"],
        }
    )
    assert "Files in this set: Curriculum.pdf, Inventory.xlsx" in prompt
    assert "doc_list" in prompt


def test_persona_flags_partial_index_and_never_lists_files():
    prompt = build_system_prompt(
        document_set={
            "name": "big",
            "status": "indexing",
            "file_count": 40,
            "expected_files": 900,
            "formats": {"pdf": 40},
            "folders": [],
            "files": ["secret/path/report.pdf"],
        }
    )
    assert "40 of 900 files done" in prompt
    assert "report.pdf" not in prompt
    assert "Files in this set" not in prompt


def test_job_status_is_safe_before_any_upload(tmp_path: Path):
    jobs = IngestJobs(DocumentStore(tmp_path / "e.db"), DocumentsConfig(), tmp_path / "u")
    assert jobs.status() is None
    assert jobs.busy() is False


# ---------- more formats ----------


def _odf(fmt: str, body: str) -> bytes:
    ns = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
          'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
          'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
          'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("content.xml", f'<?xml version="1.0"?><office:document-content {ns}><office:body>{body}</office:body></office:document-content>')
    return buf.getvalue()


def test_extract_html_json_xml_rtf_tsv():
    page = b"<html><head><title>T</title><style>p{}</style></head><body><h1>Refund policy</h1><p>Refunds take <b>14</b> days.</p><script>x=1</script></body></html>"
    text = pack(extract("html", page, chunk_chars=900).items, 900)[0][1]
    assert "Refunds take 14 days." in text and "x=1" not in text

    js = b'{"clinic": {"hours": "08:00-17:00", "staff": [{"name": "Dr Reyes", "role": "pediatrician"}]}}'
    text = pack(extract("json", js, chunk_chars=900).items, 900)[0][1]
    assert "clinic.hours: 08:00-17:00" in text and "clinic.staff[0].name: Dr Reyes" in text

    xml = b"<root><item><sku>A-1</sku><price>19.50</price></item></root>"
    text = pack(extract("xml", xml, chunk_chars=900).items, 900)[0][1]
    assert "sku: A-1" in text and "price: 19.50" in text

    rtf = rb"{\rtf1\ansi{\fonttbl{\f0 Arial;}}\f0 Quarterly revenue was \b 4.2 million\b0 .\par Next line.}"
    text = pack(extract("rtf", rtf, chunk_chars=900).items, 900)[0][1]
    assert "Quarterly revenue was 4.2 million" in text and "fonttbl" not in text and "Arial" not in text

    tsv = extract("tsv", b"Name\tQty\nBolt\t40\n", chunk_chars=900)
    assert "Name: Bolt | Qty: 40" in pack(tsv.items, 900)[0][1]


def test_extract_opendocument_and_epub():
    odt = _odf("odt", "<office:text><text:h>Intro</text:h><text:p>Torque is <text:span>35 Nm</text:span>.</text:p></office:text>")
    assert "Torque is 35 Nm." in pack(extract("odt", odt, chunk_chars=900).items, 900)[0][1]

    odp = _odf("odp", '<office:presentation><draw:page draw:name="a"><text:p>Launch Q3</text:p></draw:page></office:presentation>')
    items = extract("odp", odp, chunk_chars=900).items
    assert items[0][0] == "slide 1" and "Launch Q3" in items[0][1]

    ods = _odf("ods", '<office:spreadsheet><table:table table:name="Stock"><table:table-row><table:table-cell><text:p>Item</text:p></table:table-cell>'
               '<table:table-cell><text:p>Qty</text:p></table:table-cell></table:table-row><table:table-row><table:table-cell><text:p>Bolt</text:p></table:table-cell>'
               '<table:table-cell><text:p>40</text:p></table:table-cell></table:table-row></table:table></office:spreadsheet>')
    text = pack(extract("ods", ods, chunk_chars=900).items, 900)[0][1]
    assert "Item: Bolt" in text and "Qty: 40" in text

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("OEBPS/ch1.xhtml", "<html><body><p>Call me Ishmael.</p></body></html>")
    items = extract("epub", buf.getvalue(), chunk_chars=900).items
    assert "Call me Ishmael." in items[0][1] and items[0][0].startswith("chapter 1")


def test_legacy_binary_scan_recovers_words_and_flags_best_effort():
    blob = b"\xd0\xcf\x11\xe0" + b"\x00" * 40 + b"The warranty period is twenty four months.\r" + b"\x01\x02" + "Spare parts: Zebra".encode("utf-16le") + b"\x00" * 8
    res = extract("doc", blob, chunk_chars=900)
    text = pack(res.items, 900)[0][1]
    assert "warranty period is twenty four months" in text and "Spare parts: Zebra" in text
    assert any("best-effort" in n for n in res.notes)


def test_extract_enforces_text_cap_and_streams_big_sheets():
    big = "\n\n".join(f"Paragraph number {i} " + "word " * 40 for i in range(400)).encode()
    res = extract("txt", big, chunk_chars=900, max_file_chars=20_000)
    assert sum(len(t) for _l, t in res.items) <= 20_000 + 900
    assert any("capped" in n for n in res.notes)

    rows = [["Id", "Qty"]] + [[f"R{i}", i] for i in range(1, 2001)]
    xlsx = extract("xlsx", _xlsx({"Big": rows}), chunk_chars=900)
    joined = "\n".join(t for _l, t in xlsx.items)
    assert "Id: R2000 | Qty: 2000" in joined


# ---------- scale: store, parallel ingest, retrieval ----------


def _many_files_zip(path: Path, n: int) -> Path:
    files = {f"dept{i % 7}/note{i}.md": f"# Note {i}\n\nRoutine filler about scheduling item {i}.".encode() for i in range(n)}
    files["dept3/special.md"] = b"The turbine overhaul interval is 8000 flight hours."
    files["bad.pdf"] = b"%PDF-1.4 not really a pdf"
    return _zip(path, files)


def test_parallel_ingest_matches_inline_and_survives_a_bad_file(tmp_path: Path):
    z = _many_files_zip(tmp_path / "many.zip", 60)
    inline_store = DocumentStore(tmp_path / "a.db")
    a = ingest_zip(inline_store, z, name="inline", cfg=DocumentsConfig(workers=1))
    pooled_store = DocumentStore(tmp_path / "b.db")
    events: list[dict[str, Any]] = []
    b = ingest_zip(pooled_store, z, name="pool", cfg=DocumentsConfig(workers=2, parallel_min_members=10),
                   progress=events.append, activate_early=True)
    for res in (a, b):
        assert res["status"] == "ready" and res["file_count"] == 61, res
        assert any(s["path"] == "bad.pdf" for s in res["skipped"])
    assert a["chunk_count"] == b["chunk_count"]
    assert events[-1]["done"] == events[-1]["total"] == 62
    assert pooled_store.search("turbine overhaul interval")[0]["file"] == "dept3/special.md"
    inline_store.close()
    pooled_store.close()


def test_set_is_searchable_while_indexing_and_summary_has_no_file_names(tmp_path: Path):
    store = DocumentStore(tmp_path / "w.db")
    set_id = store.create_set("big pack", expected_files=3, activate=True)
    store.add_document(set_id, "secret/plan.md", "md", 10, [("lines 1-2", "The reactor coolant limit is 310 degrees.")], commit=False)
    assert store.search("coolant limit")[0]["file"] == "secret/plan.md", "visible before commit"
    store.commit()
    summary = store.active_summary()
    assert summary["status"] == "indexing" and summary["expected_files"] == 3 and summary["file_count"] == 1
    # While indexing, keep paths out of the prompt summary (partial inventories via doc_list).
    assert "files" not in summary
    assert "plan.md" not in json.dumps(summary)
    assert store.recover_interrupted() == 1
    ready = store.active_summary()
    assert ready["status"] == "ready"
    assert ready["files"] == ["plan.md"]
    listing = store.list_files()
    assert listing["loaded"] and listing["file_count"] == 1
    assert listing["files"][0]["name"] == "plan.md"
    store.close()


def test_pack_overlap_carries_entity_header_into_next_chunk():
    items = [
        ("p1", "006 · Previous Branch [PHX-0001]"),
        ("p2", "Address line for previous branch only."),
        ("p3", "007 · 7-Eleven San Juan Corner [PHB-5524]"),
        ("p4", "Store Profile: Flagship · Staff 18 · POS lanes 4"),
        ("p5", "008 · Next Branch [PHX-0002]"),
    ]
    chunks = pack(items, chunk_chars=90, overlap_chars=50)
    assert len(chunks) >= 2
    # Some later chunk must show both the San Juan title and the staff/POS figures.
    joined = "\n---\n".join(t for _loc, t in chunks)
    assert "PHB-5524" in joined and "Staff 18" in joined
    assert any(
        "San Juan Corner" in text and "Staff 18" in text for _loc, text in chunks
    )


def test_search_stitches_neighbor_chunk_for_branch_header(tmp_path: Path):
    store = DocumentStore(tmp_path / "stitch.db")
    set_id = store.create_set("branches", activate=True)
    store.add_document(
        set_id,
        "dir.docx",
        "docx",
        1,
        [
            (
                "paragraphs 1-2",
                "006 · Other Branch [PHX-1]\nLogistics done.\n"
                "007 · 7-Eleven San Juan Corner [PHB-5524]\nAddress: San Juan",
            ),
            (
                "paragraphs 3-4",
                "Email: glenn.borja@phb-5524.example.com\n"
                "Store Profile: Flagship · Staff 18 · POS lanes 4\n"
                "008 · Tagum View [PHM-9354]",
            ),
        ],
    )
    hits = store.search("Staff 18 POS lanes 4 PHB-5524", limit=3, max_chars=400)
    assert hits
    top = hits[0]["text"]
    assert "Staff 18" in top and "POS lanes 4" in top
    assert "San Juan Corner" in top
    assert "PHB-5524" in top
    store.close()


def test_search_multi_finds_vocabulary_mismatch_via_alternate_wording(tmp_path: Path):
    store = DocumentStore(tmp_path / "m.db")
    set_id = store.create_set("hr", activate=True)
    store.add_document(set_id, "hr/policy.md", "md", 1, [
        ("lines 1-3", "Annual leave entitlement: regular employees receive 20 days of paid vacation."),
        ("lines 4-6", "The office kitchen is cleaned every Friday by the facilities team."),
    ])
    assert store.search("how much time off do staff get") == [] or "leave" not in store.search("how much time off do staff get")[0]["text"]
    hits = store.search_multi(["how much time off do staff get", "annual leave entitlement days vacation"])
    assert hits and "20 days" in hits[0]["text"]
    store.close()


def test_doc_search_tool_accepts_alternate_queries(tmp_path: Path):
    svc = TaskService(db_path=tmp_path / "t.db", force_mock_retrieval=True, documents_cfg=DocumentsConfig())
    s = ingest_zip(svc.documents, _many_files_zip(tmp_path / "x.zip", 12), name="pack", cfg=DocumentsConfig(workers=1))
    svc.documents.activate_set(s["id"])
    out = dispatch_tool(svc, "doc_search", {"query": "engine servicing schedule", "alternate_queries": ["turbine overhaul interval hours"]}, turn_id="a1")
    assert out["ok"] and "dept3/special.md" in [h["file"] for h in out["hits"]]
    svc.close()


def test_weak_document_evidence_falls_back_to_web_search():
    weak = {"ok": True, "hits": [{"file": "a.md", "location": "line 1", "text": "unrelated cafeteria menu"}]}

    def executor(name: str, args: dict[str, Any]) -> dict[str, Any]:
        return weak if name == "doc_search" else {"ok": True, "evidence": []}

    llm, fake = _llm_with([
        _tool_use("doc_search", {"query": "gold coast timeshare occupancy", "alternate_queries": ["resort occupancy rate"]}, 1),
        _tool_use("web_search", {"query": "gold coast occupancy"}, 2),
        _final("The documents do not cover it; the web says about 70 percent."),
    ])
    chunks = llm.stream([{"role": "user", "content": "What is the occupancy at the Gold Coast resort?"}], "system",
                        turn_id="w1", tools_enabled=True, tool_executor=executor,
                        document_routing=DocumentRouting(True, False, "pack"))
    spoken = "".join(c.text for c in chunks if c.text)
    assert fake.calls[1]["tool_choice"] == {"type": "tool", "name": "web_search"}
    assert "70 percent" in spoken


def test_good_document_evidence_does_not_trigger_web_fallback():
    strong = {"ok": True, "hits": [{"file": "a.md", "location": "line 1", "text": "Overtime pay rate is 1.25 times the hourly rate."}]}
    llm, fake = _llm_with([
        _tool_use("doc_search", {"query": "overtime pay rate", "alternate_queries": ["extra hours wage multiplier"]}, 1),
        _final("1.25 times."),
    ])
    chunks = llm.stream([{"role": "user", "content": "How is overtime paid?"}], "system", turn_id="w2",
                        tools_enabled=True, tool_executor=lambda n, a: strong, document_routing=DocumentRouting(True, False, "pack"))
    "".join(c.text for c in chunks if c.text)
    assert "tool_choice" not in fake.calls[1]


def test_long_text_split_keeps_a_straddling_fact_whole_in_one_chunk():
    fact = "The calibration interval for the Orion43 valve assembly is 2184 operating hours."
    for pad in range(0, 120, 7):  # slide the fact across the 900 character boundary
        text = ("Filler sentence number one is here. " * 25)[: 800 + pad] + " " + fact + " " + "Trailing words follow here. " * 30
        res = extract("txt", text.encode(), chunk_chars=900)
        chunks = pack(res.items, 900)
        assert any(fact in c for _loc, c in chunks), pad

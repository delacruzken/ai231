"""Fresh-run wipe: documents + jobs cleared on reset_for_fresh_run."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from me3.delegation.service import DelegationService
from me3.documents.store import DocumentStore
from me3.session.controller import SessionController
from me3.tasks.service import TaskService


def test_task_clear_documents(tmp_path: Path):
    db = tmp_path / "t.db"
    tasks = TaskService(db_path=db, force_mock_retrieval=True)
    docs = tasks.documents
    set_id = docs.create_set("pack", expected_files=1, activate=True)
    docs.add_document(set_id, "a.md", "md", 3, [("lines 1-1", "hello world")])
    docs.finish_set(set_id, status="ready", skipped=[])
    assert docs.active_summary()["file_count"] == 1

    assert tasks.clear_documents() == 1
    assert docs.active_summary() is None
    # Session tool reset must not wipe documents (upload-while-OFF flow).
    set_id = docs.create_set("pack2", expected_files=1, activate=True)
    docs.add_document(set_id, "b.md", "md", 3, [("lines 1-1", "still here")])
    docs.finish_set(set_id, status="ready", skipped=[])
    tasks.reset_for_session()
    assert docs.active_summary()["file_count"] == 1
    tasks.close()


def test_jobs_reset_wipes_uuid_workspaces(tmp_path: Path):
    ws = tmp_path / "workspaces"
    job_dir = ws / "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    job_dir.mkdir(parents=True)
    (job_dir / "index.html").write_text("<html></html>", encoding="utf-8")
    keep = ws / "documents"
    keep.mkdir()
    (keep / "keep.txt").write_text("x", encoding="utf-8")

    svc = DelegationService(db_path=tmp_path / "j.db", workspaces_dir=ws, force_mock=True)
    out = svc.reset_for_session()
    assert out["workspaces_removed"] == 1
    assert not job_dir.exists()
    assert (keep / "keep.txt").is_file()
    svc.close()


def test_controller_fresh_run_clears_docs_and_transcript(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ME3_FORCE_MOCK", "1")
    # Avoid touching the live Pi/laptop me3.db — point state at tmp.
    monkeypatch.setattr("me3.state.db.database_path", lambda: tmp_path / "me3.db")
    ctrl = SessionController()
    ctrl.probe_readiness = MagicMock()  # type: ignore
    ctrl.transcript.append({"type": "transcript", "text": "hi", "role": "user"})

    docs: DocumentStore = ctrl.tasks.documents
    set_id = docs.create_set("me4", expected_files=1, activate=True)
    docs.add_document(set_id, "me4/a.pdf", "pdf", 10, [("page 1", "curriculum")])
    docs.finish_set(set_id, status="ready", skipped=[])
    assert docs.active_summary() is not None

    summary = ctrl.reset_for_fresh_run(reason="test")
    assert docs.active_summary() is None
    assert ctrl.transcript == []
    assert summary["reason"] == "test"
    assert summary["document_sets_cleared"] == 1

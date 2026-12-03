"""Document upload API: raw zip, loose files / folder, import from disk, clear. TestClient, no mic."""

from __future__ import annotations

import io
import json
import time
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

AUTH = {"Authorization": "Bearer test-token"}


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


@pytest.fixture()
def api(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("ME3_UI_TOKEN", "test-token")
    import me3.app.server as server
    from me3.documents.store import DocumentStore
    from me3.session.controller import SessionController

    monkeypatch.setattr(server, "ROOT", tmp_path)
    ctrl = SessionController()
    ctrl.tasks.documents.close()
    ctrl.tasks.documents = DocumentStore(tmp_path / "docs.db")
    ctrl.start_backend = MagicMock()
    ctrl.shutdown = MagicMock()
    app = server.create_app(controller=ctrl)
    with TestClient(app) as client:
        yield client, ctrl, tmp_path


def _wait_ready(client: TestClient) -> dict:
    for _ in range(100):
        job = client.get("/api/documents/status", headers=AUTH).json()["job"]
        if job and job["state"] in ("ready", "failed"):
            return job
        time.sleep(0.1)
    raise AssertionError("indexing did not finish")


def test_upload_requires_the_ui_token(api):
    client, _ctrl, _ = api
    assert client.put("/api/documents/raw", content=b"PK\x03\x04").status_code == 401
    assert client.get("/api/documents").status_code == 401


def test_raw_zip_upload_is_indexed_and_searchable(api):
    client, ctrl, _ = api
    data = _zip_bytes({"hr/leave.md": b"Annual leave is 20 days for regular staff.", "ops/x.csv": b"A,B\n1,2\n"})
    r = client.put("/api/documents/raw?name=hr-pack", content=data, headers={**AUTH, "Content-Type": "application/zip"})
    assert r.status_code == 202, r.text
    job = _wait_ready(client)
    assert job["state"] == "ready", job
    body = client.get("/api/documents", headers=AUTH).json()
    assert body["summary"]["name"] == "hr-pack" and body["summary"]["file_count"] == 2
    assert ctrl.tasks.documents.search("annual leave days")[0]["file"] == "hr/leave.md"


def test_non_zip_raw_body_is_rejected(api):
    client, _ctrl, _ = api
    r = client.put("/api/documents/raw", content=b"just text", headers=AUTH)
    assert r.status_code == 400


def test_folder_upload_keeps_relative_paths_and_loose_files_are_packed(api):
    client, ctrl, _ = api
    files = [
        ("files", ("a.md", b"The turbine overhaul interval is 8000 hours.", "text/markdown")),
        ("files", ("b.md", b"Cafeteria opens at seven.", "text/markdown")),
        ("files", ("b.md", b"Duplicate name, second copy about forklifts.", "text/markdown")),
    ]
    paths = json.dumps(["plant/docs/a.md", "plant/docs/b.md", "plant/docs/b.md"])
    r = client.post("/api/documents/files", files=files, data={"paths": paths}, headers=AUTH)
    assert r.status_code == 202, r.text
    assert _wait_ready(client)["state"] == "ready"
    summary = client.get("/api/documents", headers=AUTH).json()["summary"]
    assert summary["file_count"] == 3 and summary["name"] == "3 files"
    assert ctrl.tasks.documents.search("turbine overhaul interval")[0]["file"] == "plant/docs/a.md"
    assert ctrl.tasks.documents.search("forklifts")[0]["file"].startswith("plant/docs/b")


@pytest.mark.parametrize("bad", ["../escape.md", "a/../../b.md", "C:/x.md"])
def test_folder_upload_rejects_unsafe_paths(api, bad):
    client, _ctrl, _ = api
    r = client.post(
        "/api/documents/files",
        files=[("files", ("x.md", b"hello", "text/markdown"))],
        data={"paths": json.dumps([bad])},
        headers=AUTH,
    )
    assert r.status_code == 400
    assert client.get("/api/documents/status", headers=AUTH).json()["job"] is None


def test_import_from_incoming_dir_only_and_file_is_kept(api):
    client, ctrl, root = api
    incoming = root / "workspaces" / "documents" / "incoming"
    incoming.mkdir(parents=True)
    (incoming / "pack.zip").write_bytes(_zip_bytes({"n.md": b"Imported fact about warehouse racking."}))
    (root / "secret.zip").write_bytes(_zip_bytes({"s.md": b"outside"}))
    assert client.post("/api/documents/import", json={"file": "../../../secret.zip"}, headers=AUTH).status_code == 404
    assert client.post("/api/documents/import", json={"file": "missing.zip"}, headers=AUTH).status_code == 404
    r = client.post("/api/documents/import", json={"file": "pack.zip"}, headers=AUTH)
    assert r.status_code == 202, r.text
    assert _wait_ready(client)["state"] == "ready"
    assert (incoming / "pack.zip").exists(), "imported zip is left in place"
    assert ctrl.tasks.documents.search("warehouse racking")


def test_delete_clears_the_loaded_set(api):
    client, ctrl, _ = api
    client.put("/api/documents/raw", content=_zip_bytes({"a.md": b"Something to remove."}), headers=AUTH)
    assert _wait_ready(client)["state"] == "ready"
    assert client.delete("/api/documents", headers=AUTH).status_code == 200
    body = client.get("/api/documents", headers=AUTH).json()
    assert body["summary"] is None and ctrl.tasks.documents.search("remove") == []

"""Phase 7: sanitize, mock publish, confirm gate, idempotency."""

from __future__ import annotations

from pathlib import Path

from me3.mcp.common import RequestMeta
from me3.publication.sanitize import validate_source
from me3.publication.service import PublicationService


def _site(tmp: Path, *, poison: bool = False) -> Path:
    site = tmp / ("poison" if poison else "site")
    site.mkdir(parents=True, exist_ok=True)
    (site / "index.html").write_text("<html><body>Hello ME3</body></html>\n", encoding="utf-8")
    if poison:
        (site / ".env").write_text("SECRET=1\n", encoding="utf-8")
    return site


def test_validate_rejects_env(tmp_path: Path):
    good = validate_source(_site(tmp_path))
    assert good["ok"] is True
    bad = validate_source(_site(tmp_path, poison=True))
    assert bad["ok"] is False


def test_confirm_required(tmp_path: Path):
    svc = PublicationService(force_mock=True, db_path=tmp_path / "p.db")
    site = _site(tmp_path)
    r = svc.handle("publish.site", source_dir=str(site), confirm=False)
    assert not r.ok
    assert "confirm" in (r.error.message if r.error else "").lower()
    svc.close()


def test_mock_publish_and_status(tmp_path: Path):
    svc = PublicationService(force_mock=True, db_path=tmp_path / "p.db")
    site = _site(tmp_path)
    r = svc.handle(
        "publish.site",
        RequestMeta(idempotency_key="same"),
        source_dir=str(site),
        confirm=True,
        message="test",
    )
    assert r.ok
    assert r.data["publication"]["commit_sha"]
    assert r.data["pages"]["ok"] is True
    replay = svc.handle(
        "publish.site",
        RequestMeta(idempotency_key="same"),
        source_dir=str(site),
        confirm=True,
    )
    assert replay.data.get("idempotent_replay") is True
    status = svc.handle("publish.status")
    assert status.ok
    assert len(status.data["recent"]) >= 1
    svc.close()


def test_create_repo_with_readme(tmp_path: Path):
    from me3.publication.repo_name import extract_repo_name, slugify_repo_name, wants_create_repo

    spec = (
        "Create a GitHub repository named Agriculture Learning Weekly, summarizing "
        "recent agricultural news from last week."
    )
    assert wants_create_repo(spec)
    assert extract_repo_name(spec) == "Agriculture Learning Weekly"
    assert slugify_repo_name("Agriculture Learning Weekly") == "Agriculture-Learning-Weekly"

    svc = PublicationService(force_mock=True, db_path=tmp_path / "repo.db")
    blocked = svc.handle(
        "publish.repo",
        name="Agriculture Learning Weekly",
        readme="# Agriculture Learning Weekly\n\nCorn harvest near complete.\n",
        confirm=False,
    )
    assert not blocked.ok
    ok = svc.handle(
        "publish.repo",
        RequestMeta(idempotency_key="repo-1"),
        name="Agriculture Learning Weekly",
        readme="# Agriculture Learning Weekly\n\nCorn harvest near complete.\n",
        confirm=True,
    )
    assert ok.ok
    repo = ok.data["repository"]
    assert repo["repo"] == "Agriculture-Learning-Weekly"
    assert "github.com" in repo["html_url"]
    assert repo.get("pages_url")
    assert "README.md" in (repo.get("files") or ["README.md"])
    assert ok.data["publication"]["status"] == "repo_created"
    svc.close()


def test_mock_readme_from_create_repo_spec(tmp_path: Path):
    from me3.delegation.mock_worker import write_mock_site

    spec = (
        "Create a GitHub repository named Agriculture Learning Weekly with a summary of "
        "recent agricultural news. Include sections on: 1) U.S. crop harvests (corn at 97%), "
        "2) grain market prices."
    )
    arts = write_mock_site(tmp_path / "ws", spec)
    readme = (tmp_path / "ws" / "README.md").read_text(encoding="utf-8")
    assert "Agriculture Learning Weekly" in readme
    assert "corn at 97%" in readme.lower() or "Corn" in readme
    assert "OpenCode was offline" in readme
    assert any(a["path"].endswith("README.md") for a in arts)


def test_empty_repo_seeds_via_contents_api():
    """Git Data blobs return 409 on empty repos; Contents API must create the first commit."""
    from me3.publication.github import GitHubPublisher

    calls: list[tuple[str, str]] = []
    state = {"seeded": False, "blobs": 0}

    def fake_request(method, path, *, body=None, raw=False):
        calls.append((method, path))
        if method == "POST" and path.endswith("/git/blobs"):
            if not state["seeded"]:
                raise RuntimeError(f"GitHub POST {path} HTTP 409: Git Repository is empty.")
            state["blobs"] += 1
            return {"sha": f"blob{state['blobs']}"}
        if method == "PUT" and "/contents/" in path:
            state["seeded"] = True
            return {"commit": {"sha": "commit-seed", "html_url": "https://example/c"}, "content": {"sha": "c1"}}
        if method == "GET" and "/git/ref/heads/" in path:
            if not state["seeded"]:
                raise RuntimeError(f"GitHub GET {path} HTTP 409: empty")
            return {"object": {"sha": "head0"}}
        if method == "GET" and "/git/commits/" in path:
            return {"tree": {"sha": "tree0"}, "sha": "head0"}
        if method == "POST" and path.endswith("/git/trees"):
            return {"sha": "tree1"}
        if method == "POST" and path.endswith("/git/commits"):
            return {"sha": "commit-final", "html_url": "https://example/final"}
        if method == "PATCH" and "/git/refs/" in path:
            return {}
        raise AssertionError(f"unexpected {method} {path}")

    pub = GitHubPublisher(token="x", owner="delacruzken", repo="ai231")
    pub._request = fake_request  # type: ignore[method-assign]
    out = pub._commit_files_empty_repo(
        "delacruzken",
        "Dragon-Fruit-Agriculture-News",
        {
            "README.md": b"# Dragon Fruit\n",
            "index.html": b"<html></html>\n",
            "styles.css": b"body{}\n",
        },
        message="Initial site",
    )
    assert out["sha"] == "commit-final"
    assert any(m == "PUT" and path.endswith("/contents/README.md") for m, path in calls)
    assert state["blobs"] == 2

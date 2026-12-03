"""GitHub Contents / Git Data API client for Pages publication."""

from __future__ import annotations

import base64
import json
import logging
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from uuid import uuid4

from me3.publication.sanitize import collect_publishable_files

logger = logging.getLogger("me3.publication.github")

API = "https://api.github.com"


class GitHubPublisher:
    def __init__(
        self,
        *,
        token: str,
        owner: str,
        repo: str,
        branch: str = "main",
        site_root: str = "docs",
        pages_url: str | None = None,
        timeout_s: float = 45.0,
    ):
        self.token = token.strip()
        self.owner = owner.strip()
        self.repo = repo.strip()
        self.branch = branch.strip() or "main"
        self.site_root = (site_root or "docs").strip().strip("/")
        self.pages_url_override = (pages_url or "").strip() or None
        self.timeout_s = timeout_s

    @property
    def provider(self) -> str:
        return "github"

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        raw: bool = False,
    ) -> Any:
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            f"{API}{path}",
            data=data,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "me3-voice-agent",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw_body = resp.read()
                if raw:
                    return raw_body
                if not raw_body:
                    return {}
                return json.loads(raw_body.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:800]
            logger.warning("github %s %s → %s %s", method, path, exc.code, detail)
            raise RuntimeError(f"GitHub {method} {path} HTTP {exc.code}: {detail}") from exc

    def health(self) -> dict[str, Any]:
        try:
            meta = self._request("GET", f"/repos/{self.owner}/{self.repo}")
            return {
                "healthy": True,
                "provider": self.provider,
                "owner": self.owner,
                "repo": self.repo,
                "default_branch": meta.get("default_branch"),
                "private": meta.get("private"),
            }
        except Exception as exc:
            return {"healthy": False, "provider": self.provider, "error": str(exc)[:300]}

    def pages_info(self) -> dict[str, Any]:
        try:
            info = self._request("GET", f"/repos/{self.owner}/{self.repo}/pages")
        except RuntimeError as exc:
            if "404" in str(exc):
                return {
                    "configured": False,
                    "html_url": self.default_pages_url(),
                    "status": "not_configured",
                }
            raise
        return {
            "configured": True,
            "html_url": info.get("html_url") or self.default_pages_url(),
            "status": info.get("status"),
            "build_type": info.get("build_type"),
            "source": info.get("source"),
        }

    def default_pages_url(self) -> str:
        if self.pages_url_override:
            return self.pages_url_override.rstrip("/")
        # user/org site vs project site
        if self.repo.lower() == f"{self.owner.lower()}.github.io":
            return f"https://{self.owner}.github.io"
        return f"https://{self.owner}.github.io/{self.repo}"

    def publish_directory(
        self,
        source_dir: Path,
        *,
        message: str | None = None,
        confirm: bool = False,
    ) -> dict[str, Any]:
        if not confirm:
            raise RuntimeError("confirm=true is required for live GitHub publication")
        files, rejects = collect_publishable_files(source_dir)
        if not files:
            raise RuntimeError("nothing to publish: " + "; ".join(rejects[:8]))

        source_dir = source_dir.resolve()
        ref = self._request("GET", f"/repos/{self.owner}/{self.repo}/git/ref/heads/{self.branch}")
        head_sha = ref["object"]["sha"]
        commit = self._request("GET", f"/repos/{self.owner}/{self.repo}/git/commits/{head_sha}")
        base_tree = commit["tree"]["sha"]

        tree_items: list[dict[str, Any]] = []
        published: list[str] = []
        for path in files:
            rel = path.relative_to(source_dir).as_posix()
            dest = f"{self.site_root}/{rel}" if self.site_root else rel
            content = path.read_bytes()
            blob = self._request(
                "POST",
                f"/repos/{self.owner}/{self.repo}/git/blobs",
                body={
                    "content": base64.b64encode(content).decode("ascii"),
                    "encoding": "base64",
                },
            )
            tree_items.append(
                {
                    "path": dest,
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob["sha"],
                }
            )
            published.append(dest)

        tree = self._request(
            "POST",
            f"/repos/{self.owner}/{self.repo}/git/trees",
            body={"base_tree": base_tree, "tree": tree_items},
        )
        msg = (message or f"ME3 publish {uuid4().hex[:8]}").strip()
        new_commit = self._request(
            "POST",
            f"/repos/{self.owner}/{self.repo}/git/commits",
            body={
                "message": msg,
                "tree": tree["sha"],
                "parents": [head_sha],
            },
        )
        self._request(
            "PATCH",
            f"/repos/{self.owner}/{self.repo}/git/refs/heads/{self.branch}",
            body={"sha": new_commit["sha"]},
        )
        pages = self.pages_info()
        return {
            "provider": self.provider,
            "commit_sha": new_commit["sha"],
            "commit_url": new_commit.get("html_url")
            or f"https://github.com/{self.owner}/{self.repo}/commit/{new_commit['sha']}",
            "branch": self.branch,
            "files": published,
            "file_count": len(published),
            "pages": pages,
            "pages_url": pages.get("html_url") or self.default_pages_url(),
            "rejects_skipped": [r for r in rejects if r.startswith("skip") or r.startswith("disallowed")],
        }

    def create_repository_with_readme(
        self,
        name: str,
        *,
        readme: str,
        description: str = "",
        private: bool = False,
        confirm: bool = False,
        files: dict[str, str] | None = None,
        enable_pages: bool = True,
    ) -> dict[str, Any]:
        """Create a new repo and commit README (+ optional site files) at the root."""
        if not confirm:
            raise RuntimeError("confirm=true is required to create a GitHub repository")
        from me3.publication.repo_name import slugify_repo_name

        repo = slugify_repo_name(name)
        if not repo:
            raise ValueError("repository name is required")
        body: dict[str, Any] = {
            "name": repo,
            "description": (description or "").strip()[:350],
            "private": bool(private),
            "auto_init": False,
            "has_issues": True,
            "has_projects": False,
            "has_wiki": False,
            "homepage": "",
        }
        # Prefer user namespace; fall back to org create if that fails with 404.
        # If the name already exists (e.g. a prior empty failed seed), reuse it.
        try:
            meta = self._request("POST", "/user/repos", body=body)
        except RuntimeError as exc:
            msg = str(exc)
            if "404" in msg or "403" in msg:
                try:
                    meta = self._request("POST", f"/orgs/{self.owner}/repos", body=body)
                except RuntimeError as org_exc:
                    meta = self._reuse_or_raise(repo, org_exc)
            else:
                meta = self._reuse_or_raise(repo, exc)
        owner = str(meta.get("owner", {}).get("login") or self.owner)
        repo_name = str(meta.get("name") or repo)
        html_url = str(meta.get("html_url") or f"https://github.com/{owner}/{repo_name}")

        payload: dict[str, bytes] = {}
        for rel, text in (files or {}).items():
            path = (rel or "").strip().lstrip("/")
            if not path or ".." in path.split("/"):
                continue
            payload[path] = (text if isinstance(text, str) else str(text)).encode("utf-8")
        readme_bytes = (readme or "").encode("utf-8")
        if not readme_bytes.strip():
            readme_bytes = f"# {repo_name}\n\nCreated by ME3.\n".encode("utf-8")
        payload.setdefault("README.md", readme_bytes)

        commit = self._commit_files_empty_repo(owner, repo_name, payload, message=f"Initial site for {repo_name}")
        pages_url = None
        pages_status = None
        if enable_pages and not private:
            pages_url, pages_status = self._enable_pages(owner, repo_name)
            if pages_url:
                try:
                    self._request(
                        "PATCH",
                        f"/repos/{owner}/{repo_name}",
                        body={"homepage": pages_url},
                    )
                except Exception:
                    logger.debug("could not set homepage", exc_info=True)

        return {
            "provider": self.provider,
            "action": "create_repository",
            "owner": owner,
            "repo": repo_name,
            "html_url": html_url,
            "clone_url": meta.get("clone_url") or f"https://github.com/{owner}/{repo_name}.git",
            "readme_url": f"https://github.com/{owner}/{repo_name}/blob/{self.branch}/README.md",
            "files": sorted(payload.keys()),
            "file_count": len(payload),
            "commit_sha": commit.get("sha"),
            "commit_url": commit.get("html_url")
            or f"https://github.com/{owner}/{repo_name}/commit/{commit.get('sha')}",
            "branch": self.branch,
            "pages_url": pages_url,
            "pages_status": pages_status,
        }

    def _reuse_or_raise(self, repo: str, exc: RuntimeError) -> dict[str, Any]:
        """Reuse an existing empty/failed repo when create returns name-already-exists."""
        msg = str(exc).lower()
        if "422" not in str(exc) and "already exists" not in msg and "name already" not in msg:
            raise exc
        meta = self._request("GET", f"/repos/{self.owner}/{repo}")
        try:
            self._request("GET", f"/repos/{self.owner}/{repo}/git/ref/heads/{self.branch}")
        except RuntimeError as probe:
            # 404/409 — no branch yet (empty). Safe to seed.
            logger.info("reusing existing empty GitHub repo %s/%s (%s)", self.owner, repo, probe)
            return meta
        # Branch exists: still allow reseeding/updating via Contents + Git Data.
        logger.info("reusing existing GitHub repo %s/%s (will update files)", self.owner, repo)
        return meta

    def _commit_files_empty_repo(
        self,
        owner: str,
        repo: str,
        files: dict[str, bytes],
        *,
        message: str,
    ) -> dict[str, Any]:
        """Seed an empty repo, then commit remaining files.

        GitHub returns HTTP 409 ("Git Repository is empty") for Git Data API
        writes (blobs/trees/commits) until the repo has at least one commit.
        The Contents API can create that first commit; afterward Git Data works.
        """
        if not files:
            raise RuntimeError("nothing to commit into new repository")

        # Prefer README as the seed file so the first Contents commit looks right.
        paths = sorted(files.keys())
        seed_path = "README.md" if "README.md" in files else paths[0]
        seed_content = files[seed_path]
        seed = self._put_contents(
            owner,
            repo,
            seed_path,
            seed_content,
            message=message if len(files) == 1 else f"{message} (seed)",
        )
        remaining = {p: c for p, c in files.items() if p != seed_path}
        if not remaining:
            commit_sha = (seed.get("commit") or {}).get("sha") or seed.get("sha")
            return {
                "sha": commit_sha,
                "html_url": (seed.get("commit") or {}).get("html_url"),
            }

        # Brief retries: brand-new repos sometimes lag before refs are readable.
        head_sha = None
        last_err: Exception | None = None
        for attempt in range(6):
            try:
                ref = self._request("GET", f"/repos/{owner}/{repo}/git/ref/heads/{self.branch}")
                head_sha = ref["object"]["sha"]
                break
            except Exception as exc:
                last_err = exc
                time.sleep(0.4 * (attempt + 1))
        if not head_sha:
            raise RuntimeError(
                f"seeded {owner}/{repo} but could not read branch {self.branch}: {last_err}"
            ) from last_err

        commit_meta = self._request("GET", f"/repos/{owner}/{repo}/git/commits/{head_sha}")
        base_tree = commit_meta["tree"]["sha"]
        tree_items: list[dict[str, Any]] = []
        for path, content in sorted(remaining.items()):
            blob = self._request(
                "POST",
                f"/repos/{owner}/{repo}/git/blobs",
                body={
                    "content": base64.b64encode(content).decode("ascii"),
                    "encoding": "base64",
                },
            )
            tree_items.append(
                {"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]}
            )
        tree = self._request(
            "POST",
            f"/repos/{owner}/{repo}/git/trees",
            body={"base_tree": base_tree, "tree": tree_items},
        )
        commit = self._request(
            "POST",
            f"/repos/{owner}/{repo}/git/commits",
            body={
                "message": message,
                "tree": tree["sha"],
                "parents": [head_sha],
            },
        )
        self._request(
            "PATCH",
            f"/repos/{owner}/{repo}/git/refs/heads/{self.branch}",
            body={"sha": commit["sha"]},
        )
        return commit if isinstance(commit, dict) else {"sha": None}

    def _put_contents(
        self,
        owner: str,
        repo: str,
        path: str,
        content: bytes,
        *,
        message: str,
        sha: str | None = None,
    ) -> dict[str, Any]:
        """Create or update one file via Contents API (works on empty repos)."""
        rel = path.lstrip("/")
        body: dict[str, Any] = {
            "message": message,
            "content": base64.b64encode(content).decode("ascii"),
            "branch": self.branch,
        }
        if sha:
            body["sha"] = sha
        try:
            return self._request("PUT", f"/repos/{owner}/{repo}/contents/{rel}", body=body)
        except RuntimeError as exc:
            # File already exists from a prior partial publish — fetch sha and overwrite.
            if sha or ("422" not in str(exc) and "409" not in str(exc)):
                raise
            existing = self._request("GET", f"/repos/{owner}/{repo}/contents/{rel}?ref={self.branch}")
            file_sha = existing.get("sha") if isinstance(existing, dict) else None
            if not file_sha:
                raise
            body["sha"] = file_sha
            return self._request("PUT", f"/repos/{owner}/{repo}/contents/{rel}", body=body)

    def _enable_pages(self, owner: str, repo: str) -> tuple[str | None, str | None]:
        """Turn on GitHub Pages from the default branch root. Returns (url, status)."""
        url = f"https://{owner}.github.io/{repo}"
        try:
            info = self._request(
                "POST",
                f"/repos/{owner}/{repo}/pages",
                body={"build_type": "legacy", "source": {"branch": self.branch, "path": "/"}},
            )
            return (info.get("html_url") or url), (info.get("status") or "building")
        except RuntimeError as exc:
            msg = str(exc)
            if "409" in msg or "already exists" in msg.lower():
                try:
                    info = self._request("GET", f"/repos/{owner}/{repo}/pages")
                    return (info.get("html_url") or url), (info.get("status") or "existing")
                except Exception:
                    return url, "existing"
            logger.warning("enable pages failed for %s/%s: %s", owner, repo, msg[:200])
            return None, f"failed: {msg[:120]}"

    def validate_pages(
        self,
        *,
        expect_substring: str | None = None,
        retries: int = 3,
        delay_s: float = 2.0,
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        # Keep voice turns snappy: Pages HTML often lags the git commit.
        check_timeout = 8.0 if timeout_s is None else float(timeout_s)
        pages = self.pages_info()
        url = (pages.get("html_url") or self.default_pages_url()).rstrip("/") + "/"
        last_err = ""
        body = ""
        status = 0
        for attempt in range(max(1, retries)):
            try:
                req = urllib.request.Request(
                    url,
                    headers={"User-Agent": "me3-voice-agent"},
                    method="GET",
                )
                with urllib.request.urlopen(req, timeout=check_timeout) as resp:
                    status = resp.status
                    body = resp.read().decode("utf-8", errors="replace")
                if status < 400:
                    break
            except Exception as exc:
                last_err = str(exc)[:300]
                status = 0
            if attempt + 1 < retries:
                time.sleep(delay_s)

        ok = 200 <= status < 400
        if ok and expect_substring:
            ok = expect_substring.lower() in body.lower()
        return {
            "ok": ok,
            "url": url,
            "http_status": status,
            "pages": pages,
            "expect_substring": expect_substring,
            "error": last_err if not ok and not status else None,
            "snippet": body[:240] if body else "",
        }

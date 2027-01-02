#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""wifiphisher 镜像的补充归档与最终发布脚本（只增不删、可断点续跑）。

补齐主镜像脚本未覆盖的协作附件：
- GitHub Discussions 全量讨论、评论、回复和附件；
- Issue/PR 正文、评论、评审意见、时间线中的图片/文件；
- 每个 PR 的 .diff/.patch；
- 上游 Release 附件、各 tag 源码包和 PyPI 发行包；
- 补充提交、最终 Git bundle/元数据包/校验和/独立 Release。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

UP = "wifiphisher/wifiphisher"
TARGET = "Xihuan520/wifiphisher"
REPO = "wifiphisher"
URL_RE = re.compile(r"https?://[^\s\"'<>\\\)\]`]+")
MD_IMG_RE = re.compile(r"!\[[^\]]*\]\(\s*([^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
TEXT_EXTS = {
    ".md", ".txt", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".ini",
    ".cfg", ".conf", ".py", ".sh", ".js", ".ts", ".html", ".css", ".csv",
    ".xml", ".svg", ".diff", ".patch", ".log", ".rst",
}
ASSET_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp", ".ico", ".svg",
    ".mp4", ".mov", ".webm", ".m4v", ".mkv", ".avi", ".mp3", ".wav", ".flac",
    ".ogg", ".m4a", ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".txt", ".csv", ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar",
    ".exe", ".msi", ".apk", ".ipa", ".deb", ".rpm", ".dmg", ".pkg", ".bin",
    ".dat", ".db", ".sqlite", ".sqlite3", ".whl", ".egg", ".bz2",
}
IMAGE_HOSTS = {
    "user-images.githubusercontent.com", "githubusercontent.com",
    "objects.githubusercontent.com", "camo.githubusercontent.com",
    "private-user-images.githubusercontent.com", "raw.githubusercontent.com",
    "github.com",
}
CONTENT_EXT = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
    "image/webp": ".webp", "image/svg+xml": ".svg", "image/avif": ".avif",
    "video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm",
    "audio/mpeg": ".mp3", "audio/ogg": ".ogg", "application/pdf": ".pdf",
    "application/zip": ".zip", "application/gzip": ".tar.gz",
    "application/x-tar": ".tar", "application/x-gzip": ".gz",
}
DISCUSSION_QUERY = """
query($owner:String!, $name:String!, $cursor:String) {
  repository(owner:$owner, name:$name) {
    discussions(first:100, after:$cursor, orderBy:{field:CREATED_AT, direction:ASC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        id number title url createdAt updatedAt closed closedAt stateReason answerChosenAt locked
        category { name emoji }
        author { login url }
        labels(first:100) { nodes { name color } }
      }
    }
  }
}
"""
DISCUSSION_COMMENTS_QUERY = """
query($owner:String!, $name:String!, $number:Int!, $cursor:String) {
  repository(owner:$owner, name:$name) {
    discussion(number:$number) {
      comments(first:100, after:$cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id body createdAt updatedAt url author { login url }
          replies(first:100) {
            pageInfo { hasNextPage endCursor }
            nodes { id body createdAt updatedAt url author { login url } }
          }
        }
      }
    }
  }
}
"""
DISCUSSION_REPLIES_QUERY = """
query($id:ID!, $cursor:String) {
  node(id:$id) {
    ... on DiscussionComment {
      replies(first:100, after:$cursor) {
        pageInfo { hasNextPage endCursor }
        nodes { id body createdAt updatedAt url author { login url } }
      }
    }
  }
}
"""


def now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def run(cmd: list[str], cwd: Path | str | None = None, check: bool = True,
        timeout: int = 1800) -> subprocess.CompletedProcess:
    p = subprocess.run(
        [str(x) for x in cmd], cwd=str(cwd) if cwd else None,
        text=True, capture_output=True, timeout=timeout,
    )
    if check and p.returncode != 0:
        raise RuntimeError(
            f"command failed {p.returncode}: {' '.join(map(str, cmd[:5]))}\n"
            f"stdout={p.stdout[-1000:]}\nstderr={p.stderr[-1600:]}"
        )
    return p


def gh(args: list[str], check: bool = True, timeout: int = 300) -> subprocess.CompletedProcess:
    last = ""
    for attempt in range(5):
        p = run(["gh"] + args, check=False, timeout=timeout)
        if p.returncode == 0:
            return p
        last = (p.stderr or p.stdout or "").strip()
        if not any(x in last.lower() for x in (
            "rate limit", "http 429", "http 500", "http 502", "http 503",
            "http 504", "timeout", "timed out", "connection reset", "eof",
        )):
            if check:
                raise RuntimeError(f"gh failed: {last[:1200]}")
            return p
        time.sleep(2 + attempt * 3)
    if check:
        raise RuntimeError(f"gh failed after retries: {last[:1200]}")
    return p


def gh_json(path: str, check: bool = True) -> Any:
    p = gh(["api", path], check=check)
    if not p.stdout.strip():
        return None
    return json.loads(p.stdout)


def gh_paged(path: str, max_pages: int = 300) -> list[Any]:
    sep = "&" if "?" in path else "?"
    out: list[Any] = []
    for page in range(1, max_pages + 1):
        p = gh(["api", f"{path}{sep}per_page=100&page={page}"], check=False)
        if p.returncode != 0:
            raise RuntimeError((p.stderr or p.stdout)[:800])
        chunk = json.loads(p.stdout)
        if not isinstance(chunk, list) or not chunk:
            break
        out.extend(chunk)
        if len(chunk) < 100:
            break
    return out


def save_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def append_jsonl(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(value, ensure_ascii=False) + "\n")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def safe_name(value: str, maxlen: int = 140) -> str:
    value = re.sub(r"[^A-Za-z0-9._\-()\u4e00-\u9fff]+", "_", value or "unknown")
    return value[:maxlen] or "unknown"


def graphql(query: str, variables: dict[str, Any]) -> dict[str, Any]:
    args = ["api", "graphql", "-f", f"query={query}"]
    for k, v in variables.items():
        if v is not None:
            # -F lets gh encode integers/booleans with their GraphQL types;
            # -f would send every variable as a JSON string.
            args += ["-F", f"{k}={v}"]
    p = gh(args)
    data = json.loads(p.stdout)
    if data.get("errors"):
        raise RuntimeError(json.dumps(data["errors"], ensure_ascii=False)[:1200])
    return data["data"]


def github_token() -> str:
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "GITHUB_PAT"):
        value = os.environ.get(name, "")
        if re.fullmatch(r"[A-Za-z0-9_]{20,}", value or ""):
            return value
    for cmd in (["gh", "auth", "token"], ["gh", "auth", "print-token"]):
        try:
            p = subprocess.run(cmd, text=True, capture_output=True, timeout=30)
            value = (p.stdout or "").strip()
            if p.returncode == 0 and re.fullmatch(r"[A-Za-z0-9_]{20,}", value):
                return value
        except Exception:
            continue
    try:
        hosts = Path.home() / ".config" / "gh" / "hosts.yml"
        text = hosts.read_text(encoding="utf-8", errors="ignore")
        m = re.search(
            r"^\s*(?:oauth_token|token):\s*([A-Za-z0-9_]{20,})\s*$",
            text, re.M,
        )
        if m:
            return m.group(1)
    except Exception:
        pass
    return ""


def http_request(url: str) -> tuple[bytes, str, int]:
    # Do not send a GitHub Authorization header to attachment/download URLs.
    # GitHub redirects many public asset URLs to signed S3/CloudFront URLs;
    # forwarding the Bearer header makes S3 reject the request with
    # "Only one auth mechanism allowed".  The source repository is public and
    # API calls use `gh` separately.
    last_error: Exception | None = None
    for attempt in range(4):
        req = urllib.request.Request(url, headers={
            "User-Agent": "wifiphisher-complete-mirror/1.0",
            "Accept": "*/*",
        })
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                return resp.read(), resp.headers.get("Content-Type", ""), resp.status
        except urllib.error.HTTPError as e:
            body = e.read() if hasattr(e, "read") else b""
            last_error = RuntimeError(
                f"HTTP {e.code} for {url[:180]}: {body[:180]!r}"
            )
            retryable = e.code in {408, 425, 429, 500, 502, 503, 504}
            if not retryable or attempt == 3:
                raise last_error from e
            retry_after = e.headers.get("Retry-After") if e.headers else None
            delay = float(retry_after) if retry_after and retry_after.isdigit() else 2 ** (attempt + 1)
            time.sleep(min(delay, 60))
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last_error = RuntimeError(f"network error for {url[:180]}: {e}")
            if attempt == 3:
                raise last_error from e
            time.sleep(2 ** (attempt + 1))
    raise last_error or RuntimeError(f"request failed: {url[:180]}")


def preserve_existing(dst: Path, stamp: str) -> None:
    if not dst.exists() or dst.stat().st_size == 0:
        return
    old_hash = hashlib.sha256(dst.read_bytes()).hexdigest()[:12]
    preserved = dst.with_name(f"{dst.name}.remote-old-{old_hash}-{stamp}")
    if not preserved.exists():
        shutil.copy2(dst, preserved)


def download(url: str, dst: Path, expected_size: int | None = None,
             stamp: str = "", text: bool = False) -> dict[str, Any]:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and dst.stat().st_size > 0:
        if expected_size is None or dst.stat().st_size == expected_size:
            return {"status": "cached", "size": dst.stat().st_size,
                    "sha256": sha256_file(dst)}
    data, content_type, status = http_request(url)
    if not data:
        raise RuntimeError(f"empty response from {url[:180]}")
    preserve_existing(dst, stamp or now_stamp())
    tmp = dst.with_name(dst.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, dst)
    result = {
        "status": status, "size": len(data), "content_type": content_type,
        "sha256": sha256_file(dst),
    }
    if text:
        result["text"] = data.decode("utf-8", errors="replace")
    return result


def extract_urls(text: str) -> set[str]:
    urls: set[str] = set()
    for m in MD_IMG_RE.finditer(text):
        u = m.group(1).strip().split()[0]
        if u.startswith(("http://", "https://")):
            urls.add(u)
    for m in URL_RE.finditer(text):
        u = m.group(0).rstrip(".,;:!?'\"`")
        if u.startswith(("http://", "https://")):
            urls.add(u)
    return urls


def is_asset_url(url: str) -> tuple[bool, str]:
    p = urllib.parse.urlparse(url)
    path = urllib.parse.unquote(p.path)
    ext = Path(path).suffix.lower()
    host = p.netloc.lower()
    likely = (
        ext in ASSET_EXTS
        or "/releases/download/" in path
        or "/user-attachments/assets/" in path
        or "/attachments/" in path
        or (host in IMAGE_HOSTS and ("/assets/" in path or ext in ASSET_EXTS))
        or (host == "github.com" and "/assets/" in path)
    )
    return likely, ext


class Finalizer:
    def __init__(self, run_dir: Path, up: str, target: str, repo: str):
        self.run_dir = run_dir.resolve()
        self.up = up.strip("/")
        self.target = target.strip("/")
        self.repo = repo
        self.owner, self.up_name = self.up.split("/", 1)
        self.bare = self.run_dir / "bare.git"
        self.work = self.run_dir / "work"
        self.meta = self.work / "mirror"
        self.github = self.meta / "github"
        self.issues = self.meta / "issues"
        self.pulls = self.meta / "pulls"
        self.attach = self.meta / "attachments"
        self.thread_attach = self.attach / "threads"
        self.release_attach = self.attach / "releases"
        self.pypi_attach = self.attach / "pypi"
        self.patch_dir = self.meta / "pull-patches"
        self.source_dir = self.run_dir / "source-archives"
        self.report_dir = self.run_dir / "report"
        self.archive_dir = self.run_dir / "archive-final"
        self.stamp = now_stamp()
        self.failures: list[dict[str, str]] = []
        self.manifest: list[dict[str, Any]] = []
        self.patch_manifest: list[dict[str, Any]] = []
        self.release_manifest: list[dict[str, Any]] = []
        self.pypi_manifest: list[dict[str, Any]] = []
        self.discussion_count = 0
        self.discussion_comment_count = 0
        self.thread_url_count = 0
        self.thread_ok = 0
        self.patch_ok = 0
        for d in (self.thread_attach, self.release_attach, self.pypi_attach,
                  self.patch_dir, self.source_dir, self.archive_dir,
                  self.report_dir, self.github / "discussions"):
            d.mkdir(parents=True, exist_ok=True)

    def fail(self, where: str, error: Any) -> None:
        item = {"where": where, "error": str(error)[:1500],
                "at": datetime.now(timezone.utc).isoformat()}
        self.failures.append(item)
        append_jsonl(self.github / "finalization-failures.jsonl", item)
        log(f"WARN {where}: {str(error)[:220]}")

    def graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        return graphql(query, variables)

    # ---------- Discussions ----------
    def fetch_discussion_replies(self, comment_id: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        cursor = None
        while True:
            data = self.graphql(DISCUSSION_REPLIES_QUERY, {"id": comment_id, "cursor": cursor})
            conn = (data.get("node") or {}).get("replies") or {}
            out.extend(conn.get("nodes") or [])
            info = conn.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                break
            cursor = info.get("endCursor")
            if not cursor:
                break
        return out

    def fetch_discussion_comments(self, number: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        cursor = None
        while True:
            data = self.graphql(DISCUSSION_COMMENTS_QUERY, {
                "owner": self.owner, "name": self.up_name,
                "number": number, "cursor": cursor,
            })
            discussion = data["repository"].get("discussion") or {}
            conn = discussion.get("comments") or {}
            nodes = conn.get("nodes") or []
            for c in nodes:
                replies = (c.get("replies") or {}).get("nodes") or []
                if (c.get("replies") or {}).get("pageInfo", {}).get("hasNextPage"):
                    replies = self.fetch_discussion_replies(c["id"])
                c["replies"] = {"nodes": replies}
            out.extend(nodes)
            info = conn.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                break
            cursor = info.get("endCursor")
            if not cursor:
                break
        return out

    def archive_discussions(self) -> None:
        log("archiving GitHub Discussions")
        discussions: list[dict[str, Any]] = []
        cursor = None
        while True:
            data = self.graphql(DISCUSSION_QUERY, {
                "owner": self.owner, "name": self.up_name, "cursor": cursor,
            })
            conn = data["repository"]["discussions"]
            discussions.extend(conn.get("nodes") or [])
            if not conn["pageInfo"]["hasNextPage"]:
                break
            cursor = conn["pageInfo"]["endCursor"]

        for d in discussions:
            if not d.get("state"):
                if d.get("closed"):
                    d["state"] = "closed"
                elif d.get("answerChosenAt"):
                    d["state"] = "answered"
                else:
                    d["state"] = "open"
            d["comments"] = {"nodes": self.fetch_discussion_comments(d["number"])}

        save_json(self.github / "discussions" / "discussions.json", discussions)
        lines = [
            f"# {self.up} Discussions 归档", "",
            f"共 **{len(discussions)}** 个讨论；正文、评论、回复、标签和作者均保存在 `discussions.json`。",
            "讨论仅做只读归档，不在目标仓库重建为新讨论，避免把原作者内容冒充为镜像账号发布。", "",
        ]
        for d in sorted(discussions, key=lambda x: x.get("number", 0)):
            comments = (d.get("comments") or {}).get("nodes") or []
            replies = sum(len((c.get("replies") or {}).get("nodes") or []) for c in comments)
            self.discussion_comment_count += len(comments) + replies
            lines += [
                f"## #{d['number']} {d.get('title','')}", "",
                f"- 状态：{d.get('state')}；分类：{(d.get('category') or {}).get('name','')}",
                f"- 作者：{(d.get('author') or {}).get('login','')}；创建：{d.get('createdAt')}",
                f"- 链接：{d.get('url')}", "",
                (d.get("body") or ""), "",
            ]
            for c in comments:
                lines += [
                    f"### 评论 by {(c.get('author') or {}).get('login','')} ({c.get('createdAt')})",
                    "", c.get("body") or "", "",
                ]
                for r in (c.get("replies") or {}).get("nodes") or []:
                    lines += [
                        f"> 回复 by {(r.get('author') or {}).get('login','')} ({r.get('createdAt')})",
                        ">",
                        "\n".join("> " + x for x in (r.get("body") or "").splitlines()),
                        "",
                    ]
        write_text(self.github / "discussions" / "discussions-index.md", "\n".join(lines))
        self.discussion_count = len(discussions)

    # ---------- Thread attachments ----------
    def iter_scan_files(self):
        for p in self.meta.rglob("*"):
            if not p.is_file() or p.stat().st_size > 20 * 1024 * 1024:
                continue
            rel = p.relative_to(self.meta)
            if rel.parts and rel.parts[0] in {"attachments"}:
                continue
            if p.suffix.lower() in TEXT_EXTS or p.name in {"LICENSE", "README", "MIRROR.md"}:
                yield p

    def collect_thread_urls(self) -> dict[str, set[str]]:
        sources: dict[str, set[str]] = {}
        for p in self.iter_scan_files():
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            rel = str(p.relative_to(self.meta))
            for url in extract_urls(text):
                sources.setdefault(url, set()).add(rel)
        self.thread_url_count = len(sources)
        save_json(self.github / "thread-url-sources.json", {
            u: sorted(src) for u, src in sorted(sources.items())
        })
        return sources

    def fetch_thread_attachment(self, url: str, sources: set[str]) -> dict[str, Any]:
        digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
        path = urllib.parse.urlparse(url).path
        ext = Path(urllib.parse.unquote(path)).suffix.lower() or ".bin"
        dst = self.thread_attach / f"{digest}{ext}"
        rec: dict[str, Any] = {
            "url": url, "sources": sorted(sources), "sha1": digest,
            "local_path": "", "ok": False, "status": None,
        }
        try:
            result = download(url, dst, stamp=self.stamp)
            content_type = result.get("content_type", "")
            if (not Path(dst).suffix or Path(dst).suffix == ".bin") and content_type in CONTENT_EXT:
                new_ext = CONTENT_EXT[content_type.split(";")[0].strip()]
                new_dst = dst.with_suffix(new_ext)
                if not new_dst.exists():
                    dst.rename(new_dst)
                    dst = new_dst
            rec.update({
                "ok": True, "status": result.get("status"), "size": result.get("size"),
                "sha256": result.get("sha256"),
                "content_type": content_type,
                "local_path": str(dst.relative_to(self.work)),
            })
        except Exception as e:
            rec["error"] = str(e)[:700]
            self.fail(f"thread-attachment:{url[:160]}", e)
        append_jsonl(self.thread_attach / "thread-attachments.jsonl", rec)
        return rec

    def archive_thread_attachments(self) -> None:
        log("downloading attachments referenced by issues, PRs and discussions")
        sources = self.collect_thread_urls()
        todo = [(u, s) for u, s in sources.items() if is_asset_url(u)[0]]
        log(f"candidate thread attachments: {len(todo)}")
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(self.fetch_thread_attachment, u, s) for u, s in todo]
            for i, fut in enumerate(as_completed(futs), 1):
                rec = fut.result()
                self.manifest.append(rec)
                if rec.get("ok"):
                    self.thread_ok += 1
                if i % 25 == 0:
                    log(f"  attachments {i}/{len(todo)}")
                    save_json(self.thread_attach / "thread-attachments.json", self.manifest)
                    save_json(
                        self.thread_attach / "thread-attachments-failures.json",
                        [x for x in self.manifest if not x.get("ok")],
                    )
        save_json(self.thread_attach / "thread-attachments.json", self.manifest)
        failures = [x for x in self.manifest if not x.get("ok")]
        save_json(self.thread_attach / "thread-attachments-failures.json", failures)

    # ---------- PR patches ----------
    def archive_pr_patches(self) -> None:
        log("exporting per-PR diff and patch")
        files = sorted(self.pulls.glob("*.json"))
        for i, jf in enumerate(files, 1):
            try:
                data = json.loads(jf.read_text(encoding="utf-8"))
                number = data.get("number")
                if not number:
                    continue
                for suffix, kind in ((".diff", "diff"), (".patch", "patch")):
                    dst = self.patch_dir / f"{int(number):04d}{suffix}"
                    if dst.exists() and dst.stat().st_size > 0:
                        self.patch_ok += 1
                        continue
                    url = f"https://github.com/{self.up}/pull/{number}{suffix}"
                    try:
                        result = download(url, dst, stamp=self.stamp, text=True)
                        text = result.get("text", "")
                        if text.lstrip().startswith("<html") or "Not Found" in text[:500]:
                            raise RuntimeError("non-patch response")
                        self.patch_manifest.append({
                            "number": number, "kind": kind, "url": url,
                            "local_path": str(dst.relative_to(self.work)),
                            "size": dst.stat().st_size, "sha256": sha256_file(dst),
                        })
                        self.patch_ok += 1
                    except Exception as e:
                        self.fail(f"pr-{number}-{kind}", e)
            except Exception as e:
                self.fail(f"patch-file:{jf.name}", e)
            if i % 50 == 0:
                log(f"  PR patches {i}/{len(files)}")
        save_json(self.patch_dir / "pr-patches-manifest.json", self.patch_manifest)

    # ---------- Releases, source and PyPI ----------
    def target_release(self, tag: str) -> dict[str, Any] | None:
        p = gh(["release", "view", tag, "--repo", self.target,
                "--json", "id,tagName,name,body,isDraft,isPrerelease,assets"], check=False)
        if p.returncode != 0:
            return None
        return json.loads(p.stdout)

    def ensure_target_release(self, rel: dict[str, Any]) -> dict[str, Any]:
        tag = rel["tag_name"]
        existing = self.target_release(tag)
        notes = self.github / "release-bodies" / f"{safe_name(tag)}.md"
        write_text(notes, rel.get("body") or "")
        if not existing:
            args = ["release", "create", tag, "--repo", self.target,
                    "--title", rel.get("name") or tag, "--notes-file", str(notes)]
            if rel.get("draft"):
                args.append("--draft")
            if rel.get("prerelease"):
                args.append("--prerelease")
            gh(args)
            existing = self.target_release(tag)
        else:
            if not (existing.get("body") or "").strip() and (rel.get("body") or "").strip():
                gh(["release", "edit", tag, "--repo", self.target,
                    "--notes-file", str(notes)], check=False)
            if existing.get("isDraft") and not rel.get("draft"):
                gh(["release", "edit", tag, "--repo", self.target, "--draft=false"], check=False)
        return existing or {}

    def upload_asset_preserving_remote(self, tag: str, local: Path,
                                       remote_assets: list[dict[str, Any]],
                                       expected_size: int | None = None,
                                       asset_name: str | None = None) -> dict[str, Any]:
        name = asset_name or local.name
        if expected_size is not None and local.stat().st_size != expected_size:
            raise RuntimeError(f"size mismatch for {name}")
        remote = next((a for a in remote_assets if a.get("name") == name), None)
        if remote and remote.get("size") == local.stat().st_size:
            return {"name": name, "action": "skip", "size": local.stat().st_size,
                    "sha256": sha256_file(local)}
        if remote and remote.get("size") != local.stat().st_size:
            rid = remote.get("id") or "unknown"
            old = local.parent / f"{name}.remote-old-{rid}-{self.stamp}"
            if not old.exists():
                download(remote["browser_download_url"], old,
                         expected_size=remote.get("size"), stamp=self.stamp)
            gh(["release", "upload", tag, str(old), "--repo", self.target], check=False)
            gh(["release", "upload", tag, str(local), "--repo", self.target, "--clobber"])
            action = "replaced-after-preserving-old"
        else:
            gh(["release", "upload", tag, str(local), "--repo", self.target])
            action = "uploaded"
        return {"name": name, "action": action, "size": local.stat().st_size,
                "sha256": sha256_file(local)}

    def archive_releases(self) -> None:
        log("syncing GitHub releases, source archives and assets")
        releases_file = self.github / "releases.json"
        releases = json.loads(releases_file.read_text()) if releases_file.exists() else []
        if not isinstance(releases, list):
            releases = []
        for upstream_rel in releases:
            tag = upstream_rel.get("tag_name")
            if not tag:
                continue
            try:
                target_rel = self.ensure_target_release(upstream_rel)
                remote_assets = target_rel.get("assets") or []
                rdir = self.release_attach / safe_name(tag)
                rdir.mkdir(parents=True, exist_ok=True)
                for asset in upstream_rel.get("assets") or []:
                    name = safe_name(asset.get("name") or "asset")
                    local = rdir / name
                    try:
                        download(asset["browser_download_url"], local,
                                 expected_size=asset.get("size"), stamp=self.stamp)
                        rec = self.upload_asset_preserving_remote(
                            tag, local, remote_assets, asset.get("size"), name)
                        rec.update({"tag": tag, "source": "github-release"})
                        self.release_manifest.append(rec)
                    except Exception as e:
                        self.fail(f"release-asset:{tag}:{name}", e)

                # Deterministic per-tag source snapshot.
                src = self.source_dir / f"{self.repo}-source-{safe_name(tag)}.tar.gz"
                if not src.exists() or src.stat().st_size == 0:
                    run([
                        "git", "--git-dir", str(self.bare), "archive",
                        "--format=tar.gz", f"--prefix={self.repo}-{tag}/",
                        "-o", str(src), tag,
                    ], timeout=1800)
                if src.exists() and src.stat().st_size > 0:
                    rec = self.upload_asset_preserving_remote(
                        tag, src, remote_assets, None, src.name)
                    rec.update({"tag": tag, "source": "git-tag-archive"})
                    self.release_manifest.append(rec)
            except Exception as e:
                self.fail(f"release:{tag}", e)
        save_json(self.github / "release-sync-manifest.json", self.release_manifest)

    def archive_pypi(self) -> None:
        log("checking PyPI distribution backfill")
        status: dict[str, Any] = {"available": False, "package": self.repo}
        try:
            data, _, _ = http_request(f"https://pypi.org/pypi/{self.repo}/json")
            pypi = json.loads(data)
            status.update({"available": True, "version": pypi.get("info", {}).get("version"),
                           "releases": len(pypi.get("releases", {}))})
            pdir = self.pypi_attach
            pdir.mkdir(parents=True, exist_ok=True)
            tag = "pypi-backfill"
            ensure = {"tag_name": tag, "name": "PyPI 历史发行包补档",
                      "body": f"`{self.repo}` 在 PyPI 上可取得的历史发行包（wheel/sdist）。",
                      "draft": False, "prerelease": False}
            target_rel = self.ensure_target_release(ensure)
            remote_assets = target_rel.get("assets") or []
            for version, files in (pypi.get("releases") or {}).items():
                for f in files:
                    name = safe_name(f.get("filename") or f"{version}.bin")
                    local = pdir / name
                    try:
                        download(f["url"], local, expected_size=f.get("size"), stamp=self.stamp)
                        rec = self.upload_asset_preserving_remote(
                            tag, local, remote_assets, f.get("size"), name)
                        rec.update({"version": version, "source": "pypi"})
                        self.pypi_manifest.append(rec)
                    except Exception as e:
                        self.fail(f"pypi:{version}:{name}", e)
            save_json(self.github / "pypi.json", pypi)
        except Exception as e:
            status["error"] = str(e)[:700]
            self.fail("pypi", e)
        save_json(self.github / "pypi-status.json", status)
        save_json(self.github / "pypi-manifest.json", self.pypi_manifest)

    # ---------- Docs and git ----------
    def append_docs(self, target_sha: str) -> None:
        marker = "<!-- wifiphisher-finalization-v1 -->"
        stats_path = self.meta / "STATS.json"
        stats = json.loads(stats_path.read_text()) if stats_path.exists() else {}
        stats.update({
            "discussions": self.discussion_count,
            "discussion_comments_and_replies": self.discussion_comment_count,
            "thread_attachment_urls": self.thread_url_count,
            "thread_attachments_downloaded": self.thread_ok,
            "thread_attachment_failures": len([x for x in self.manifest if not x.get("ok")]),
            "pr_patches_exported": self.patch_ok,
            "release_asset_actions": len(self.release_manifest),
            "pypi_asset_actions": len(self.pypi_manifest),
            "finalization_sha": target_sha,
        })
        save_json(stats_path, stats)

        section = f"""

{marker}

## 补充完整性归档（{self.stamp}）

- GitHub Discussions：**{self.discussion_count}** 个，评论与回复共 **{self.discussion_comment_count}** 条，见 `github/discussions/`。
- Issue/PR/讨论中的可识别附件：候选 URL **{self.thread_url_count}** 个，成功下载 **{self.thread_ok}** 个；失败项见 `attachments/threads/thread-attachments-failures.json`。
- PR 补丁：导出 **{self.patch_ok}** 个 `.diff`/`.patch` 文件，见 `pull-patches/`。
- 上游 Release 附件、每个 tag 源码包和 PyPI 发行包的同步动作见 `github/release-sync-manifest.json`、`github/pypi-manifest.json`。
- 最终镜像提交：`{target_sha}`。

讨论仅做只读归档；未在目标仓库自动创建同名 Issue/PR/Discussion，避免产生重复协作记录或冒充原作者。
"""
        for path in (self.work / "MIRROR.md", self.meta / "MIRROR.md"):
            text = path.read_text(encoding="utf-8") if path.exists() else "# wifiphisher mirror\n"
            if marker not in text:
                path.write_text(text.rstrip() + section, encoding="utf-8")

        index = self.meta / "INDEX.md"
        if index.exists():
            text = index.read_text(encoding="utf-8")
            if marker not in text:
                index.write_text(text.rstrip() + section, encoding="utf-8")

    def commit_and_push(self) -> str:
        # GitHub 单文件限制；超大文件只保留在本地和离线归档说明中，不强行提交。
        large = []
        for p in self.meta.rglob("*"):
            if p.is_file() and p.stat().st_size >= 90 * 1024 * 1024:
                rel = p.relative_to(self.meta)
                large.append({"path": str(rel), "size": p.stat().st_size})
                gitignore = self.meta / ".gitignore"
                lines = gitignore.read_text(encoding="utf-8").splitlines() if gitignore.exists() else []
                pattern = f"/{rel.as_posix()}"
                if pattern not in lines:
                    lines.append(pattern)
                write_text(gitignore, "\n".join(lines) + "\n")
        if large:
            save_json(self.github / "large-files-not-committed.json", large)

        run(["git", "add", "MIRROR.md", "mirror"], cwd=self.work)
        status = run(["git", "status", "--porcelain"], cwd=self.work).stdout.strip()
        if status:
            run(["git", "commit", "-m",
                 "chore: archive discussions, thread attachments and PR patches"],
                cwd=self.work)
        run(["git", "fetch", "origin", "master"], cwd=self.work)
        local = run(["git", "rev-parse", "HEAD"], cwd=self.work).stdout.strip()
        remote = run(["git", "rev-parse", "origin/master"], cwd=self.work).stdout.strip()
        if local != remote:
            ancestor = run(["git", "merge-base", "--is-ancestor", remote, local],
                           cwd=self.work, check=False)
            if ancestor.returncode != 0:
                run(["git", "merge", "--no-edit", "origin/master"], cwd=self.work)
            run(["git", "push", "origin", "HEAD:refs/heads/master"], cwd=self.work, timeout=1800)
        sha = run(["git", "rev-parse", "HEAD"], cwd=self.work).stdout.strip()
        return sha

    def make_archive_and_release(self, target_sha: str) -> dict[str, Any]:
        log("creating final metadata/source/bundle archives")
        run(["git", "--git-dir", str(self.bare), "fetch", "target",
             "refs/heads/*:refs/heads/*", "refs/tags/*:refs/tags/*",
             "refs/archive/*:refs/archive/*"], timeout=1800)
        meta_tar = self.archive_dir / f"{self.repo}-metadata-final-{self.stamp}.tar.gz"
        with tarfile.open(meta_tar, "w:gz") as tf:
            tf.add(self.meta, arcname=f"{self.repo}-mirror")
        source = self.archive_dir / f"{self.repo}-source-final-{target_sha[:12]}-{self.stamp}.tar.gz"
        run(["git", "--git-dir", str(self.bare), "archive", "--format=tar.gz",
             f"--prefix={self.repo}-{target_sha[:12]}/", "-o", str(source), target_sha],
            timeout=1800)
        bundle = self.archive_dir / f"{self.repo}-all-refs-final-{self.stamp}.bundle"
        run(["git", "--git-dir", str(self.bare), "bundle", "create", str(bundle), "--all"],
            timeout=1800)
        bundle_verify = run(
            ["git", "--git-dir", str(self.bare), "bundle", "verify", str(bundle)],
            check=False, timeout=1800,
        )
        files = [meta_tar, source, bundle]
        checksums = {p.name: sha256_file(p) for p in files}
        write_text(self.archive_dir / "SHA256SUMS.txt",
                   "\n".join(f"{h}  {n}" for n, h in sorted(checksums.items())) + "\n")

        tag = f"mirror-finalization-{self.stamp}"
        run(["git", "tag", tag], cwd=self.work, check=False)
        run(["git", "push", "target", tag], cwd=self.work, check=False)
        notes = self.archive_dir / "RELEASE-NOTES.md"
        write_text(notes, f"""## {self.repo} 补充完整归档 {self.stamp}

- 最终镜像提交：`{target_sha}`
- Discussions：{self.discussion_count} 个；评论/回复 {self.discussion_comment_count} 条
- 线程附件：成功 {self.thread_ok} / 候选 {self.thread_url_count}
- PR 补丁：{self.patch_ok} 个
- Release/PyPI 同步动作：{len(self.release_manifest) + len(self.pypi_manifest)}

本 Release 只追加补充归档；历史 Release、附件、分支和标签均未删除。
""")
        existing_release = gh(["release", "view", tag, "--repo", self.target], check=False)
        if existing_release.returncode != 0:
            gh(["release", "create", tag, "--repo", self.target,
                "--title", f"{self.repo} 补充完整归档 {self.stamp}",
                "--notes-file", str(notes)])

        remote = json.loads(gh([
            "release", "view", tag, "--repo", self.target,
            "--json", "assets,url,id"
        ]).stdout)
        remote_assets = remote.get("assets") or []
        uploaded = []
        for fp in files + [self.archive_dir / "SHA256SUMS.txt"]:
            name = fp.name
            ra = next((a for a in remote_assets if a.get("name") == name), None)
            if ra and ra.get("size") == fp.stat().st_size:
                action = "skip"
            else:
                if ra and ra.get("size") != fp.stat().st_size:
                    old = self.archive_dir / f"{name}.remote-old-{ra.get('id')}-{self.stamp}"
                    if not old.exists():
                        download(ra["browser_download_url"], old,
                                 expected_size=ra.get("size"), stamp=self.stamp)
                    gh(["release", "upload", tag, str(old), "--repo", self.target], check=False)
                gh(["release", "upload", tag, str(fp), "--repo", self.target, "--clobber"],
                   timeout=3600)
                action = "uploaded"
            uploaded.append({"name": name, "action": action, "size": fp.stat().st_size,
                             "sha256": sha256_file(fp)})

        report = {
            "status": "completed_with_warnings" if self.failures else "complete",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "upstream": self.up, "target": self.target, "run_dir": str(self.run_dir),
            "final_tag": tag, "release_url": remote.get("url") or
            f"https://github.com/{self.target}/releases/tag/{tag}",
            "target_sha": target_sha,
            "discussions": self.discussion_count,
            "discussion_comments_and_replies": self.discussion_comment_count,
            "thread_attachment_urls": self.thread_url_count,
            "thread_attachments_downloaded": self.thread_ok,
            "thread_attachment_failures": len([x for x in self.manifest if not x.get("ok")]),
            "pr_patches_exported": self.patch_ok,
            "release_actions": len(self.release_manifest),
            "pypi_actions": len(self.pypi_manifest),
            "bundle_verify_returncode": bundle_verify.returncode,
            "bundle_verify_stderr": bundle_verify.stderr[-2000:],
            "uploaded": uploaded,
            "failures": self.failures,
        }
        save_json(self.report_dir / "finalization-report.json", report)
        save_json(self.archive_dir / "FINALIZATION.json", report)
        gh(["release", "upload", tag, str(self.archive_dir / "FINALIZATION.json"),
            "--repo", self.target], check=False, timeout=1800)
        return report

    def run(self) -> dict[str, Any]:
        self.archive_discussions()
        self.archive_thread_attachments()
        self.archive_pr_patches()
        self.archive_releases()
        self.archive_pypi()
        # Docs need final SHA, but commit changes first.
        target_sha = self.commit_and_push()
        self.append_docs(target_sha)
        # Docs-only commit after SHA was recorded; the archive uses this final SHA.
        if run(["git", "status", "--porcelain"], cwd=self.work).stdout.strip():
            run(["git", "add", "MIRROR.md", "mirror"], cwd=self.work)
            run(["git", "commit", "-m", "docs: finalize wifiphisher mirror verification"],
                cwd=self.work)
            run(["git", "push", "origin", "HEAD:refs/heads/master"], cwd=self.work, timeout=1800)
            target_sha = run(["git", "rev-parse", "HEAD"], cwd=self.work).stdout.strip()
        report = self.make_archive_and_release(target_sha)
        write_text(self.report_dir / "FINALIZATION.txt", json.dumps(report, ensure_ascii=False, indent=2))
        log(f"finalization done: {report['status']} {report['release_url']}")
        return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--up", default=UP)
    ap.add_argument("--target", default=TARGET)
    ap.add_argument("--repo", default=REPO)
    args = ap.parse_args()
    report = Finalizer(Path(args.run_dir), args.up, args.target, args.repo).run()
    return 0 if report["status"] == "complete" else 2


if __name__ == "__main__":
    raise SystemExit(main())

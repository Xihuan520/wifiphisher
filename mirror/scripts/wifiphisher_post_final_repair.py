#!/usr/bin/env python3
"""Recover rate-limited GitHub source-file attachments and missing PR hunks.

This is append-only: original attachment manifests, failures, patch files and
release archives are not deleted or rewritten.  Recovered binary/text blobs are
stored under a separate git-history directory, and every result has a provenance
record.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import urllib.parse
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

UP = "wifiphisher/wifiphisher"
GITHUB_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$", re.I)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def git_bytes(bare: Path, args: list[str], timeout: int = 180) -> tuple[int, bytes, bytes]:
    p = subprocess.run(
        ["git", "--git-dir", str(bare), *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
    )
    return p.returncode, p.stdout, p.stderr


def parse_github_history_url(url: str) -> tuple[str | None, str | None, str | None]:
    """Return (commit, decoded path, source kind) for a GitHub file URL."""
    u = urllib.parse.urlparse(url)
    host = u.netloc.lower()
    path = urllib.parse.unquote(u.path)
    query = urllib.parse.parse_qs(u.query)

    if host == "api.github.com" and path.startswith(f"/repos/{UP}/contents/"):
        rel = path[len(f"/repos/{UP}/contents/"):]
        ref = (query.get("ref") or [None])[0]
        return (ref, rel.lstrip("/"), "api-contents")

    if host == "raw.githubusercontent.com":
        prefix = f"/{UP}/"
        if path.startswith(prefix):
            rest = path[len(prefix):].lstrip("/")
            parts = rest.split("/", 1)
            if len(parts) == 2 and GITHUB_COMMIT_RE.match(parts[0]):
                return parts[0], parts[1], "raw"

    if host == "github.com" and path.startswith(f"/{UP}/"):
        rest = path[len(f"/{UP}/"):].lstrip("/")
        parts = rest.split("/")
        # /owner/repo/blob/<sha>/path...
        if len(parts) >= 4 and parts[0] == "blob" and GITHUB_COMMIT_RE.match(parts[1]):
            return parts[1], "/".join(parts[2:]), "blob"

    return None, None, None


def attachment_candidates(run: Path) -> dict[str, dict[str, Any]]:
    """Merge final attachment records and finalizer failures by URL."""
    candidates: dict[str, dict[str, Any]] = {}

    manifest = run / "work/mirror/attachments/threads/thread-attachments.json"
    if manifest.exists():
        for rec in json.loads(manifest.read_text(encoding="utf-8")):
            url = rec.get("url")
            if not url:
                continue
            item = candidates.setdefault(url, {
                "url": url,
                "sources": sorted(rec.get("sources") or []),
                "original_sha1": rec.get("sha1"),
                "original_error": rec.get("error"),
                "original_status": rec.get("status"),
            })
            if rec.get("error") and not item.get("original_error"):
                item["original_error"] = rec["error"]

    report = run / "report/finalization-report.json"
    if report.exists():
        data = json.loads(report.read_text(encoding="utf-8"))
        for f in data.get("failures", []):
            text = str(f.get("error") or f.get("message") or "")
            m = re.search(r"https?://[^\s'\"]+", text)
            if not m:
                continue
            url = m.group(0).rstrip(".,;:)]\"'`")
            item = candidates.setdefault(url, {
                "url": url, "sources": [], "original_sha1": None,
                "original_error": None, "original_status": None,
            })
            if not item.get("original_error"):
                item["original_error"] = text[:1000]

    return candidates


def recover_attachments(run: Path) -> dict[str, Any]:
    bare = run / "bare.git"
    out_dir = run / "work/mirror/attachments/threads/git-history"
    out_dir.mkdir(parents=True, exist_ok=True)
    candidates = attachment_candidates(run)
    results: list[dict[str, Any]] = []
    fetched_commits: set[str] = set()
    category = Counter()
    url_kind = Counter()

    failed_candidate_urls = sum(bool(x.get("original_error")) for x in candidates.values())
    for url, base in sorted(candidates.items()):
        commit, path, kind = parse_github_history_url(url)
        if not commit or not path:
            continue
        url_kind[kind] += 1
        is_failed_original = bool(base.get("original_error"))
        digest = base.get("original_sha1") or hashlib.sha1(url.encode()).hexdigest()[:16]
        ext = Path(path).suffix.lower() or ".bin"
        dst = out_dir / f"{digest}{ext}"
        rec: dict[str, Any] = {
            **base,
            "recovered_at": now(),
            "recovery_method": "git-history-blob",
            "git_commit": commit,
            "git_path": path,
            "git_url_kind": kind,
            "local_path": "",
            "sha256": None,
            "size": None,
            "ok": False,
        }

        code, _, err = git_bytes(bare, ["cat-file", "-e", f"{commit}:{path}"])
        if code != 0 and commit not in fetched_commits:
            # Explicit SHA fetch only creates FETCH_HEAD; it does not move any
            # branch/tag/archive ref.  This is useful for old fork commits.
            fetched_commits.add(commit)
            try:
                p = subprocess.run(
                    ["git", "--git-dir", str(bare), "fetch", "--no-tags",
                     "target", commit],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180,
                )
                rec["fetch_returncode"] = p.returncode
                rec["fetch_stderr"] = p.stderr.decode("utf-8", "replace")[:500]
            except Exception as e:  # noqa: BLE001
                rec["fetch_error"] = str(e)[:500]
            code, _, err = git_bytes(bare, ["cat-file", "-e", f"{commit}:{path}"])

        if code != 0:
            rec["status"] = "git_object_or_path_missing"
            rec["error"] = err.decode("utf-8", "replace")[:500] or "git cat-file failed"
            category["missing"] += 1
        else:
            code, blob, err = git_bytes(bare, ["cat-file", "blob", f"{commit}:{path}"])
            if code != 0:
                rec["status"] = "blob_read_failed"
                rec["error"] = err.decode("utf-8", "replace")[:500]
                category["blob_error"] += 1
            elif not blob:
                rec["status"] = "empty_blob"
                # Empty files are legitimate for empty source files.
                dst.write_bytes(b"")
                rec.update(ok=True, status="empty", size=0, sha256=sha256_file(dst),
                           local_path=str(dst.relative_to(run / "work")))
                category["empty"] += 1
            else:
                tmp = dst.with_suffix(dst.suffix + ".tmp")
                tmp.write_bytes(blob)
                tmp.replace(dst)
                rec.update(
                    ok=True,
                    status="recovered",
                    size=len(blob),
                    sha256=sha256_file(dst),
                    local_path=str(dst.relative_to(run / "work")),
                )
                category["recovered"] += 1
        results.append(rec)

    failed_results = [x for x in results if x.get("original_error")]
    failed_ok = [x for x in failed_results if x.get("ok")]
    failed_empty = [x for x in failed_results if x.get("status") == "empty"]
    failed_missing = [x for x in failed_results if not x.get("ok")]
    report = {
        "generated_at": now(),
        "source": "post-final git history recovery",
        "candidate_urls": len(candidates),
        "candidate_failed_urls": failed_candidate_urls,
        "github_history_urls": sum(url_kind.values()),
        "failed_github_history_urls": len(failed_results),
        "failed_recovered_blobs": len(failed_ok) - len(failed_empty),
        "failed_recovered_empty_files": len(failed_empty),
        "failed_still_missing": len(failed_missing),
        "already_downloaded_urls_verified_or_copied": len(results) - len(failed_results),
        "url_kinds": dict(url_kind),
        "fetched_commits": sorted(fetched_commits),
        "counts": dict(category),
        "results": results,
    }
    out_json = run / "report/post-final/git-history-attachments.json"
    write_json(out_json, report)

    md = run / "report/post-final/git-history-attachments.md"
    lines = [
        "# 历史源码附件恢复报告",
        "",
        f"- 生成时间：{report['generated_at']}",
        f"- 合并后的候选 URL：{report['candidate_urls']}",
        f"- 原始失败 URL：{report['candidate_failed_urls']}",
        f"- 可按提交和路径定位的 GitHub 源码 URL：{report['github_history_urls']}",
        f"- 其中原始失败且已恢复的二进制/文本：{report['failed_recovered_blobs']}",
        f"- 其中原始失败但实际为空文件：{report['failed_recovered_empty_files']}",
        f"- 原始失败且仍无法恢复：{report['failed_still_missing']}",
        f"- 已下载 URL 的 Git 校验/副本：{report['already_downloaded_urls_verified_or_copied']}",
        "",
        "恢复文件保存在 `work/mirror/attachments/threads/git-history/`。",
        "原始下载失败记录、URL 来源和错误正文未删除；本报告是追加恢复结果。",
        "",
        "## 未恢复的历史 URL",
        "",
    ]
    for x in results:
        if not x["ok"]:
            lines.append(
                f"- `{x['git_commit'][:12]}:{x['git_path']}` — "
                f"{x.get('status')}: {x.get('error', '')[:220]}"
            )
    md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report


def patch_header(filename: str, status: str, patch: str) -> str:
    a = f"a/{filename}"
    b = f"b/{filename}"
    if status == "added":
        mode = "new file mode 100644\n"
        before = "--- /dev/null\n"
        after = f"+++ {b}\n"
    elif status == "removed":
        mode = "deleted file mode 100644\n"
        before = f"--- {a}\n"
        after = "+++ /dev/null\n"
    elif status == "renamed":
        mode = "rename from " + filename + "\nrename to " + filename + "\n"
        before = f"--- {a}\n"
        after = f"+++ {b}\n"
    else:
        mode = ""
        before = f"--- {a}\n"
        after = f"+++ {b}\n"
    return f"diff --git {a} {b}\n{mode}{before}{after}{patch.rstrip()}\n"


def recover_pr_patches(run: Path) -> dict[str, Any]:
    patch_dir = run / "work/mirror/pull-patches"
    patch_dir.mkdir(parents=True, exist_ok=True)
    pr_dir = run / "work/mirror/pulls"
    results: list[dict[str, Any]] = []
    empty_numbers: list[int] = []
    reconstructed: list[int] = []

    for jf in sorted(pr_dir.glob("*.json")):
        number = int(re.search(r"(\d+)", jf.name).group(1))
        data = json.loads(jf.read_text(encoding="utf-8"))
        pr = data.get("pull") or data.get("issue") or {}
        diff_path = patch_dir / f"{number:04d}.diff"
        patch_path = patch_dir / f"{number:04d}.patch"
        status_path = patch_dir / f"{number:04d}.patch-status.json"

        if diff_path.exists() and patch_path.exists() and diff_path.stat().st_size > 0:
            continue

        status: dict[str, Any] = {
            "number": number,
            "generated_at": now(),
            "pr_state": pr.get("state"),
            "merged": pr.get("merged"),
            "commits_api": pr.get("commits"),
            "changed_files_api": pr.get("changed_files"),
            "head_sha": (pr.get("head") or {}).get("sha"),
            "base_sha": (pr.get("base") or {}).get("sha"),
        }

        files = data.get("files") or []
        if not files and (pr.get("commits") == 0 or pr.get("changed_files") == 0):
            # GitHub returns an empty PR patch for head==base / no file changes.
            diff_path.write_bytes(b"")
            patch_path.write_bytes(b"")
            status.update({
                "status": "empty_pr_no_commits_or_files",
                "note": "GitHub PR API reports zero commits/files and head/base produce no diff.",
                "diff_size": 0,
                "patch_size": 0,
                "diff_sha256": hashlib.sha256(b"").hexdigest(),
                "patch_sha256": hashlib.sha256(b"").hexdigest(),
            })
            empty_numbers.append(number)
        else:
            chunks: list[str] = []
            file_records = []
            for f in files:
                filename = f.get("filename") or f.get("new_path") or ""
                patch = f.get("patch") or ""
                if not filename or not patch:
                    file_records.append({
                        "filename": filename,
                        "status": f.get("status"),
                        "patch_available": bool(patch),
                        "blob_url": f.get("blob_url"),
                    })
                    continue
                chunks.append(patch_header(filename, f.get("status", "modified"), patch))
                file_records.append({
                    "filename": filename,
                    "status": f.get("status"),
                    "additions": f.get("additions"),
                    "deletions": f.get("deletions"),
                    "patch_sha256": hashlib.sha256(patch.encode("utf-8")).hexdigest(),
                })
            content = "".join(chunks)
            if not content:
                status.update({
                    "status": "unavailable_binary_or_missing_hunks",
                    "note": "The PR has files but no textual patch hunks were returned by the files API.",
                    "files": file_records,
                })
            else:
                diff_path.write_text(content, encoding="utf-8")
                patch_path.write_text(content, encoding="utf-8")
                status.update({
                    "status": "reconstructed_from_github_file_hunks",
                    "note": "GitHub .diff/.patch endpoint was unavailable; unified hunks were reconstructed from pull files API. Commit messages are not included because the commits API returned zero commits.",
                    "files": file_records,
                    "diff_size": diff_path.stat().st_size,
                    "patch_size": patch_path.stat().st_size,
                    "diff_sha256": sha256_file(diff_path),
                    "patch_sha256": sha256_file(patch_path),
                })
                reconstructed.append(number)

        write_json(status_path, status)
        results.append(status)

    # Completeness over actual PR metadata files.  Derive special statuses
    # from disk so reruns remain idempotent after patch files already exist.
    complete = 0
    missing: list[int] = []
    empty_numbers = []
    reconstructed = []
    for sp in patch_dir.glob("*.patch-status.json"):
        try:
            saved_status = json.loads(sp.read_text(encoding="utf-8"))
            number = int(saved_status.get("number") or sp.name.split("-")[0])
            if saved_status.get("status") == "empty_pr_no_commits_or_files":
                empty_numbers.append(number)
            elif saved_status.get("status") == "reconstructed_from_github_file_hunks":
                reconstructed.append(number)
        except Exception:
            continue
    for jf in pr_dir.glob("*.json"):
        number = int(re.search(r"(\d+)", jf.name).group(1))
        dp = patch_dir / f"{number:04d}.diff"
        pp = patch_dir / f"{number:04d}.patch"
        sp = patch_dir / f"{number:04d}.patch-status.json"
        if (dp.exists() and pp.exists() and (dp.stat().st_size > 0 or sp.exists())):
            complete += 1
        else:
            missing.append(number)
    empty_numbers = sorted(set(empty_numbers))
    reconstructed = sorted(set(reconstructed))

    report = {
        "generated_at": now(),
        "pull_metadata_files": len(list(pr_dir.glob("*.json"))),
        "complete_patch_or_explicit_empty_status": complete,
        "missing": missing,
        "empty_pr_numbers": empty_numbers,
        "reconstructed_numbers": reconstructed,
        "results": results,
    }
    out = run / "report/post-final/pr-patch-recovery.json"
    write_json(out, report)
    md = run / "report/post-final/pr-patch-recovery.md"
    md.write_text(
        "# PR 补丁恢复报告\n\n"
        f"- 生成时间：{report['generated_at']}\n"
        f"- PR 元数据：{report['pull_metadata_files']}\n"
        f"- 已有补丁或显式空 PR 状态：{complete}\n"
        f"- 仍缺失：{missing}\n"
        f"- 确认为空变更的 PR：{empty_numbers}\n"
        f"- 从文件级 hunk 重建：{reconstructed}\n",
        encoding="utf-8",
    )
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    args = ap.parse_args()
    run = Path(args.run_dir).resolve()
    (run / "report/post-final").mkdir(parents=True, exist_ok=True)
    attachments = recover_attachments(run)
    patches = recover_pr_patches(run)
    summary = {
        "generated_at": now(),
        "attachments": {k: v for k, v in attachments.items() if k != "results"},
        "patches": {k: v for k, v in patches.items() if k != "results"},
    }
    write_json(run / "report/post-final/recovery-summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

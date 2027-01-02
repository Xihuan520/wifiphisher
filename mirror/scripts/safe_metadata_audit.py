#!/usr/bin/env python3
"""Append-only, non-executing metadata/data-integrity audit for wifiphisher mirror.

This script does not import or execute wifiphisher code, does not touch wireless
interfaces, and does not send network packets. It only reads Git/JSON/CSV data
and verifies files, hashes, references and release metadata.
"""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import subprocess
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

TARGET_REPO = "Xihuan520/wifiphisher"
RUN_POINTER = Path("/home/user/wifiphisher-mirror-latest.path")


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(chunk_size), b""):
            h.update(chunk)
    return h.hexdigest()


def run_cmd(cmd: list[str], cwd: Path | None = None, timeout: int = 180) -> tuple[int, str, str]:
    p = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    return p.returncode, p.stdout, p.stderr


def load_json(path: Path) -> tuple[Any, str | None]:
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f), None
    except Exception as exc:  # noqa: BLE001 - audit must record parse errors
        return None, f"{type(exc).__name__}: {exc}"


def write_csv(path: Path, fieldnames: list[str], rows: Iterable[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def as_records(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("results", "items", "records", "attachments", "patches"):
            value = data.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
    return []


def find_numbered_json(directory: Path, number: int) -> Path | None:
    candidates = [
        directory / f"{number:04d}.json",
        directory / f"{number}.json",
        directory / f"{number:04d}-issue.json",
        directory / f"{number:04d}-pr.json",
        directory / f"{number}-issue.json",
        directory / f"{number}-pr.json",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    matches = list(directory.glob(f"{number:04d}-*.json"))
    matches += list(directory.glob(f"{number}-*.json"))
    return matches[0] if matches else None


def git_refs(git_dir: Path) -> dict[str, Any]:
    code, out, err = run_cmd(["git", "show-ref"], cwd=git_dir)
    refs: list[dict[str, str]] = []
    if code == 0:
        for line in out.splitlines():
            sha, ref = line.split(" ", 1)
            refs.append({"sha": sha, "ref": ref})
    counts = Counter(ref["ref"].split("/")[1] if ref["ref"].startswith("refs/") else "other" for ref in refs)
    return {
        "exit_code": code,
        "stderr": err[-2000:],
        "total": len(refs),
        "counts": dict(sorted(counts.items())),
        "sample": refs[:5],
    }


def main() -> int:
    started = datetime.now(timezone.utc)
    run = Path(RUN_POINTER.read_text().strip()).resolve()
    work = run / "work"
    bare = run / "bare.git"
    mirror = work / "mirror"
    stamp = started.strftime("%Y%m%d-%H%M%S")
    outdir = run / f"audit-safe-{stamp}"
    outdir.mkdir(parents=True, exist_ok=True)

    checks: list[dict[str, Any]] = []
    warnings: list[str] = []

    def check(name: str, ok: bool, detail: Any, severity: str | None = None) -> None:
        checks.append({
            "name": name,
            "status": "pass" if ok else ("warning" if severity == "warning" else "fail"),
            "detail": detail,
        })
        if not ok and severity != "warning":
            warnings.append(f"{name}: {detail}")

    # 1. Git object connectivity and local/reference inventory.
    fsck_code, fsck_out, fsck_err = run_cmd(["git", "fsck", "--full", "--strict"], cwd=bare, timeout=600)
    fsck_text = fsck_out + fsck_err
    missing = [line for line in fsck_text.splitlines() if "missing" in line.lower() or "error:" in line.lower()]
    check(
        "git_fsck",
        fsck_code == 0 and not missing,
        {"exit_code": fsck_code, "missing_or_errors": missing[:20], "stderr_tail": fsck_err[-1500:]},
    )

    count_code, count_out, count_err = run_cmd(["git", "count-objects", "-v"], cwd=bare)
    check("git_count_objects", count_code == 0, {"stdout": count_out.strip(), "stderr": count_err[-500:]})

    local_refs = git_refs(bare)
    check("local_git_refs", local_refs["total"] > 400, local_refs)

    remote_code, remote_out, remote_err = run_cmd(
        ["git", "ls-remote", "--refs", "origin"], cwd=work, timeout=120
    )
    remote_ref_count = len([x for x in remote_out.splitlines() if x.strip()]) if remote_code == 0 else 0
    check(
        "target_remote_refs",
        remote_code == 0 and remote_ref_count >= 400,
        {"exit_code": remote_code, "count": remote_ref_count, "stderr_tail": remote_err[-1000:]},
        severity="warning",
    )

    head_code, head_out, head_err = run_cmd(["git", "rev-parse", "HEAD"], cwd=work)
    local_head = head_out.strip() if head_code == 0 else ""
    check("metadata_head", head_code == 0 and bool(local_head), {"sha": local_head, "stderr": head_err[-500:]})

    # 2. Parse every metadata JSON and inventory files.
    json_rows: list[dict[str, Any]] = []
    parse_errors: list[dict[str, str]] = []
    json_files = sorted(p for p in mirror.rglob("*.json") if ".git" not in p.parts and p.is_file())
    for path in json_files:
        rel = str(path.relative_to(mirror))
        size = path.stat().st_size
        data, error = load_json(path)
        if error:
            parse_errors.append({"path": rel, "error": error})
        kind = type(data).__name__
        length = len(data) if hasattr(data, "__len__") else ""
        json_rows.append({"path": rel, "bytes": size, "type": kind, "length": length, "parse_error": error or ""})
    write_csv(outdir / "json-inventory.csv", ["path", "bytes", "type", "length", "parse_error"], json_rows)
    check("all_metadata_json_parse", not parse_errors, {
        "json_files": len(json_files), "errors": parse_errors[:50], "error_count": len(parse_errors)
    })

    # 3. Issue/PR thread coverage against index.
    index_path = mirror / "github" / "issues-index.json"
    index_data, index_err = load_json(index_path)
    issue_index = as_records(index_data)
    issue_dir = mirror / "issues"
    pr_dir = mirror / "pulls"
    missing_threads: list[dict[str, Any]] = []
    issue_count = pr_count = 0
    for item in issue_index:
        number = item.get("number")
        is_pr = bool(item.get("pull_request"))
        if is_pr:
            pr_count += 1
            directory = pr_dir
        else:
            issue_count += 1
            directory = issue_dir
        path = find_numbered_json(directory, int(number)) if number is not None else None
        if path is None:
            missing_threads.append({"number": number, "is_pr": is_pr})
    check("issue_pr_thread_files", len(issue_index) == 1640 and not missing_threads, {
        "index": len(issue_index), "issues": issue_count, "pulls": pr_count,
        "missing": missing_threads[:100], "missing_count": len(missing_threads),
    })

    # 4. PR patch coverage and SHA256 verification where old manifest has hashes.
    patch_dir = mirror / "pull-patches"
    patch_rows: list[dict[str, Any]] = []
    pr_numbers: set[int] = set()
    for p in pr_dir.glob("*.json"):
        m = re.search(r"(\d+)", p.name)
        if m:
            pr_numbers.add(int(m.group(1)))

    current_patches: dict[int, dict[str, Path]] = defaultdict(dict)
    for p in patch_dir.glob("*"):
        if p.suffix in {".diff", ".patch"}:
            m = re.match(r"(\d+)", p.name)
            if m:
                current_patches[int(m.group(1))][p.suffix] = p

    missing_patches: list[int] = []
    for number in sorted(pr_numbers):
        files = current_patches.get(number, {})
        diff = files.get(".diff")
        patch = files.get(".patch")
        if diff is None or patch is None:
            missing_patches.append(number)
        for kind, path in ((".diff", diff), (".patch", patch)):
            if path:
                patch_rows.append({
                    "number": number,
                    "kind": kind,
                    "path": str(path.relative_to(mirror)),
                    "bytes": path.stat().st_size,
                    "sha256": sha256_file(path),
                })
    write_csv(outdir / "pr-patch-coverage.csv",
              ["number", "kind", "path", "bytes", "sha256"], patch_rows)

    manifest_path = patch_dir / "pr-patches-manifest.json"
    manifest_data, _ = load_json(manifest_path)
    manifest = as_records(manifest_data)
    current_by_rel = {row["path"]: row for row in patch_rows}
    hash_mismatches: list[dict[str, str]] = []
    for entry in manifest:
        rel = entry.get("local_path") or ""
        # Manifest paths are usually relative to run root.
        candidates = [work / rel, run / rel, mirror / Path(rel).name]
        path = next((c for c in candidates if c.is_file()), None)
        expected = entry.get("sha256")
        if path and expected:
            actual = sha256_file(path)
            if actual.lower() != str(expected).lower():
                hash_mismatches.append({"path": str(path), "expected": expected, "actual": actual})
    check("pr_patch_pair_coverage", len(pr_numbers) >= 289 and not missing_patches, {
        "pr_metadata": len(pr_numbers), "patch_files": len(patch_rows),
        "missing_pr_numbers": missing_patches[:100], "missing_count": len(missing_patches),
    }, severity="warning")
    check("original_pr_manifest_hashes", not hash_mismatches, {
        "entries": len(manifest), "mismatches": hash_mismatches[:20], "mismatch_count": len(hash_mismatches),
    }, severity="warning")

    # 5. Git-history recovered attachment hashes and existence.
    recovery_path = mirror / "post-final-recovery" / "git-history-attachments.json"
    recovery_data, recovery_err = load_json(recovery_path)
    recovery_records = as_records(recovery_data)
    recovered_rows: list[dict[str, Any]] = []
    missing_attachments: list[dict[str, Any]] = []
    hash_errors: list[dict[str, str]] = []
    for rec in recovery_records:
        rel = rec.get("local_path") or rec.get("path") or ""
        path = (work / rel) if rel and not Path(rel).is_absolute() else Path(rel)
        exists = path.is_file()
        size = path.stat().st_size if exists else None
        actual_hash = sha256_file(path) if exists else ""
        expected_hash = rec.get("sha256") or rec.get("sha256_file") or ""
        if not exists:
            missing_attachments.append({"path": rel, "url": rec.get("url")})
        elif expected_hash and actual_hash.lower() != str(expected_hash).lower():
            hash_errors.append({"path": rel, "expected": expected_hash, "actual": actual_hash})
        recovered_rows.append({
            "url": rec.get("url", ""), "path": rel, "exists": exists,
            "bytes": size, "sha256": actual_hash,
            "expected_sha256": expected_hash,
            "status": rec.get("status") or rec.get("result") or "",
            "commit": rec.get("commit") or rec.get("blob_sha") or "",
        })
    write_csv(outdir / "recovered-git-attachments.csv",
              ["url", "path", "exists", "bytes", "sha256", "expected_sha256", "status", "commit"],
              recovered_rows)
    check("recovered_git_attachments", not missing_attachments and not hash_errors and len(recovery_records) >= 300, {
        "records": len(recovery_records), "missing": missing_attachments[:20],
        "missing_count": len(missing_attachments), "hash_errors": hash_errors[:20],
        "hash_error_count": len(hash_errors), "parse_error": recovery_err,
    }, severity="warning")

    # 6. Generic attachment file inventory, excluding JSON metadata.
    attach_root = mirror / "attachments"
    attachment_files = [p for p in attach_root.rglob("*") if p.is_file() and p.suffix.lower() != ".json"]
    ext_counts = Counter(p.suffix.lower() or "(no_ext)" for p in attachment_files)
    top_counts = Counter(p.relative_to(attach_root).parts[0] for p in attachment_files)
    write_csv(outdir / "attachment-file-inventory.csv",
              ["path", "bytes", "sha256"],
              [{"path": str(p.relative_to(attach_root)), "bytes": p.stat().st_size, "sha256": sha256_file(p)}
               for p in attachment_files[:20000]])
    check("attachment_file_inventory", len(attachment_files) > 900, {
        "files": len(attachment_files), "by_extension": dict(ext_counts.most_common()),
        "by_top_directory": dict(top_counts.most_common()),
    }, severity="warning")

    # 7. Discussion and release metadata via GitHub API (read-only).
    discussion_dir = mirror / "github" / "discussions"
    discussion_files = list(discussion_dir.glob("*.json")) if discussion_dir.is_dir() else []
    discussions_json = discussion_dir / "discussions.json"
    discussions_data, discussions_err = load_json(discussions_json)
    discussion_records = as_records(discussions_data)
    check(
        "discussion_metadata",
        len(discussion_records) >= 13 and discussions_json.is_file(),
        {
            "json_files": len(discussion_files),
            "discussion_records": len(discussion_records),
            "index_exists": (discussion_dir / "discussions-index.md").is_file(),
            "parse_error": discussions_err,
        },
        severity="warning",
    )

    releases_code, releases_out, releases_err = run_cmd(
        ["gh", "api", f"repos/{TARGET_REPO}/releases?per_page=100"], timeout=120
    )
    release_rows: list[dict[str, Any]] = []
    if releases_code == 0:
        releases, rel_err = load_json_text(releases_out)
        if isinstance(releases, list):
            for rel in releases:
                assets = rel.get("assets") or []
                release_rows.append({
                    "tag": rel.get("tag_name"), "name": rel.get("name"),
                    "draft": rel.get("draft"), "prerelease": rel.get("prerelease"),
                    "published_at": rel.get("published_at"),
                    "asset_count": len(assets),
                    "asset_bytes": sum(a.get("size", 0) for a in assets),
                    "assets": "; ".join(a.get("name", "") for a in assets),
                    "url": rel.get("html_url"),
                })
            write_csv(outdir / "release-inventory.csv",
                      ["tag", "name", "draft", "prerelease", "published_at", "asset_count",
                       "asset_bytes", "assets", "url"], release_rows)
            check("github_releases", len(release_rows) >= 8, {"releases": len(release_rows), "rows": release_rows})
        else:
            check("github_releases", False, {"parse_error": rel_err, "stderr": releases_err[-1000:]}, "warning")
    else:
        check("github_releases", False, {"exit_code": releases_code, "stderr": releases_err[-1500:]}, "warning")

    # 8. Known unrecoverable categories are retained, not treated as missing downloads.
    final_path = run / "report" / "finalization-report.json"
    final_data, final_err = load_json(final_path)
    known_failures = final_data.get("failures", []) if isinstance(final_data, dict) else []
    thread_repair_path = run / "report" / "thread-repair" / "post-repair-validation.json"
    repair_data, repair_err = load_json(thread_repair_path)
    unresolved = repair_data.get("unresolved_thread_endpoints") if isinstance(repair_data, dict) else None
    check("thread_rate_limit_repair", unresolved == 0, {
        "unresolved_thread_endpoints": unresolved, "parse_error": repair_err,
        "finalization_failures_retained": len(known_failures),
    })

    finished = datetime.now(timezone.utc)
    summary = {
        "generated_at": finished.isoformat(),
        "started_at": started.isoformat(),
        "run_dir": str(run),
        "target_repo": TARGET_REPO,
        "local_head": local_head,
        "remote_ref_count": remote_ref_count,
        "status": "completed_with_warnings" if any(c["status"] != "pass" for c in checks) else "passed",
        "checks": checks,
        "counts": {
            "metadata_json_files": len(json_files),
            "issue_index": len(issue_index),
            "issue_files": issue_count,
            "pull_metadata": pr_count,
            "pr_patch_rows": len(patch_rows),
            "recovered_git_attachments": len(recovery_records),
            "attachment_files_excluding_json": len(attachment_files),
            "discussion_json_files": len(discussion_files),
            "discussions": len(discussion_records),
            "releases": len(release_rows),
        },
        "not_executed": [
            {
                "area": "active wireless/AP/deauthentication/captive-portal behavior",
                "reason": "Cloud audit host does not provide an authorized physical wireless test environment; active frames or access-point behavior can affect third-party networks. This audit intentionally does not import/execute attack modules, change interfaces, or send packets.",
                "safe_alternative": "Use only an isolated, explicitly authorized lab with disposable adapters, consent, network names and channels, and evaluate capture/log/configuration behavior without targeting third parties.",
            },
            {
                "area": "remote phone/PC control or login automation",
                "reason": "No device login was required; GitHub CLI is already authenticated and the requested work is read-only metadata verification plus local artifact generation. Remote device control would introduce credential and privacy risk.",
            },
            {
                "area": "disk/system partition creation",
                "reason": "No destructive partition, formatting, mount, or system-directory replacement was performed. Outputs are isolated under the existing data disk run directory.",
            },
        ],
        "limitations": [
            "Metadata and Git integrity cannot prove runtime compatibility with every Wi-Fi adapter, driver, firmware, Linux distribution, browser or phone OS.",
            "Third-party image hosts, expired Actions logs and externally deleted resources remain unavailable; their HTTP errors and URLs are preserved in earlier reports.",
            "Python 3.12 is not the upstream CI version (upstream used Python 3.7); dependency installation and runtime tests were intentionally not forced because they require native wireless/network dependencies and privileged operations.",
        ],
    }
    (outdir / "audit-summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    md = [
        "# wifiphisher 合规安全数据验收报告",
        "",
        f"- 生成时间：{finished.strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"- 运行目录：`{run}`",
        f"- 最新元数据提交：`{local_head}`",
        f"- 总体状态：**{summary['status']}**",
        "",
        "## 自动检查",
        "",
        "| 检查项 | 状态 | 关键结果 |",
        "|---|---|---|",
    ]
    for c in checks:
        detail = json.dumps(c["detail"], ensure_ascii=False, separators=(",", ":"))
        if len(detail) > 500:
            detail = detail[:497] + "..."
        md.append(f"| {c['name']} | {c['status']} | `{detail.replace('|', '/')}` |")
    md += [
        "",
        "## 未执行的高风险运行测试",
        "",
        "本次没有启动伪造热点、发送无线帧、操作网卡、抓取第三方流量、调用手机或电脑远程控制，也没有创建或修改系统分区。原因是这些操作需要明确授权的隔离环境、硬件和网络，且可能影响真实第三方网络或涉及隐私凭据。",
        "",
        "## 数据产物",
        "",
        "- `json-inventory.csv`：全部元数据 JSON 的大小、类型和解析错误。",
        "- `pr-patch-coverage.csv`：当前 PR 补丁文件、大小和 SHA256。",
        "- `recovered-git-attachments.csv`：Git 历史恢复附件的存在性和哈希。",
        "- `attachment-file-inventory.csv`：非 JSON 附件清单。",
        "- `release-inventory.csv`：GitHub Release 与资产统计。",
        "",
    ]
    (outdir / "README.md").write_text("\n".join(md), encoding="utf-8")

    print(json.dumps({
        "outdir": str(outdir),
        "status": summary["status"],
        "counts": summary["counts"],
        "failed": [c["name"] for c in checks if c["status"] == "fail"],
        "warnings": [c["name"] for c in checks if c["status"] == "warning"],
    }, ensure_ascii=False, indent=2))
    return 1 if any(c["status"] == "fail" for c in checks) else 0


def load_json_text(text: str) -> tuple[Any, str | None]:
    try:
        return json.loads(text), None
    except Exception as exc:  # noqa: BLE001
        return None, f"{type(exc).__name__}: {exc}"


if __name__ == "__main__":
    raise SystemExit(main())

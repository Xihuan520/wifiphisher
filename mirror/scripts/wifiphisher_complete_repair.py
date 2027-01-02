#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只补抓 GitHub 限流或临时错误导致缺失的 wifiphisher 线程/Action 数据。

原始 failures.jsonl 不删除；每个被更新的线程 JSON 先复制到 repair-backups。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

UP = "wifiphisher/wifiphisher"


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def log(s: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {s}", flush=True)


def run(cmd: list[str], timeout: int = 300, check: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, text=True, capture_output=True, timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout or "")[:1000])
    return p


def gh_json(path: str, accept: str | None = None) -> Any:
    cmd = ["gh", "api", path]
    if accept:
        cmd += ["-H", f"Accept: {accept}"]
    for attempt in range(6):
        p = run(cmd, check=False)
        if p.returncode == 0:
            return json.loads(p.stdout) if p.stdout.strip() else None
        err = (p.stderr or p.stdout or "")
        if "rate limit exceeded" in err.lower() or "http 429" in err.lower():
            reset = None
            try:
                rl = json.loads(run(["gh", "api", "rate_limit"], check=True).stdout)
                reset = rl.get("resources", {}).get("core", {}).get("reset")
            except Exception:
                pass
            wait = max(20, (reset - time.time() + 10) if reset else 60 * (attempt + 1))
            log(f"rate limited; waiting {wait:.0f}s")
            time.sleep(min(wait, 3700))
            continue
        if any(x in err.lower() for x in ("http 50", "http 52", "timeout", "connection reset")):
            time.sleep(3 + attempt * 4)
            continue
        raise RuntimeError(err[:800])
    raise RuntimeError("gh json retries exhausted")


def gh_paged(path: str, accept: str | None = None) -> list[Any]:
    sep = "&" if "?" in path else "?"
    out: list[Any] = []
    for page in range(1, 301):
        data = gh_json(f"{path}{sep}per_page=100&page={page}", accept)
        if not isinstance(data, list) or not data:
            break
        out.extend(data)
        if len(data) < 100:
            break
    return out


def save_atomic(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


THREAD_LOCKS: dict[int, threading.Lock] = {}


def thread_lock(number: int) -> threading.Lock:
    return THREAD_LOCKS.setdefault(number, threading.Lock())


def parse_failures(meta: Path) -> dict[tuple[int, str], list[dict[str, Any]]]:
    path = meta / "github" / "failures.jsonl"
    result: dict[tuple[int, str], list[dict[str, Any]]] = {}
    if not path.exists():
        return result
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rec = json.loads(line)
        except Exception:
            continue
        where = str(rec.get("where", ""))
        m = re.fullmatch(r"(issue|pr)-(\d+)-(.+)", where)
        if not m:
            continue
        key = (int(m.group(2)), m.group(3))
        result.setdefault(key, []).append(rec)
    return result


def thread_file(meta: Path, number: int, is_pr: bool) -> Path:
    issue_path = meta / "issues" / f"{number:04d}-issue.json"
    pr_path = meta / "pulls" / f"{number:04d}-pr.json"
    # PRs also have issue comments/timeline/detail endpoints.  Prefer the
    # file that actually exists; otherwise use the original PR/issue hint.
    if issue_path.exists() and not pr_path.exists():
        return issue_path
    if pr_path.exists() and not issue_path.exists():
        return pr_path
    if is_pr:
        return pr_path
    return issue_path


def backup(path: Path, backup_dir: Path, stamp: str) -> None:
    if path.exists():
        rel = path.relative_to(path.parents[2])
        dst = backup_dir / rel.parent / f"{path.name}.pre-{stamp}"
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists():
            shutil.copy2(path, dst)


def repair_thread(number: int, key: str, meta: Path, stamp: str,
                  backup_dir: Path) -> dict[str, Any]:
    # Multiple endpoints for one PR/issue share one JSON file.  Serialize
    # read-fetch-write cycles so a slower endpoint cannot overwrite another.
    with thread_lock(number):
        return repair_thread_locked(number, key, meta, stamp, backup_dir)


def repair_thread_locked(number: int, key: str, meta: Path, stamp: str,
                         backup_dir: Path) -> dict[str, Any]:
    is_pr = key in {"pull", "reviews", "review_comments", "files", "commits"}
    path = thread_file(meta, number, is_pr)
    if not path.exists():
        raise FileNotFoundError(path)
    backup(path, backup_dir, stamp)
    bundle = json.loads(path.read_text(encoding="utf-8"))
    base = f"repos/{UP}"
    if key == "detail":
        bundle["issue"] = gh_json(f"{base}/issues/{number}")
        endpoint = "issue"
    elif key == "comments":
        bundle["comments"] = gh_paged(f"{base}/issues/{number}/comments")
        endpoint = "comments"
    elif key == "timeline":
        bundle["timeline"] = gh_paged(
            f"{base}/issues/{number}/timeline",
            accept="application/vnd.github+json",
        )
        endpoint = "timeline"
    elif key == "pull":
        bundle["pull"] = gh_json(f"{base}/pulls/{number}")
        endpoint = "pull"
    elif key == "reviews":
        bundle["reviews"] = gh_paged(f"{base}/pulls/{number}/reviews")
        endpoint = "reviews"
    elif key == "review_comments":
        bundle["review_comments"] = gh_paged(f"{base}/pulls/{number}/comments")
        endpoint = "review_comments"
    elif key == "files":
        bundle["files"] = gh_paged(f"{base}/pulls/{number}/files")
        endpoint = "files"
    elif key == "commits":
        bundle["commits"] = gh_paged(f"{base}/pulls/{number}/commits")
        endpoint = "commits"
    else:
        return {"number": number, "key": key, "action": "ignored"}
    save_atomic(path, bundle)
    return {"number": number, "key": key, "action": "repaired",
            "endpoint": endpoint, "size": path.stat().st_size}


def repair_actions(meta: Path, stamp: str, backup_dir: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    runs_path = meta / "github" / "actions-runs.json"
    if not runs_path.exists():
        return out
    data = json.loads(runs_path.read_text(encoding="utf-8"))
    runs = data.get("workflow_runs", []) if isinstance(data, dict) else []
    jobs_dir = meta / "github" / "actions-jobs"
    logs_dir = meta / "github" / "actions-logs"
    artifacts_dir = meta / "github" / "actions-artifacts"
    for d in (jobs_dir, logs_dir, artifacts_dir):
        d.mkdir(parents=True, exist_ok=True)
    for run_info in runs:
        rid = run_info.get("id")
        if not rid:
            continue
        try:
            jobs = gh_json(f"repos/{UP}/actions/runs/{rid}/jobs")
            save_atomic(jobs_dir / f"{rid}.json", jobs)
            for job in (jobs or {}).get("jobs", []):
                jid = job.get("id")
                if not jid:
                    continue
                p = run(["gh", "api", f"repos/{UP}/actions/jobs/{jid}/logs"], check=False)
                if p.returncode == 0 and p.stdout.strip():
                    (logs_dir / f"{jid}.log").write_bytes(p.stdout.encode())
                    out.append({"run": rid, "job": jid, "action": "log"})
            arts = gh_json(f"repos/{UP}/actions/runs/{rid}/artifacts") or {}
            save_atomic(artifacts_dir / f"{rid}.json", arts)
            for art in arts.get("artifacts", []):
                aid = art.get("id")
                name = re.sub(r"[^A-Za-z0-9._-]+", "_", art.get("name") or str(aid))
                if not aid or art.get("size_in_bytes", 0) > 100 * 1024 * 1024:
                    continue
                dst = artifacts_dir / "files" / f"{aid}-{name}.zip"
                dst.parent.mkdir(exist_ok=True)
                if dst.exists() and dst.stat().st_size > 0:
                    continue
                # gh api returns binary with --output; use curl after token.
                token = run(["gh", "auth", "token"]).stdout.strip()
                cp = subprocess.run([
                    "curl", "-fL", "--retry", "3", "--connect-timeout", "20",
                    "-H", f"Authorization: Bearer {token}",
                    "-o", str(dst),
                    f"https://api.github.com/repos/{UP}/actions/artifacts/{aid}/zip",
                ], capture_output=True, text=True)
                if cp.returncode == 0 and dst.stat().st_size > 0:
                    out.append({"run": rid, "artifact": name, "action": "artifact",
                                "size": dst.stat().st_size})
                else:
                    (dst.with_suffix(".failed")).write_text(cp.stderr[:1000], encoding="utf-8")
        except Exception as e:
            out.append({"run": rid, "action": "failed", "error": str(e)[:500]})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    ap.add_argument(
        "--failed-report",
        help="Only retry thread endpoints listed as failed in this repair report.",
    )
    args = ap.parse_args()
    run_dir = Path(args.run_dir).resolve()
    meta = run_dir / "work" / "mirror"
    stamp = now()
    backup_dir = run_dir / "repair-backups" / stamp
    repair_dir = run_dir / "report" / "thread-repair"
    repair_dir.mkdir(parents=True, exist_ok=True)

    supported = {
        "detail", "comments", "timeline", "pull", "reviews",
        "review_comments", "files", "commits",
    }
    if args.failed_report:
        previous = json.loads(Path(args.failed_report).read_text(encoding="utf-8"))
        tasks = [
            (int(x["number"]), x["key"])
            for x in previous.get("failed", [])
            if x.get("action") == "failed" and x.get("key") in supported
        ]
    else:
        failures = parse_failures(meta)
        tasks = [(n, k) for (n, k), recs in failures.items() if k in supported]
    log(f"failed thread endpoints: {len(tasks)}")
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = {pool.submit(repair_thread, n, k, meta, stamp, backup_dir): (n, k)
                for n, k in tasks}
        for i, fut in enumerate(as_completed(futs), 1):
            n, k = futs[fut]
            try:
                rec = fut.result()
                results.append(rec)
                log(f"repaired {n}/{k} ({i}/{len(tasks)})")
            except Exception as e:
                rec = {"number": n, "key": k, "action": "failed", "error": str(e)[:800]}
                results.append(rec)
                log(f"FAILED {n}/{k}: {str(e)[:160]}")
            if i % 25 == 0:
                save_atomic(repair_dir / "repair-results.partial.json", results)

    actions = repair_actions(meta, stamp, backup_dir)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "stamp": stamp,
        "endpoint_tasks": len(tasks),
        "repaired": sum(x.get("action") == "repaired" for x in results),
        "failed": [x for x in results if x.get("action") == "failed"],
        "actions": actions,
        "note": "原始 github/failures.jsonl 保留；修复前线程 JSON 保存在 repair-backups。",
    }
    save_atomic(repair_dir / "repair-report.json", report)
    (repair_dir / "repair-report.txt").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    log(f"done: repaired={report['repaired']}, failed={len(report['failed'])}, actions={len(actions)}")
    return 0 if not report["failed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

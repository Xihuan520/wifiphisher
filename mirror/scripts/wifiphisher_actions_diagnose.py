#!/usr/bin/env python3
"""Record GitHub Actions jobs, logs and artifacts availability.

GitHub returns HTTP 410 for expired job logs.  This is an upstream retention
limit; the original API failure record and run/job metadata remain archived.
"""
from __future__ import annotations

import argparse
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path


def gh(args: list[str]) -> tuple[int, str, str]:
    p = subprocess.run(["gh", *args], text=True, capture_output=True)
    return p.returncode, p.stdout, p.stderr


def save(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    args = ap.parse_args()
    run = Path(args.run_dir)
    meta = run / "work" / "mirror"
    ghdir = meta / "github"
    jobs_dir = ghdir / "actions-jobs"
    logs_dir = ghdir / "actions-logs"
    arts_dir = ghdir / "actions-artifacts"
    for d in (jobs_dir, logs_dir, arts_dir):
        d.mkdir(parents=True, exist_ok=True)

    runs_data = json.loads((ghdir / "actions-runs.json").read_text(encoding="utf-8"))
    results: list[dict] = []
    for run_info in runs_data.get("workflow_runs", []):
        rid = run_info["id"]
        job_path = jobs_dir / f"{rid}.json"
        code, out, err = gh(["api", f"repos/wifiphisher/wifiphisher/actions/runs/{rid}/jobs"])
        if code == 0:
            jobs = json.loads(out)
            save(job_path, jobs)
        else:
            jobs = {"jobs": [], "error": err or out}
            save(job_path, jobs)
        for job in jobs.get("jobs", []):
            jid = job.get("id")
            log_path = logs_dir / f"{jid}.log"
            error_path = logs_dir / f"{jid}.error.json"
            if log_path.exists() and log_path.stat().st_size > 0:
                results.append({"run_id": rid, "job_id": jid, "action": "cached",
                                "size": log_path.stat().st_size})
                continue
            code, out, err = gh([
                "api", f"repos/wifiphisher/wifiphisher/actions/jobs/{jid}/logs"
            ])
            if code == 0 and out:
                log_path.write_text(out, encoding="utf-8")
                results.append({"run_id": rid, "job_id": jid, "action": "downloaded",
                                "size": len(out.encode("utf-8"))})
            else:
                error = {
                    "run_id": rid, "job_id": jid, "returncode": code,
                    "stdout": out[:2000], "stderr": err[:2000],
                    "at": datetime.now(timezone.utc).isoformat(),
                }
                save(error_path, error)
                unavailable = "410" in (out + err) or "Gone" in (out + err)
                results.append({
                    "run_id": rid, "job_id": jid,
                    "action": "expired_or_unavailable" if unavailable else "failed",
                    "http_status": 410 if unavailable else None,
                    "error": (err or out)[:500],
                    "error_record": str(error_path.relative_to(run)),
                })

        art_path = arts_dir / f"{rid}.json"
        code, out, err = gh([
            "api", f"repos/wifiphisher/wifiphisher/actions/runs/{rid}/artifacts"
        ])
        if code == 0:
            arts = json.loads(out)
            save(art_path, arts)
            for art in arts.get("artifacts", []):
                results.append({
                    "run_id": rid, "artifact_id": art.get("id"),
                    "action": "artifact_available",
                    "name": art.get("name"), "size": art.get("size_in_bytes"),
                    "expired": art.get("expired"),
                })
        else:
            save(art_path, {"error": err or out})
            results.append({"run_id": rid, "action": "artifacts_failed",
                           "error": (err or out)[:500]})

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "note": "Job logs returning HTTP 410 are expired/removed by GitHub retention; "
                "run metadata, job metadata and original failure records are retained.",
        "results": results,
    }
    out_path = run / "report" / "thread-repair" / "actions-diagnostics.json"
    save(out_path, report)
    save(ghdir / "actions-diagnostics.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

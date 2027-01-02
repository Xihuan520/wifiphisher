#!/usr/bin/env python3
"""Validate that every recorded thread endpoint has a populated JSON field.

The historical failures.jsonl is never modified.  Empty arrays are valid for
endpoints such as comments/timeline when GitHub truly has no entries; a missing
field or null object is still treated as unresolved.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

FIELD = {
    "detail": "issue",
    "comments": "comments",
    "timeline": "timeline",
    "pull": "pull",
    "reviews": "reviews",
    "review_comments": "review_comments",
    "files": "files",
    "commits": "commits",
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", required=True)
    args = ap.parse_args()
    run = Path(args.run_dir)
    meta = run / "work" / "mirror"
    failures_path = meta / "github" / "failures.jsonl"
    out_path = run / "report" / "thread-repair" / "post-repair-validation.json"

    records: list[dict[str, Any]] = []
    if failures_path.exists():
        for line in failures_path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except Exception:
                continue
            where = str(rec.get("where", ""))
            m = re.fullmatch(r"(issue|pr)-(\d+)-(.+)", where)
            if not m:
                records.append({"where": where, "kind": "non-thread", "ok": None})
                continue
            prefix, number_s, key = m.groups()
            number = int(number_s)
            issue_path = meta / "issues" / f"{number:04d}-issue.json"
            pr_path = meta / "pulls" / f"{number:04d}-pr.json"
            path = issue_path if issue_path.exists() else pr_path if pr_path.exists() else None
            field = FIELD.get(key)
            ok = False
            value: Any = None
            error: str | None = None
            if path is None:
                error = "thread JSON file missing"
            elif field is None:
                ok = True  # non-field endpoint such as an Actions action
            else:
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    value = data.get(field)
                    if field in {"issue", "pull"}:
                        ok = isinstance(value, dict) and bool(value)
                    elif field in {"comments", "timeline", "reviews",
                                   "review_comments", "files", "commits"}:
                        ok = isinstance(value, list)
                    else:
                        ok = value is not None
                    if not ok:
                        error = f"field {field} is missing or wrong type"
                except Exception as e:  # noqa: BLE001
                    error = str(e)[:500]
            records.append({
                "where": where,
                "prefix": prefix,
                "number": number,
                "key": key,
                "field": field,
                "path": str(path.relative_to(run)) if path else None,
                "ok": ok,
                "error": error,
            })

    unresolved = [x for x in records if x.get("ok") is False]
    non_thread = [x for x in records if x.get("kind") == "non-thread"]
    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "failures_file": str(failures_path),
        "original_failure_records": len(records),
        "thread_endpoint_records": sum(x.get("key") in FIELD for x in records),
        "unresolved_thread_endpoints": len(unresolved),
        "non_thread_records": len(non_thread),
        "unresolved": unresolved,
        "non_thread": non_thread,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in {"unresolved", "non_thread"}},
                     ensure_ascii=False, indent=2))
    if unresolved:
        print("FIRST_UNRESOLVED:")
        for x in unresolved[:20]:
            print(json.dumps(x, ensure_ascii=False))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

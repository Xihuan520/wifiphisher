#!/usr/bin/env bash
set -u
RUN="$(cat /home/user/wifiphisher-mirror-latest.path)"
LOG="$RUN/logs/auto-repair-finalize.log"
mkdir -p "$RUN/logs" "$RUN/report/auto"
exec > >(tee -a "$LOG") 2>&1

echo "[auto] $(date -u +%FT%TZ) waiting for initial orchestrator PID 1001"
while kill -0 1001 2>/dev/null; do sleep 20; done
echo "[auto] initial orchestrator finished at $(date -u +%FT%TZ)"

# Wait for GitHub Core API quota reset, with a safety cap.
for i in $(seq 1 90); do
  reset="$(gh api rate_limit --jq '.resources.core.reset // 0' 2>/dev/null || echo 0)"
  now="$(date +%s)"
  if [ "$reset" -gt "$now" ]; then
    wait_s=$((reset-now+8))
    echo "[auto] core rate reset in ${wait_s}s at $(date -u -d "@$reset" +%FT%TZ)"
    sleep "$wait_s"
  else
    echo "[auto] core API available at $(date -u +%FT%TZ)"
    break
  fi
done

echo "[auto] thread/actions repair start"
python3 /home/user/wifiphisher_complete_repair.py --run-dir "$RUN"
repair_rc=$?
echo "[auto] repair_rc=$repair_rc"

echo "[auto] finalization rerun start"
python3 /home/user/wifiphisher_finalize.py --run-dir "$RUN"
final_rc=$?
echo "[auto] finalize_rc=$final_rc"

# Preserve concise reports in the current chat project.
DEST="/home/user/Doubao/chats/38463270596695298/wifiphisher-mirror-report-final-$(date -u +%Y%m%d-%H%M%S)"
mkdir -p "$DEST"
for f in \
  "$RUN/work/MIRROR.md" \
  "$RUN/work/mirror/STATS.json" \
  "$RUN/report/VERIFY.json" \
  "$RUN/report/FINALIZATION.txt" \
  "$RUN/report/finalization-report.json" \
  "$RUN/report/thread-repair/repair-report.json" \
  "$RUN/archive/SHA256SUMS.txt" \
  "$RUN/archive/SHA256SUMS-FINAL.txt" \
  "$RUN/archive-final/SHA256SUMS.txt"; do
  [ -f "$f" ] && cp -a "$f" "$DEST/" || true
done
if [ -d "$RUN/work/mirror/github/discussions" ]; then
  cp -a "$RUN/work/mirror/github/discussions" "$DEST/discussions" 2>/dev/null || true
fi
if [ -d "$RUN/work/mirror/pull-patches" ]; then
  cp -a "$RUN/work/mirror/pull-patches/pr-patches-manifest.json" "$DEST/" 2>/dev/null || true
fi
echo "[auto] report copied to $DEST"
echo "[auto] done $(date -u +%FT%TZ) repair=$repair_rc finalize=$final_rc"
exit 0

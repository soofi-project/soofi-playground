#!/usr/bin/env bash
# Repeat the use-case question sets and summarize them — the step from "the
# wiring works" (one run each) to rates.
#
# Before any run it probes the endpoint twice, once with reasoning on and
# once with THINKING=0's chat_template_kwargs, and records whether the
# switch actually reached the chat template (a gateway may drop unknown
# request fields). If it did not, the THINKING=0 rows are skipped instead of
# silently measuring reasoning-on twice.
#
# Env (all optional; the llm.py ones — BASE_URL, MODEL, API_KEY, ... — pass
# through unchanged):
#   RUNS      default 5                     repetitions per case and mode
#   CASES     default: all eight use cases
#   MODES     default "1 0"                 THINKING values to run
#   LABEL     default the MODEL value       free text, goes into summary.md
#   OUT       default files/usecases/runs/<stamp>
#   JOBS      default 1                     runs in flight at once. Each
#             (case, mode, run) is one job; the items inside a run stay
#             sequential. Safe to raise: every run has its own OUT (so its
#             own seeded TRIAGE_DB / CATALOG), and the shared plant.sqlite is
#             opened read-only. On vLLM with two GPUs (DP=2) JOBS=20 is fine.
#             With JOBS>1 the s/item column is latency under that load, not
#             single-session latency, and summary.md's label says so.
#   TIMEOUT   llm.py's per-request timeout; raised to 900 s by default when
#             JOBS>1, since a 16k-token reasoning turn decodes slower under
#             load than the 300 s single-session default allows for.
#
# Output: one directory per invocation with a log and the run.py JSONL of
# every run, plus probe.json, progress.log and summary.md (written by
# summarize.py).
#
# Bash 3.2 compatible (host script, macOS /bin/bash).
set -euo pipefail

# The whole body is one brace group ending in `exit`, so bash parses it
# completely before running it: editing this file while it runs (a long
# measurement) cannot make the running copy read shifted bytes.
{

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
RUNS="${RUNS:-5}"
CASES="${CASES:-maintenance-reports manual-qa machine-data-agent process-planning text-to-process process-review fault-triage-agent parts-procurement-agent}"
MODES="${MODES:-1 0}"
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT="${OUT:-$ROOT/files/usecases/runs/$STAMP}"
mkdir -p "$OUT"
DBFILE="$OUT/plant.sqlite"

python3 "$HERE/probe_thinking.py" > "$OUT/probe.json"
cat "$OUT/probe.json"
if ! python3 -c 'import json,sys; sys.exit(0 if json.load(open(sys.argv[1]))["reachable"] else 1)' "$OUT/probe.json"; then
  echo "endpoint not reachable, see $OUT/probe.json" >&2
  exit 1
fi
THINK_OFF_WORKS="$(python3 -c 'import json,sys; print(int(json.load(open(sys.argv[1]))["thinking_off_honored"]))' "$OUT/probe.json")"

for case in $CASES; do
  if [ "$case" = "machine-data-agent" ]; then
    python3 "$HERE/machine-data-agent/seed_db.py" "$DBFILE" > /dev/null
  fi
done

JOBS="${JOBS:-1}"
if [ "$JOBS" -gt 1 ]; then
  export TIMEOUT="${TIMEOUT:-900}"
fi
PROGRESS="$OUT/progress.log"
T0="$(date +%s)"

# One job = one run.py invocation. Its report is assembled first and written
# with a single printf, so lines from concurrent jobs do not interleave.
run_one() {
  case="$1"; mode="$2"; n="$3"
  dir="$OUT/$case/thinking$mode/run$n"
  mkdir -p "$dir"
  # DB from DBFILE, not "$OUT/...": prefix assignments are evaluated
  # left to right, so OUT would already be the run directory here.
  if THINKING="$mode" OUT="$dir" DB="$DBFILE" \
       python3 "$HERE/$case/run.py" > "$dir/log.txt" 2>&1; then
    report="$(tail -n 4 "$dir/log.txt" | sed 's/^/   /')"
  else
    report="   FAILED (rc $?), see $dir/log.txt"
  fi
  printf '== done %s thinking=%s run %s/%s (%ss)\n%s\n' "$case" "$mode" "$n" "$RUNS" \
    "$(( $(date +%s) - T0 ))" "$report" | tee -a "$PROGRESS"
}

for mode in $MODES; do
  if [ "$mode" = "0" ] && [ "$THINK_OFF_WORKS" != "1" ]; then
    echo "THINKING=0 not honored by this endpoint — skipping those runs" | tee -a "$OUT/skipped.txt"
    continue
  fi
  for case in $CASES; do
    n=1
    while [ "$n" -le "$RUNS" ]; do
      # No `wait -n` in bash 3.2: poll the number of running jobs instead.
      while [ "$(jobs -pr | wc -l)" -ge "$JOBS" ]; do
        sleep 1
      done
      echo "== start $case thinking=$mode run $n/$RUNS" | tee -a "$PROGRESS"
      run_one "$case" "$mode" "$n" &
      n=$((n + 1))
    done
  done
done
wait
echo "all runs finished after $(( $(date +%s) - T0 )) s" | tee -a "$PROGRESS"

LABEL="${LABEL:-${MODEL:-Soofi-S (Agent Backend)}}"
if [ "$JOBS" -gt 1 ]; then
  LABEL="$LABEL; JOBS=$JOBS (s/item under that load)"
fi
LABEL="$LABEL" python3 "$HERE/summarize.py" "$OUT" | tee "$OUT/summary.md"
echo "results: $OUT"
exit
}

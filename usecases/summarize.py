#!/usr/bin/env python3
"""Summarize a run_all.sh directory into a Markdown report.

Reads every run's JSONL under <dir>/<case>/thinking<mode>/run<n>/ and prints:
one row per case and mode (items passed over all runs, mean seconds per
item, failure counts), then the per-item pass rates, so an item that fails
in 2 of 5 runs is visible instead of averaged away.

Usage: python3 usecases/summarize.py files/usecases/runs/<stamp>
"""

import glob
import json
import os
import sys
from collections import defaultdict


def passed(case, row):
    hits = row.get("hits")
    if case == "machine-data-agent":
        return bool(hits) and all(hits)
    return bool(hits) and all(hits.values())


def main():
    root = sys.argv[1]
    label = os.environ.get("LABEL", "")
    probe = {}
    if os.path.exists(os.path.join(root, "probe.json")):
        probe = json.load(open(os.path.join(root, "probe.json")))

    # (case, mode) -> item id -> [bool per run]; plus timing and failure tallies
    items = defaultdict(lambda: defaultdict(list))
    secs = defaultdict(list)
    extra = defaultdict(lambda: defaultdict(int))
    runs = defaultdict(int)
    for path in sorted(glob.glob(os.path.join(root, "*", "thinking*", "run*", "*.jsonl"))):
        parts = path.split(os.sep)
        case, mode = parts[-4], parts[-3].replace("thinking", "")
        key = (case, mode)
        runs[key] += 1
        for line in open(path, encoding="utf-8"):
            row = json.loads(line)
            items[key][row["id"]].append(passed(case, row))
            secs[key].append(row.get("seconds", 0))
            if case == "maintenance-reports":
                extra[key]["invalid"] += row.get("error") is not None
                extra[key]["retried"] += row.get("attempts", 1) > 1
            elif case in ("machine-data-agent", "fault-triage-agent", "parts-procurement-agent"):
                ending = row["stats"]["ending"]
                if ending != "answer":
                    extra[key][ending] += 1
                errs = "sql errors" if case == "machine-data-agent" else "tool errors"
                extra[key][errs] += row["stats"]["tool_errors"]
                if row["stats"].get("proposals", 0) > 1:
                    extra[key]["revised proposals"] += 1

    print("# Use-case runs %s\n" % os.path.basename(root.rstrip(os.sep)))
    print("Model: %s at `%s`" % (label or probe.get("model", "?"), probe.get("base_url", "?")))
    if probe.get("thinking_on"):
        print("Server: %s" % probe["thinking_on"].get("server"))
    print("THINKING=0 honored by the endpoint: %s\n" % probe.get("thinking_off_honored"))

    print("| case | thinking | runs | items passed | s/item | other |")
    print("|---|---|---|---|---|---|")
    for key in sorted(items):
        flat = [p for v in items[key].values() for p in v]
        other = ", ".join("%s %d" % kv for kv in sorted(extra[key].items()) if kv[1]) or "-"
        print("| %s | %s | %d | %d/%d (%.0f %%) | %.1f | %s |"
              % (key[0], "on" if key[1] == "1" else "off", runs[key], sum(flat),
                 len(flat), 100.0 * sum(flat) / max(len(flat), 1),
                 sum(secs[key]) / max(len(secs[key]), 1), other))

    print("\n## Items that failed at least once\n")
    any_fail = False
    for key in sorted(items):
        for item, res in sorted(items[key].items()):
            if not all(res):
                any_fail = True
                print("- %s, thinking %s, `%s`: %d/%d passed"
                      % (key[0], "on" if key[1] == "1" else "off", item, sum(res), len(res)))
    if not any_fail:
        print("none")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Maintenance and shift-log entries -> structured JSON records.

Free text as a maintenance technician writes it ("Presse HP-3 steht seit
15:20, Hydraulikdruck fällt ab ...") becomes a record with asset, symptom,
cause, actions, downtime in minutes, a category from a fixed catalogue and
whether follow-up work is open. No tools, one request per entry: the system
prompt (prompt.md) carries the rules and one worked example.

Usage:
  python3 usecases/maintenance-reports/run.py                 # score data/reports.jsonl
  python3 usecases/maintenance-reports/run.py --text "..."    # one ad-hoc entry
  python3 usecases/maintenance-reports/run.py --data my.jsonl # own entries ({"text": ...}
                                                              # per line, "gold" optional)

Env: see ../llm.py (BASE_URL, MODEL, ...), plus
  STRICT  default 0   1 = send the JSON schema as response_format (vLLM's
                      structured outputs). Off by default because not every
                      server supports it; the script validates and retries
                      once either way.
  OUT     default files/usecases/maintenance-reports/

Scoring (only for entries with "gold"): asset_id, category, downtime_min and
followup_required, each against a list of accepted values — the data has
genuinely ambiguous entries (a dirty light curtain is "safety" or "sensor"),
and the gold lists say so instead of pretending otherwise.
"""

import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import llm  # noqa: E402

SCHEMA = json.load(open(os.path.join(HERE, "schema.json")))
SYSTEM = open(os.path.join(HERE, "prompt.md"), encoding="utf-8").read()


def validate(rec):
    """Return a list of problems with `rec` against schema.json (the subset
    of JSON Schema it uses: required keys, types, enums)."""
    problems = []
    props = SCHEMA["properties"]
    for k in SCHEMA["required"]:
        if k not in rec:
            problems.append("missing field %r" % k)
    for k, v in rec.items():
        if k not in props:
            problems.append("unknown field %r" % k)
            continue
        spec = props[k]
        types = spec["type"] if isinstance(spec["type"], list) else [spec["type"]]
        ok = any(
            (t == "string" and isinstance(v, str))
            or (t == "integer" and isinstance(v, int) and not isinstance(v, bool))
            or (t == "boolean" and isinstance(v, bool))
            or (t == "array" and isinstance(v, list))
            or (t == "null" and v is None)
            for t in types)
        if not ok:
            problems.append("%s: expected %s, got %r" % (k, "|".join(types), v))
        if "enum" in spec and v not in spec["enum"]:
            problems.append("%s: %r is not one of %s" % (k, v, spec["enum"]))
    return problems


def _noop(*_a, **_k):
    pass


def extract(text, strict, emit=_noop):
    """Extract one record. `emit(kind, **data)` is called after every model
    call ("llm") and validation ("validation") — the web UI's live trace."""
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": text}]
    rf = None
    if strict:
        rf = {"type": "json_schema",
              "json_schema": {"name": "maintenance_record", "schema": SCHEMA}}
    tokens = 0
    errors = []
    for attempt in (1, 2):
        emit("request", attempt=attempt, messages=messages)
        msg, usage = llm.chat(messages, response_format=rf)
        tokens += usage.get("total_tokens", 0)
        emit("llm", attempt=attempt, content=msg["content"], reasoning=msg["reasoning"],
             seconds=msg["seconds"], usage=usage, finish_reason=msg["finish_reason"])
        try:
            rec = llm.extract_json(msg["content"])
            problems = validate(rec)
        except (ValueError, json.JSONDecodeError) as e:
            rec, problems = None, [str(e)]
        emit("validation", attempt=attempt, problems=problems, record=rec)
        if not problems:
            return rec, attempt, tokens, None, errors
        errors.append("; ".join(problems))
        # One retry, telling the model what was wrong.
        messages += [{"role": "assistant", "content": msg["content"]},
                     {"role": "user", "content":
                      "That output is invalid: " + "; ".join(problems)
                      + ". Answer again with only the corrected JSON object."}]
    return rec, attempt, tokens, errors[-1], errors


def _norm(s):
    return re.sub(r"[\s\-_.]", "", llm.normalize(str(s))).lower()


def score(rec, gold):
    """Per-field hits against the accepted-value lists in `gold`."""
    if rec is None:
        return {k: False for k in gold}
    hits = {}
    got = _norm(rec.get("asset_id", ""))
    hits["asset_id"] = any(_norm(a) in got or (got and got in _norm(a))
                           for a in gold["asset_id"])
    hits["category"] = rec.get("category") in gold["category"]
    hits["downtime_min"] = rec.get("downtime_min") in gold["downtime_min"]
    hits["followup_required"] = rec.get("followup_required") == gold["followup_required"]
    return hits


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", default=os.path.join(HERE, "data", "reports.jsonl"))
    ap.add_argument("--text", help="extract a single entry and print the record")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    strict = os.environ.get("STRICT", "0") == "1"

    if a.text:
        rec, _, _, err, _ = extract(a.text, strict)
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        if err:
            print("INVALID: " + err, file=sys.stderr)
            sys.exit(1)
        return

    rows = [json.loads(l) for l in open(a.data, encoding="utf-8") if l.strip()]
    if a.limit:
        rows = rows[:a.limit]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_path = os.path.join(llm.out_dir("maintenance-reports"), stamp + ".jsonl")
    print("model: %s   strict: %s   entries: %d" % (llm.describe(), strict, len(rows)))

    fields = ["asset_id", "category", "downtime_min", "followup_required"]
    totals = {f: 0 for f in fields}
    scored = invalid = retried = all_ok = 0
    with open(out_path, "w", encoding="utf-8") as out:
        for row in rows:
            t0 = time.time()
            rec, attempts, tokens, err, errors = extract(row["text"], strict)
            dt = time.time() - t0
            hits = score(rec, row["gold"]) if "gold" in row else None
            invalid += err is not None
            retried += attempts > 1
            line = "%-5s %5.1fs %5d tok" % (row.get("id", "?"), dt, tokens)
            if hits is not None:
                scored += 1
                for f in fields:
                    totals[f] += hits[f]
                misses = [f for f in fields if not hits[f]]
                all_ok += not misses
                line += "  " + ("ok" if not misses else "MISS " + ",".join(misses))
            if err:
                line += "  INVALID (" + err[:80] + ")"
            elif attempts > 1:
                line += "  (retried)"
            print(line, flush=True)
            out.write(json.dumps({"id": row.get("id"), "text": row["text"],
                                  "record": rec, "error": err, "attempts": attempts,
                                  "attempt_errors": errors,
                                  "seconds": round(dt, 2), "hits": hits},
                                 ensure_ascii=False) + "\n")

    if scored:
        print("\nfield               hits")
        for f in fields:
            print("%-18s %3d/%d" % (f, totals[f], scored))
        print("%-18s %3d/%d" % ("all four right", all_ok, scored))
    print("invalid after retry: %d   needed a retry: %d" % (invalid, retried))
    print("records: " + out_path)


if __name__ == "__main__":
    main()

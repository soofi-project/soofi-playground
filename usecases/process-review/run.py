#!/usr/bin/env python3
"""Review a hand-modelled BPMN process: explain it in German, find defects.

The model gets the BPMN 2.0 XML of one process (as exported by the Camunda
Modeler) and returns a short German summary for a shift lead plus a list of
defects, each with a type from a fixed taxonomy (prompt.md), the ids of the
elements involved and a German explanation. Next to it, the deterministic
validator `check_graph` from ../process_ir.py runs on the same graph. The
point of the use case is the split between the two: the validator finds
structural defects (deadlock, missing synchronisation, missing default,
unreachable or dead-end elements) with certainty; only the model can see
domain logic (assembly before the material arrives, a condition on a variable
nobody sets, lockout after the work, a rework path that skips the re-test).

Usage:
  python3 usecases/process-review/run.py                    # score data/processes/
  python3 usecases/process-review/run.py --file my.bpmn     # review one file
  python3 usecases/process-review/run.py --only p05,p07     # score a subset
  HINTS=1 python3 usecases/process-review/run.py            # give the model the
                                                            # validator's findings

Env: see ../llm.py (BASE_URL, MODEL, THINKING, ...), plus
  HINTS   default 0   1 = append check_graph's findings to the user message.
                      Off by default, so the model's own recall is measured;
                      on, it measures the combination a real tool would use.
  MAX_TOKENS  default 12288 here (not llm.py's 4096): with reasoning on, a
              review of a 10-15 element process ran out of 4096 tokens
              before the JSON was complete
  OUT     default files/usecases/process-review/

Scoring (data/defects.jsonl): a planted defect counts as found when the model
reports a defect whose type is in the gold entry's "accept" list and whose
elements overlap the gold elements. A reported defect that matches no planted
one is a false positive. The validator is scored the same way, with its
finding codes mapped to types (CODE_TYPE). Per process, `hits` holds
recall_ok (every planted defect found), no_false_alarm and valid (the JSON
passed validation); a process passes when all three are true.
"""

import argparse
import json
import os
import sys
import time
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import llm  # noqa: E402
import process_ir  # noqa: E402

BUDGET = int(os.environ.get("MAX_TOKENS", "12288"))
SYSTEM = open(os.path.join(HERE, "prompt.md"), encoding="utf-8").read()

STRUCTURAL = ["deadlock", "missing_synchronisation", "missing_default",
              "unreachable", "dead_end"]
DOMAIN = ["wrong_order", "missing_step", "safety", "undefined_variable",
          "inverted_condition"]
TYPES = STRUCTURAL + DOMAIN + ["other"]

# check_graph finding code -> defect type, for scoring the validator.
CODE_TYPE = {"S060": "deadlock", "S061": "missing_synchronisation",
             "S050": "missing_default", "S051": "missing_default",
             "S030": "unreachable", "S031": "dead_end"}


def _noop(*_a, **_k):
    pass


def element_ids(graph):
    return {n["id"] for n in graph["nodes"]} | {f["id"] for f in graph["flows"]}


def validate(rec, ids):
    """Problems with the model's answer: shape, types, and element ids that
    do not exist in the process."""
    if not isinstance(rec, dict):
        return ["the answer must be a JSON object"]
    problems = []
    if not isinstance(rec.get("summary"), str) or not rec.get("summary", "").strip():
        problems.append("summary must be a non-empty string")
    defects = rec.get("defects")
    if not isinstance(defects, list):
        return problems + ["defects must be a list (empty if the process is fine)"]
    for i, d in enumerate(defects):
        where = "defects[%d]" % i
        if not isinstance(d, dict):
            problems.append(where + " must be an object")
            continue
        if d.get("type") not in TYPES:
            problems.append("%s: type %r is not one of %s" % (where, d.get("type"), ", ".join(TYPES)))
        els = d.get("elements")
        if not isinstance(els, list) or not els or not all(isinstance(e, str) for e in els):
            problems.append(where + ": elements must be a non-empty list of element ids")
        else:
            unknown = [e for e in els if e not in ids]
            if unknown:
                problems.append("%s: unknown element id(s) %s - use only ids from the XML"
                                % (where, ", ".join(unknown)))
        if not isinstance(d.get("explanation"), str) or not d.get("explanation", "").strip():
            problems.append(where + ": explanation must be a non-empty string")
    return problems


def _hints_text(findings):
    if not findings:
        return "\n\nAn automatic structural validator checked this process and reported no findings."
    lines = ["- %s at %s: %s" % (f["code"], f["where"] or "(process)", f["message"])
             for f in findings]
    return ("\n\nAn automatic structural validator reported these findings (they may be "
            "incomplete or wrong; the domain logic is not checked by it):\n" + "\n".join(lines))


def review(xml, hints=None, emit=_noop):
    """Review one BPMN process. `emit(kind, **data)` reports progress for the
    web UI: "baseline" (check_graph's findings and a diagram), then per
    attempt "request", "llm" and "validation". Returns a dict; see README."""
    if hints is None:
        hints = os.environ.get("HINTS", "0") == "1"
    result = {"process": None, "summary": None, "defects": [], "baseline": [],
              "graph": None, "diagram": None, "flags": {"model": [], "validator": []},
              "attempts": 0, "tokens": 0, "error": None, "attempt_errors": [],
              "hints": hints}
    try:
        graph = process_ir.parse_bpmn(xml)
    except (ET.ParseError, ValueError) as e:
        result["error"] = "BPMN could not be read: %s" % e
        emit("parse_error", message=result["error"])
        return result
    findings = process_ir.check_graph(graph)
    ids = element_ids(graph)
    result.update(process={"id": graph["id"], "name": graph["name"]}, graph=graph,
                  baseline=findings,
                  flags={"model": [], "validator": sorted({f["where"] for f in findings
                                                           if f["where"]})})
    emit("baseline", findings=findings, diagram=process_ir.diagram(graph, findings))

    user = "Review this process.\n\n```xml\n" + xml.strip() + "\n```"
    if hints:
        user += _hints_text(findings)
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": user}]
    rec = None
    for attempt in (1, 2):
        result["attempts"] = attempt
        emit("request", attempt=attempt, messages=messages)
        msg, usage = llm.chat(messages, max_tokens=BUDGET)
        result["tokens"] += usage.get("total_tokens", 0)
        emit("llm", attempt=attempt, content=msg["content"], reasoning=msg["reasoning"],
             seconds=msg["seconds"], usage=usage, finish_reason=msg["finish_reason"])
        try:
            cand = llm.extract_json(msg["content"])
            problems = validate(cand, ids)
        except (ValueError, json.JSONDecodeError) as e:
            cand, problems = None, [str(e)]
        if msg["finish_reason"] == "length":
            problems.append("the answer was cut off (max_tokens reached)")
        emit("validation", attempt=attempt, problems=problems, record=cand)
        if cand is not None:
            rec = cand
        if not problems:
            result["error"] = None
            break
        result["error"] = "; ".join(problems)
        result["attempt_errors"].append(result["error"])
        messages = messages + [
            {"role": "assistant", "content": msg["content"]},
            {"role": "user", "content": "That output is invalid: " + "; ".join(problems)
             + ". Answer again with only the corrected JSON object."}]
    if isinstance(rec, dict):
        result["summary"] = rec.get("summary") if isinstance(rec.get("summary"), str) else None
        result["defects"] = [d for d in rec.get("defects") or [] if isinstance(d, dict)]
    model_els = sorted({e for d in result["defects"] for e in d.get("elements") or []
                        if isinstance(e, str) and e in ids})
    result["flags"]["model"] = model_els
    result["diagram"] = process_ir.diagram(graph, [{"where": e} for e in model_els])
    return result


# ---------------------------------------------------------------- scoring

def _matches(reported, gold):
    return (reported.get("type") in gold.get("accept", [gold["type"]])
            and bool(set(reported.get("elements") or []) & set(gold["elements"])))


def match(reported, golds):
    """(set of gold indices found, number of reported entries matching none)."""
    found, fp = set(), 0
    for r in reported:
        hit = [i for i, g in enumerate(golds) if _matches(r, g)]
        found.update(hit)
        fp += not hit
    return found, fp


def validator_defects(findings):
    return [{"type": CODE_TYPE.get(f["code"], "other"), "elements": [f["where"]],
             "code": f["code"]} for f in findings]


def score(result, gold):
    golds = gold["defects"]
    m_found, m_fp = match(result["defects"], golds)
    v_found, v_fp = match(validator_defects(result["baseline"]), golds)
    detail = [{"type": g["type"], "domain": g["type"] in DOMAIN,
               "model": i in m_found, "validator": i in v_found}
              for i, g in enumerate(golds)]
    counts = {"planted": len(golds), "found": len(m_found), "false_positives": m_fp,
              "validator_found": len(v_found), "validator_false_alarms": v_fp,
              "combined_found": len(m_found | v_found)}
    hits = {"recall_ok": len(m_found) == len(golds), "no_false_alarm": m_fp == 0,
            "valid": result["error"] is None}
    return hits, counts, detail


# -------------------------------------------------------------------- CLI

def _print_review(result):
    if result["process"]:
        print("%s (%s)" % (result["process"]["name"], result["process"]["id"]))
    if result["baseline"]:
        print("\ncheck_graph:")
        for f in result["baseline"]:
            print("  %s %s: %s" % (f["code"], f["where"], f["message"]))
    else:
        print("\ncheck_graph: no findings")
    print("\n" + (result["summary"] or "(no summary)"))
    print("\nDefects reported by the model: %d" % len(result["defects"]))
    for d in result["defects"]:
        print("- [%s] %s\n  %s" % (d.get("type"), ", ".join(d.get("elements") or []),
                                   d.get("explanation")))
    if result["error"]:
        print("INVALID: " + result["error"], file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--file", help="review a single BPMN file and print the result")
    ap.add_argument("--gold", default=os.path.join(HERE, "data", "defects.jsonl"))
    ap.add_argument("--only", help="comma-separated process ids to score")
    a = ap.parse_args()

    if a.file:
        result = review(open(a.file, encoding="utf-8").read())
        _print_review(result)
        sys.exit(1 if result["error"] else 0)

    rows = [json.loads(l) for l in open(a.gold, encoding="utf-8") if l.strip()]
    if a.only:
        keep = set(a.only.split(","))
        rows = [r for r in rows if r["id"] in keep]
    hints = os.environ.get("HINTS", "0") == "1"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_path = os.path.join(llm.out_dir("process-review"), stamp + ".jsonl")
    print("model: %s   hints: %s   processes: %d" % (llm.describe(), hints, len(rows)))

    tot = {"planted": 0, "found": 0, "false_positives": 0, "validator_found": 0,
           "validator_false_alarms": 0, "combined_found": 0}
    by_kind = {k: [0, 0, 0, 0] for k in ("structural", "domain")}  # planted, model, validator, combined
    fp_clean = passed = invalid = retried = 0
    with open(out_path, "w", encoding="utf-8") as out:
        for row in rows:
            xml = open(os.path.join(HERE, "data", "processes", row["file"]), encoding="utf-8").read()
            t0 = time.time()
            result = review(xml, hints)
            dt = time.time() - t0
            hits, counts, detail = score(result, row)
            for k in tot:
                tot[k] += counts[k]
            for d in detail:
                b = by_kind["domain" if d["domain"] else "structural"]
                b[0] += 1
                b[1] += d["model"]
                b[2] += d["validator"]
                b[3] += d["model"] or d["validator"]
            if not row["defects"]:
                fp_clean += counts["false_positives"]
            ok = all(hits.values())
            passed += ok
            invalid += result["error"] is not None
            retried += result["attempts"] > 1
            misses = [d["type"] for d in detail if not d["model"]]
            line = ("%-4s %5.1fs %6d tok  planted %d  model %d fp %d  validator %d fp %d  %s"
                    % (row["id"], dt, result["tokens"], counts["planted"], counts["found"],
                       counts["false_positives"], counts["validator_found"],
                       counts["validator_false_alarms"], "ok" if ok else "FAIL"))
            if misses:
                line += "  missed: " + ",".join(misses)
            if counts["false_positives"]:
                line += "  false: " + ",".join(
                    d.get("type", "?") for d in result["defects"]
                    if not any(_matches(d, g) for g in row["defects"]))
            if result["error"]:
                line += "  INVALID (" + result["error"][:80] + ")"
            elif result["attempts"] > 1:
                line += "  (retried)"
            print(line, flush=True)
            out.write(json.dumps({
                "id": row["id"], "file": row["file"], "hints": hints,
                "summary": result["summary"], "defects": result["defects"],
                "baseline": result["baseline"], "detail": detail, **counts,
                "error": result["error"], "attempts": result["attempts"],
                "attempt_errors": result["attempt_errors"], "tokens": result["tokens"],
                "seconds": round(dt, 2), "hits": hits}, ensure_ascii=False) + "\n")
            out.flush()

    def pct(n, d):
        return "%d/%d" % (n, d)

    print("\nplanted defects     model   check_graph   combined")
    for k in ("structural", "domain"):
        b = by_kind[k]
        print("%-18s %7s %13s %10s" % (k, pct(b[1], b[0]), pct(b[2], b[0]), pct(b[3], b[0])))
    print("%-18s %7s %13s %10s" % ("all", pct(tot["found"], tot["planted"]),
                                   pct(tot["validator_found"], tot["planted"]),
                                   pct(tot["combined_found"], tot["planted"])))
    print("false positives: model %d (%d on clean processes), check_graph %d"
          % (tot["false_positives"], fp_clean, tot["validator_false_alarms"]))
    print("processes passed: %d/%d   invalid after retry: %d   needed a retry: %d"
          % (passed, len(rows), invalid, retried))
    print("results: " + out_path)


if __name__ == "__main__":
    main()

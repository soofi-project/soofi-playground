#!/usr/bin/env python3
"""Production goal + capability catalog -> process plan (IR) -> BPMN.

A planner writes "Zwei Steuerboxen SB-7 gleichzeitig in M1 und M2 fertigen,
dann zusammen verpacken"; the model answers with a block-structured process
plan (the IR of ../process_ir.py) that uses only the plant's capabilities.
A deterministic checker validates it — structure and variable flow
(`check_ir`, I-codes), BPMN graph (`check_graph`, S-codes) and this plant's
domain rules (D-codes, below) — and every finding goes back to the model for
another attempt. A plan without findings compiles to BPMN 2.0 XML.

Usage:
  python3 usecases/process-planning/run.py                  # score data/tasks.jsonl
  python3 usecases/process-planning/run.py --ids p03,p08    # a subset
  python3 usecases/process-planning/run.py --product SG-200 \\
      --goal "Ein SG-200 in M1 montieren und verpacken." [--units 1] [--bpmn out.bpmn] [-v]

Env: see ../llm.py (BASE_URL, MODEL, THINKING, ...), plus
  MAX_ATTEMPTS  default 3       model calls per goal (1 = no feedback loop)
  MAX_TOKENS    default 16384   per call; reasoning plus a plan of 20-40
                                steps needs more than llm.py's 4096
  OUT           default files/usecases/process-planning/

Domain checks (D-codes, this plant's rules; the catalog marks which input
carries a material with "material": true and fixed values with "values"):
  D201  a part of the parts list is not assembled, or in too small a
        quantity (parts list x units; assemblies inside a choice don't count)
  D202  assembly order violated: an assembly of B is not preceded, in the
        same cell, by enough assembly of A (counted per unit, so two units
        built one after the other in one cell are checked unit by unit)
  D203  a part is assembled in a cell without an amr_transport of that part
        to that cell happening before it
  D204  less of a part transported to a cell than is assembled there
  D205  an input value outside the catalog's allowed values
  D206  a material input names a part that is not in the parts list
  D207  the test bench runs another product's test program
  D208  the plan tests, but an assembly is not followed by any test
"A condition must follow the test whose result it uses" is I130 in
check_ir already (the variable is not set yet), so it has no D-code.

Scoring per goal, in "hits" (a goal passes when all are true):
  valid_final        the final plan has no I/S findings (parses, compiles)
  domain_ok          ... and no D findings
  expectations_met   the goal-specific expectations in tasks.jsonl hold
                     (row "expectations" has them one by one)
Reported beside "hits", not in it: valid_first_attempt (no findings at all
on the first attempt) and attempts — whether the feedback loop was needed.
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
import process_ir as pir  # noqa: E402

MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS", "3"))
PLAN_MAX_TOKENS = int(os.environ.get("MAX_TOKENS", "16384"))
SCENARIO = json.load(open(os.path.join(HERE, "data", "scenario.json"), encoding="utf-8"))
PROMPT = open(os.path.join(HERE, "prompt.md"), encoding="utf-8").read()

ASSEMBLY, TRANSPORT, TEST = "roboter_montage", "amr_transport", "pruefstand_funktionstest"


def _noop(*_a, **_k):
    pass


# ------------------------------------------------------------------ prompt

def render_catalog(catalog):
    lines = []
    for cap, spec in catalog.items():
        params = []
        for p, ps in (spec.get("inputs") or {}).items():
            s = p + ("*" if ps.get("required", True) else "")
            if ps.get("values"):
                s += " {%s}" % "|".join(ps["values"])
            if ps.get("material"):
                s += " [Bauteil]"
            params.append(s)
        outs = ", ".join(spec.get("outputs") or []) or "none"
        lines.append("- %s(%s) -> %s\n  %s" % (cap, ", ".join(params), outs, spec["description"]))
    return "\n".join(lines)


def render_plant(plant):
    st = "\n".join("- %s: %s" % kv for kv in plant["stations"].items())
    return "## Plant: %s\n\n%s\n\nStations:\n%s" % (plant["name"], plant["description"], st)


def system_prompt(scenario):
    return (PROMPT.replace("{{PLANT}}", render_plant(scenario["plant"]))
            .replace("{{CATALOG}}", render_catalog(scenario["catalog"])))


def user_prompt(goal, product_id, scenario):
    p = scenario["products"][product_id]
    parts = ", ".join("%d x %s" % (q, n) for n, q in p["parts"].items())
    order = ", ".join("%s before %s" % tuple(ab) for ab in p["precedence"])
    return ('Product %s "%s", parts list per unit: %s; assembly order: %s; test program %s.\n'
            "Goal: %s" % (product_id, p["name"], parts, order, p["pruefprogramm"], goal))


# ----------------------------------------------------------- domain checks

def _norm(v):
    return re.sub(r"\s+", " ", str(v)).strip().casefold()


def _qty(v):
    try:
        return int(float(str(v).strip()))
    except ValueError:
        return 1  # a ${variable} or prose: count it as one


def _choice_task_ids(ir):
    """id() of every task/user_task that sits inside some choice."""
    out = set()

    def walk(step, inside):
        if step is None:
            return
        k = step.get("kind")
        if k in ("task", "user_task"):
            if inside:
                out.add(id(step))
        elif k == "sequence":
            for s in step["steps"]:
                walk(s, inside)
        elif k == "parallel":
            for s in step["branches"]:
                walk(s, inside)
        elif k == "choice":
            for c in step["cases"]:
                walk(c["step"], True)
            walk(step.get("default"), True)
    walk(ir["root"], False)
    return out


def domain_checks(ir, product, catalog, units=1):
    """D-findings for a schema-valid IR. `product` is a products entry of
    scenario.json; `units` is how many units the goal asks for (a lower
    bound for D201)."""
    out = []
    F = pir.finding
    tasks = [t for t in pir.iter_tasks(ir) if t["kind"] == "task"]
    rel = pir.relations(ir, key=id)
    in_choice = _choice_task_ids(ir)
    parts = {_norm(p): p for p in product["parts"]}

    def before(a, b):
        return rel.get((id(a), id(b))) == "->"

    def inp(t, p, default=""):
        return t.get("inputs", {}).get(p, default)

    # D205 / D206 / D207: values against the catalog and the product
    for t in tasks:
        spec = catalog.get(t["capability"])
        if not spec:
            continue  # I111 reports it
        for p, ps in (spec.get("inputs") or {}).items():
            if p not in t.get("inputs", {}):
                continue
            v = t["inputs"][p]
            if ps.get("values") and str(v).strip().upper() not in ps["values"]:
                out.append(F("D205", "%s=%r is not allowed for %s (allowed: %s)"
                             % (p, v, t["capability"], ", ".join(ps["values"])), t["name"]))
            if ps.get("material") and _norm(v) not in parts:
                out.append(F("D206", "%s=%r is not in the parts list of %s (%s)"
                             % (p, v, product["name"], ", ".join(product["parts"])), t["name"]))
        if t["capability"] == TEST and _norm(inp(t, "pruefprogramm")) != _norm(product["pruefprogramm"]):
            out.append(F("D207", "test program %r is wrong; %s uses %r"
                         % (inp(t, "pruefprogramm"), product["name"], product["pruefprogramm"]),
                         t["name"]))

    asm = [t for t in tasks if t["capability"] == ASSEMBLY]
    trans = [t for t in tasks if t["capability"] == TRANSPORT]

    def part_of(t, p):
        return _norm(inp(t, p))

    def cell(t, p):
        return str(inp(t, p)).strip().upper()

    # D201: every part, enough of it
    for p, q in product["parts"].items():
        got = sum(_qty(inp(t, "menge", 1)) for t in asm
                  if part_of(t, "bauteil") == _norm(p) and id(t) not in in_choice)
        if got == 0:
            out.append(F("D201", "part %r is never assembled (roboter_montage with bauteil=%r)"
                         % (p, p)))
        elif got < q * units:
            out.append(F("D201", "part %r: %d assembled, %d needed (%d per unit x %d unit(s))"
                         % (p, got, q * units, q, units)))

    # D202: precedence, per cell, counted per unit
    for a, b in product["precedence"]:
        qa, qb = product["parts"][a], product["parts"][b]
        for tb in asm:
            if part_of(tb, "bauteil") != _norm(b):
                continue
            z = cell(tb, "zelle")
            same = [t for t in asm if cell(t, "zelle") == z]
            a_before = sum(_qty(inp(t, "menge", 1)) for t in same
                           if part_of(t, "bauteil") == _norm(a) and before(t, tb))
            b_before = sum(_qty(inp(t, "menge", 1)) for t in same
                           if part_of(t, "bauteil") == _norm(b) and before(t, tb))
            unit = b_before // qb  # 0-based unit this assembly belongs to
            if a_before < (unit + 1) * qa:
                conc = [t["name"] for t in same if part_of(t, "bauteil") == _norm(a)
                        and rel.get((id(t), id(tb))) == "||"]
                why = (" — it runs in a parallel branch next to %r" % conc[0]) if conc else ""
                out.append(F("D202", "%r assembles %s in %s, but the assembly of %s must be "
                             "finished before it%s" % (tb["name"], b, z, a, why), tb["name"]))

    # D203 / D204: material at the cell before it is assembled there
    for t in asm:
        p, z = part_of(t, "bauteil"), cell(t, "zelle")
        if p not in parts:
            continue  # D206
        ok = [x for x in trans if part_of(x, "material") == p and cell(x, "ziel") == z
              and before(x, t)]
        if not ok:
            other = [x for x in trans if part_of(x, "material") == p]
            if any(cell(x, "ziel") == z for x in other):
                hint = "the transport to %s is not before it (parallel or later)" % z
            elif other:
                hint = "it is only transported to %s" % ", ".join(sorted({cell(x, "ziel") for x in other}))
            else:
                hint = "it is never transported"
            out.append(F("D203", "%r assembles %s in %s, but no amr_transport of %s to %s "
                         "happens before it; %s" % (t["name"], parts[p], z, parts[p], z, hint),
                         t["name"]))
    for p in parts:
        for z in sorted({cell(t, "zelle") for t in asm if part_of(t, "bauteil") == p}):
            need = sum(_qty(inp(t, "menge", 1)) for t in asm
                       if part_of(t, "bauteil") == p and cell(t, "zelle") == z)
            have = sum(_qty(inp(t, "menge", 1)) for t in trans
                       if part_of(t, "material") == p and cell(t, "ziel") == z)
            if 0 < have < need:
                out.append(F("D204", "%d x %s transported to %s, but %d assembled there"
                             % (have, parts[p], z, need)))

    # D208: the plan tests, but some assembly is never tested afterwards
    tests = [t for t in tasks if t["capability"] == TEST]
    if tests:
        for t in asm:
            if not any(before(t, x) for x in tests):
                out.append(F("D208", "%r is not followed by a %s" % (t["name"], TEST), t["name"]))
    return out


# --------------------------------------------------------------- the loop

def _balance(text):
    """Unclosed { and [ outside JSON strings, as (braces, brackets)."""
    b = k = 0
    in_str = esc = False
    for ch in text:
        if in_str:
            esc, in_str = (False, in_str) if esc else (ch == "\\", ch != '"')
            continue
        if ch == '"':
            in_str = True
        b += (ch == "{") - (ch == "}")
        k += (ch == "[") - (ch == "]")
    return b, k


def parse_error(text, err, finish_reason):
    """A P001 message the model can act on: where the JSON broke and how
    the brackets are off, not just the decoder's exception text."""
    msg = "no parseable JSON object in the answer (%s)" % err
    if finish_reason == "length":
        return msg + "; the answer was cut off at max_tokens"
    pos = getattr(err, "pos", None)
    start = text.find("{")
    if pos is not None and start >= 0:
        at = start + pos
        msg += "; the text around the error is %r" % text[max(0, at - 40):at + 20]
    braces, brackets = _balance(text[start:] if start >= 0 else text)
    if braces or brackets:
        msg += ("; counted over the whole answer, %+d { and %+d [ are left unclosed "
                "(negative = closed once too often) — check the nesting at the end"
                % (braces, brackets))
    return msg


def feedback(findings):
    lines = ["The plan has these problems:"]
    for f in findings:
        lines.append("- %s%s: %s" % (f["code"], (" at %r" % f["where"]) if f["where"] else "",
                                       f["message"]))
    lines.append("Fix all of them and answer with the complete corrected plan, "
                 "only the JSON object.")
    return "\n".join(lines)


def validate(ir, product, catalog, units):
    """All findings for one IR, plus its graph (None if it cannot compile)."""
    findings = pir.check_ir(ir, catalog)
    graph = None
    if not pir.check_schema(ir):
        graph = pir.compile_ir(ir)
        findings += pir.check_graph(graph)
        findings += domain_checks(ir, product, catalog, units)
    return findings, graph


def diagram_for(graph, findings):
    """process_ir.diagram flags by node id; check_ir and the D-checks report
    task names. Map names onto node ids so the flagged tasks turn red."""
    by_name = {}
    for n in graph["nodes"]:
        by_name.setdefault(n.get("name"), []).append(n["id"])
    mapped = [dict(f, where=nid) for f in findings for nid in by_name.get(f.get("where"), [])]
    return pir.diagram(graph, list(findings) + mapped)


def plan(goal, product, scenario=SCENARIO, emit=_noop, max_attempts=MAX_ATTEMPTS, units=1):
    """Plan one goal for product id `product`. `emit(kind, **data)` is called
    with "request" (attempt, messages), "llm" (attempt, content, reasoning,
    seconds, usage, finish_reason), "validation" (attempt, findings, ir) per
    attempt and "result" once at the end (the return value).

    Returns {"ir", "findings", "attempts", "graph", "attempt_findings",
    "tokens", "content"}: the last attempt's IR (None if it did not parse),
    its findings, how many model calls were made, its compiled graph (None
    if it does not compile), the findings of every attempt in order, total
    tokens, and the last raw answer (for a plan that did not parse)."""
    catalog = scenario["catalog"]
    prod = scenario["products"][product]
    messages = [{"role": "system", "content": system_prompt(scenario)},
                {"role": "user", "content": user_prompt(goal, product, scenario)}]
    ir = graph = None
    findings, history, tokens, content = [], [], 0, ""
    attempt = 0
    for attempt in range(1, max_attempts + 1):
        emit("request", attempt=attempt, messages=messages)
        msg, usage = llm.chat(messages, max_tokens=PLAN_MAX_TOKENS)
        tokens += usage.get("total_tokens", 0)
        content = msg["content"]
        emit("llm", attempt=attempt, content=msg["content"], reasoning=msg["reasoning"],
             seconds=msg["seconds"], usage=usage, finish_reason=msg["finish_reason"])
        try:
            cand = llm.extract_json(msg["content"])
        except (ValueError, json.JSONDecodeError) as e:
            cand, g = None, None
            found = [pir.finding("P001", parse_error(msg["content"], e, msg["finish_reason"]))]
        else:
            found, g = validate(cand, prod, catalog, units)
        ir, graph, findings = cand, g, found
        history.append(found)
        emit("validation", attempt=attempt, findings=found, ir=cand)
        if not found:
            break
        if attempt < max_attempts:
            messages = messages + [{"role": "assistant", "content": msg["content"]},
                                   {"role": "user", "content": feedback(found)}]
    result = {"ir": ir, "findings": findings, "attempts": attempt, "graph": graph,
              "attempt_findings": history, "tokens": tokens, "content": content}
    emit("result", **result)
    return result


# ------------------------------------------------------------- scoring

def _has_kind(step, kind):
    if not isinstance(step, dict):
        return False
    if step.get("kind") == kind:
        return True
    kids = step.get("steps") or step.get("branches") or []
    kids = kids + [c.get("step") for c in step.get("cases") or []] + [step.get("default")]
    return any(_has_kind(k, kind) for k in kids)


def _conditions(step, out):
    if isinstance(step, dict):
        for c in step.get("cases") or []:
            out.append(c.get("condition", ""))
            _conditions(c.get("step"), out)
        for k in (step.get("steps") or []) + (step.get("branches") or []) + [step.get("default")]:
            _conditions(k, out)
    return out


def expectations(ir, exp):
    """Goal-specific checks from a tasks.jsonl "expect" object, one bool each."""
    if ir is None or pir.check_schema(ir):
        return {k: False for k in exp if k != "units"}
    every = pir.iter_tasks(ir)
    tasks = [t for t in every if t["kind"] == "task"]
    caps = {t["capability"] for t in tasks}
    rel = pir.relations(ir, key=id)
    in_choice = _choice_task_ids(ir)
    conds = _conditions(ir["root"], [])
    cond_vars = set().union(*[pir._vars_in(c) for c in conds]) if conds else set()
    res = {}
    if "capabilities" in exp:
        res["capabilities"] = all(c in caps for c in exp["capabilities"])
    if "absent" in exp:
        res["absent"] = not any(c in caps for c in exp["absent"])
    if "cells" in exp:
        used = {str(t.get("inputs", {}).get("zelle", "")).strip().upper()
                for t in tasks if t["capability"] == ASSEMBLY}
        res["cells"] = set(exp["cells"]) <= used
    if "parallel" in exp:
        res["parallel"] = _has_kind(ir["root"], "parallel") == exp["parallel"]
    if "choice" in exp:
        res["choice"] = _has_kind(ir["root"], "choice") == exp["choice"]
    if "choice_on" in exp:
        res["choice_on"] = all(v in cond_vars for v in exp["choice_on"])
    if "in_choice" in exp:
        res["in_choice"] = all(any(t["capability"] == c and id(t) in in_choice for t in tasks)
                               for c in exp["in_choice"])
    if "user_task" in exp:
        res["user_task"] = any(t["kind"] == "user_task" for t in every) == exp["user_task"]
    if "user_task_in_choice" in exp:
        res["user_task_in_choice"] = any(t["kind"] == "user_task" and id(t) in in_choice
                                         for t in every) == exp["user_task_in_choice"]
    if "before" in exp:
        ok = True
        for a, b in exp["before"]:
            bs = [t for t in tasks if t["capability"] == b]
            ok &= bool(bs) and all(any(rel.get((id(x), id(t))) == "->" for x in tasks
                                       if x["capability"] == a) for t in bs)
        res["before"] = ok
    if "refs" in exp:
        ok = True
        for cap, param, var in exp["refs"]:
            ts = [t for t in tasks if t["capability"] == cap]
            ok &= bool(ts) and all(var in pir._vars_in(t.get("inputs", {}).get(param, ""))
                                   for t in ts)
        res["refs"] = ok
    return res


def score(result, exp):
    fin = result["findings"]
    exps = expectations(result["ir"], exp)
    hits = {
        "valid_final": result["ir"] is not None and not any(f["code"][0] in "IPS" for f in fin),
        "domain_ok": result["ir"] is not None and not any(f["code"][0] == "D" for f in fin),
        "expectations_met": all(exps.values()),
    }
    return hits, exps


def artifacts(result):
    """BPMN XML and drawing data for the result's graph (None if none)."""
    if result["graph"] is None:
        return None, None
    return (pir.to_bpmn_xml(result["graph"]),
            diagram_for(result["graph"], result["findings"]))


# ------------------------------------------------------------------ CLI

def _codes(findings):
    seen = []
    for f in findings:
        if f["code"] not in seen:
            seen.append(f["code"])
    return ",".join(seen)


def _verbose_emit(kind, **d):
    if kind == "llm":
        print("  [attempt %d] %.1fs, %s tokens, finish=%s" % (
            d["attempt"], d["seconds"], d["usage"].get("total_tokens"), d["finish_reason"]),
            file=sys.stderr)
    elif kind == "validation":
        for f in d["findings"]:
            print("    %s %s: %s" % (f["code"], f["where"], f["message"]), file=sys.stderr)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", default=os.path.join(HERE, "data", "tasks.jsonl"))
    ap.add_argument("--ids", help="comma-separated task ids to run")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--goal", help="plan one ad-hoc goal (needs --product)")
    ap.add_argument("--product", help="product id from data/scenario.json")
    ap.add_argument("--units", type=int, default=1, help="units the ad-hoc goal asks for")
    ap.add_argument("--bpmn", help="with --goal: write the BPMN XML here")
    ap.add_argument("-v", "--verbose", action="store_true", help="findings of every attempt")
    a = ap.parse_args()
    emit = _verbose_emit if a.verbose else _noop

    if a.goal:
        if a.product not in SCENARIO["products"]:
            sys.exit("--product must be one of: " + ", ".join(SCENARIO["products"]))
        r = plan(a.goal, a.product, emit=emit, units=a.units)
        print(json.dumps(r["ir"], ensure_ascii=False, indent=2))
        print("attempts: %d" % r["attempts"], file=sys.stderr)
        for f in r["findings"]:
            print("%s %s: %s" % (f["code"], f["where"], f["message"]), file=sys.stderr)
        if a.bpmn and r["graph"] is not None:
            with open(a.bpmn, "w", encoding="utf-8") as fh:
                fh.write(pir.to_bpmn_xml(r["graph"]))
            print("bpmn: " + a.bpmn, file=sys.stderr)
        sys.exit(1 if r["findings"] else 0)

    rows = [json.loads(l) for l in open(a.data, encoding="utf-8") if l.strip()]
    if a.ids:
        want = set(a.ids.split(","))
        rows = [r for r in rows if r["id"] in want]
    if a.limit:
        rows = rows[:a.limit]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_path = os.path.join(llm.out_dir("process-planning"), stamp + ".jsonl")
    print("model: %s   max attempts: %d   goals: %d" % (llm.describe(), MAX_ATTEMPTS, len(rows)))

    keys = ["valid_final", "domain_ok", "expectations_met"]
    totals = {k: 0 for k in keys}
    passed = first_ok = 0
    attempts_sum = 0
    with open(out_path, "w", encoding="utf-8") as out:
        for row in rows:
            t0 = time.time()
            units = row.get("expect", {}).get("units", 1)
            r = plan(row["goal"], row["product"], emit=emit, units=units)
            dt = time.time() - t0
            hits, exps = score(r, row.get("expect", {}))
            bpmn, drawing = artifacts(r)
            first_clean = not r["attempt_findings"][0]
            first_ok += first_clean
            attempts_sum += r["attempts"]
            for k in keys:
                totals[k] += hits[k]
            ok = all(hits.values())
            passed += ok
            line = "%-4s %6.1fs %6d tok  %d att" % (row["id"], dt, r["tokens"], r["attempts"])
            if ok:
                line += "  ok" + ("" if first_clean else "  (fixed by feedback: %s)"
                                  % _codes(r["attempt_findings"][0]))
            else:
                miss = [k for k in keys if not hits[k]]
                line += "  MISS " + ",".join(miss)
                if r["findings"]:
                    line += " [%s]" % _codes(r["findings"])
                bad = [k for k, v in exps.items() if not v]
                if bad:
                    line += " expect:" + ",".join(bad)
            print(line, flush=True)
            out.write(json.dumps({
                "id": row["id"], "goal": row["goal"], "product": row["product"],
                "units": units, "hits": hits, "expectations": exps,
                "valid_first_attempt": first_clean, "attempts": r["attempts"],
                "attempt_findings": r["attempt_findings"], "findings": r["findings"],
                "ir": r["ir"], "content": None if r["ir"] is not None else r["content"],
                "bpmn": bpmn, "diagram": drawing,
                "tokens": r["tokens"], "seconds": round(dt, 2)},
                ensure_ascii=False) + "\n")

    n = len(rows) or 1
    print("\n%-20s %d/%d" % ("valid_first_attempt", first_ok, len(rows)))
    for k in keys:
        print("%-20s %d/%d" % (k, totals[k], len(rows)))
    print("%-20s %d/%d" % ("all three", passed, len(rows)))
    print("mean attempts: %.2f" % (attempts_sum / n))
    print("records: " + out_path)


if __name__ == "__main__":
    main()

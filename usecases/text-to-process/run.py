#!/usr/bin/env python3
"""Written procedure (Verfahrensanweisung) -> block-structured process model -> BPMN.

A German standard operating procedure in prose becomes a process model in
the IR of ../process_ir.py, which compiles to BPMN 2.0. There is no
capability catalogue to plan from; the work is reading decisions ("bei
n.i.O. ..."), concurrency ("gleichzeitig", "parallel dazu") and order out of
the text. One request per procedure, the system prompt (prompt.md) carries
the format, the rules and one worked example. The IR is checked with
process_ir.check_ir (no catalogue, so capability names are not checked) and
the compiled graph with check_graph; on findings the model gets them back
and another try.

Usage:
  python3 usecases/text-to-process/run.py                    # score data/procedures.jsonl
  python3 usecases/text-to-process/run.py --id p03           # one item of the data set
  python3 usecases/text-to-process/run.py --text "..."       # model one procedure, print IR
  python3 usecases/text-to-process/run.py --file sop.txt --bpmn sop.bpmn
  python3 usecases/text-to-process/run.py --rescore run.jsonl # re-score a saved run, no LLM
  python3 usecases/text-to-process/run.py --selfcheck        # score gold and deliberately
                                                             # wrong models, no LLM call

Env: see ../llm.py (BASE_URL, MODEL, THINKING, ...), plus
  MAX_ATTEMPTS  default 3   model calls per procedure (first try + retries)
  MAX_TOKENS    default 16384 here (llm.py's 4096 is too small): with
                reasoning on, the model routinely thinks 4-8k tokens about
                a 130-word procedure before writing the JSON
  OUT           default files/usecases/text-to-process/

Scoring (deterministic, no LLM judge), against the hand-written gold IR:
  1. Alignment. Every gold task has a list of keyword alternatives in the
     row's "match" map; an alternative is a list of stems that must ALL
     occur in the model task's name (after folding case, umlauts, ß and
     dropping everything but letters and digits). Model and gold tasks are
     then paired one-to-one by maximum bipartite matching (augmenting paths,
     gold tasks in document order, each one's candidates tried strongest
     match first). task_recall = matched / gold tasks, task_precision =
     matched / model tasks.
  2. Footprint. process_ir.relations gives, for every task pair, '->'/'<-'
     (order), '||' (concurrent) or '#' (exclusive). Over the gold pairs whose
     tasks are both matched, the share where the model's pair has the same
     relation; also split by the gold relation (order / concurrent /
     exclusive).
  3. Gateways. A gold parallel (choice) counts as found if at least one pair
     of matched tasks from two of its branches is '||' ('#') in the model
     too. A model parallel (choice) is "invented" if it separates matched
     tasks but none of those pairs is '||' ('#') in gold.
  hits: valid (no findings after the last attempt), task_recall >= 0.8,
  task_precision >= 0.7, footprint >= 0.8, gateways (every gold gateway
  found, none invented). Raw numbers are stored next to them.
"""

import argparse
import copy
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import llm  # noqa: E402
import process_ir as P  # noqa: E402

SYSTEM = open(os.path.join(HERE, "prompt.md"), encoding="utf-8").read()
MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS", "3"))
MAX_TOKENS = int(os.environ.get("MAX_TOKENS", "16384"))
DATA = os.path.join(HERE, "data", "procedures.jsonl")

# Thresholds for the booleans in "hits"; see README "Scoring".
RECALL_MIN, PRECISION_MIN, FOOTPRINT_MIN = 0.8, 0.7, 0.8


def _noop(*_a, **_k):
    pass


def check(ir):
    """All findings for `ir`: IR checks, then (if the IR compiles) graph
    checks. Returns (findings, graph or None)."""
    findings = P.check_ir(ir)
    if P.check_schema(ir):
        return findings, None
    graph = P.compile_ir(ir)
    return findings + P.check_graph(graph), graph


_HINTS = {
    'a case is {"condition", "step"}': ' — "default" is a field of the choice '
    'next to "cases", not an entry in the cases list',
}


def _fmt(findings):
    return "\n".join("- %s %s%s%s" % (f["code"], f["message"], _HINTS.get(f["message"], ""),
                                      " (at %s)" % f["where"] if f.get("where") else "")
                      for f in findings)


def _repairs(text, drops=frozenset(), limit=6):
    """Candidate bracket fixes of `text` (starting at its '{'), as
    (n_edits, fixed_text). At every closing bracket that does not match the
    innermost open one, two readings are tried: the closer is one too many
    (dropped), or closers before it were forgotten (inserted, if it matches
    a bracket further out). Brackets still open at the end are appended.
    `limit` bounds the number of mismatches explored (2**limit candidates)."""
    out, stack, in_str, esc, edits = [], [], False, False, 0
    for pos, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if pos in drops:
                edits += 1
                continue
            if not stack:
                break
            if stack[-1] != ch:
                if len(drops) < limit:  # reading 1: this closer is extra
                    yield from _repairs(text, drops | {pos}, limit)
                if ch not in stack:
                    return
                while stack[-1] != ch:  # reading 2: closers were forgotten
                    out.append(stack.pop())
                    edits += 1
            stack.pop()
        out.append(ch)
        if not stack and not in_str:
            break
    if in_str:
        return
    edits += len(stack)
    yield edits, "".join(out) + "".join(reversed(stack))


_OPEN_COND = re.compile(r'("\$\{[^"{}]*)"')


def parse(content):
    """(ir, repaired). llm.extract_json, and if that fails, the bracket fix
    of the answer (see _repairs) that parses as JSON with the fewest
    process_ir.check_schema findings, then the fewest edits — the model's typical error on deeply nested IR,
    especially without reasoning, is one bracket too many or too few,
    usually after a condition string whose closing '}' it left out (also
    repaired: "${x == 'a'" -> "${x == 'a'}").
    Raises ValueError / JSONDecodeError if nothing parses."""
    try:
        return llm.extract_json(content), False
    except (ValueError, json.JSONDecodeError):
        body = content
        fence = re.search(r"```(?:json)?\s*(\{.*?)(?:```|$)", content, re.S)
        if fence:
            body = fence.group(1)
        if "{" not in body:
            raise
        body = body[body.find("{"):]
        # The model counts the '}' of a "${...}" condition as a JSON bracket
        # and leaves it out of the string; put it back first.
        body = _OPEN_COND.sub(lambda m: m.group(1) + '}"', body)
        try:
            return json.loads(body), True
        except json.JSONDecodeError:
            pass
        best = None
        for edits, fixed in _repairs(body):
            try:
                ir = json.loads(fixed)
            except json.JSONDecodeError:
                continue
            rank = (len(P.check_schema(ir)), edits)
            if best is None or rank < best[0]:
                best = (rank, ir)
        if best is None:
            raise
        return best[1], True


def _json_error(e):
    """A J001 message that shows the model where its JSON breaks: without
    the excerpt it tends to resend the identical broken text."""
    if isinstance(e, json.JSONDecodeError):
        near = e.doc[max(0, e.pos - 120):e.pos]
        return ("invalid JSON: %s. The text just before the error is: %s <-- here. "
                "Count the brackets of the enclosing blocks: a bracket closes a block "
                "too early or too late." % (e.msg, near))
    return "no JSON object in the answer (%s)" % e


def model_process(text, emit=_noop):
    """Model one procedure. `emit(kind, **data)` reports each request
    ("request"), model answer ("llm") and check ("validation").

    Returns {"ir", "findings", "attempts", "attempt_findings", "attempt_log",
    "tokens", "graph", "diagram"}; "findings" are those of the last attempt
    (empty = valid), "attempt_findings" one findings list per attempt,
    "attempt_log" one {"finish_reason", "seconds", "usage", "content",
    "repaired"} per attempt (content = the answer without reasoning;
    repaired = bracket slips were fixed before parsing, see _repairs),
    "graph"/"diagram" are None when the IR does not compile."""
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": text}]
    tokens, history, log = 0, [], []
    ir = graph = None
    findings = []
    for attempt in range(1, MAX_ATTEMPTS + 1):
        emit("request", attempt=attempt, messages=messages)
        msg, usage = llm.chat(messages, max_tokens=MAX_TOKENS)
        log.append({"finish_reason": msg["finish_reason"], "seconds": msg["seconds"],
                    "usage": usage, "content": msg["content"]})
        tokens += usage.get("total_tokens", 0)
        emit("llm", attempt=attempt, content=msg["content"], reasoning=msg["reasoning"],
             seconds=msg["seconds"], usage=usage, finish_reason=msg["finish_reason"])
        try:
            ir, repaired = parse(msg["content"])
            findings, graph = check(ir)
        except (ValueError, json.JSONDecodeError) as e:
            ir, graph, repaired = None, None, False
            findings = [P.finding("J001", _json_error(e))]
        log[-1]["repaired"] = repaired
        emit("validation", attempt=attempt, findings=findings, ir=ir, repaired=repaired)
        history.append(findings)
        if not findings:
            break
        if ir is None and msg["finish_reason"] == "length":
            # Cut off while thinking: the content is empty, nothing to correct.
            fix = ("Your previous answer hit the length limit before any JSON was "
                   "written. Keep your reasoning short and output only the JSON object.")
        else:
            fix = ("The process model has these problems:\n" + _fmt(findings)
                   + "\nAnswer again with only the corrected JSON object.")
        messages = messages + [{"role": "assistant", "content": msg["content"]},
                               {"role": "user", "content": fix}]
    return {"ir": ir, "findings": findings, "attempts": attempt,
            "attempt_findings": history, "attempt_log": log, "tokens": tokens, "graph": graph,
            "diagram": P.diagram(graph, findings) if graph else None}


# ---------------------------------------------------------------- scoring

_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def fold(s):
    return re.sub(r"[^a-z0-9]", "", llm.normalize(str(s)).lower().translate(_FOLD))


def match_strength(name, alternatives):
    """0 if no alternative matches `name`, else the folded length of the
    strongest matching alternative's stems (longer = more specific)."""
    n = fold(name)
    best = 0
    for alt in alternatives:
        stems = [fold(s) for s in alt]
        if all(s in n for s in stems):
            best = max(best, sum(len(s) for s in stems))
    return best


def align(model_tasks, gold_tasks, match):
    """One-to-one pairing, {gold index: model index}. Maximum bipartite
    matching (Kuhn's augmenting paths); each gold task tries its candidates
    strongest first, ties in document order."""
    cands = []
    for g in gold_tasks:
        alts = match.get(g["name"], [])
        scored = [(match_strength(m["name"], alts), i) for i, m in enumerate(model_tasks)]
        cands.append([i for s, i in sorted(scored, key=lambda x: (-x[0], x[1])) if s > 0])
    owner = {}  # model index -> gold index

    def augment(j, seen):
        for i in cands[j]:
            if i in seen:
                continue
            seen.add(i)
            if i not in owner or augment(owner[i], seen):
                owner[i] = j
                return True
        return False

    for j in range(len(gold_tasks)):
        augment(j, set())
    return {j: i for i, j in owner.items()}


def _blocks(ir, kind):
    """Every `kind` block ('parallel' or 'choice') as a list of branches,
    each branch the list of task dicts in it."""
    out = []

    def walk(step):
        if not isinstance(step, dict):
            return
        k = step.get("kind")
        if k == "sequence":
            for s in step.get("steps", []):
                walk(s)
        elif k == "parallel":
            if k == kind:
                out.append([P.iter_tasks({"root": b}) for b in step["branches"]])
            for b in step["branches"]:
                walk(b)
        elif k == "choice":
            subs = [c["step"] for c in step["cases"]] + (
                [step["default"]] if step.get("default") is not None else [])
            if k == kind:
                out.append([P.iter_tasks({"root": s}) for s in subs])
            for s in subs:
                walk(s)
    walk(ir["root"])
    return out


def _cross_pairs(branches):
    for x in range(len(branches)):
        for y in range(x + 1, len(branches)):
            for a in branches[x]:
                for b in branches[y]:
                    yield a, b


_REL_CLASS = {"->": "order", "<-": "order", "||": "concurrent", "#": "exclusive"}
_GATE_REL = {"parallel": "||", "choice": "#"}


def score(ir, row, findings=()):
    """(hits, metrics) of model IR `ir` against the row's gold IR and match
    map. A None or unparseable IR scores zero everywhere."""
    gold, match = row["gold"], row["match"]
    gtasks = P.iter_tasks(gold)
    try:
        if ir is None or P.check_schema(ir):
            raise ValueError
        mtasks = P.iter_tasks(ir)
        mrel = P.relations(ir, key=id)
    except (ValueError, KeyError, TypeError, AttributeError):
        ir, mtasks, mrel = None, [], {}
    pairs = align(mtasks, gtasks, match)
    g2m = {id(gtasks[j]): mtasks[i] for j, i in pairs.items()}
    m2g = {id(m): g for g, m in ((gtasks[j], mtasks[i]) for j, i in pairs.items())}
    grel = P.relations(gold, key=id)

    fp = {c: [0, 0] for c in ("order", "concurrent", "exclusive")}
    disagreements = []
    for x, a in enumerate(gtasks):
        for b in gtasks[x + 1:]:
            if id(a) not in g2m or id(b) not in g2m:
                continue
            g = grel[(id(a), id(b))]
            m = mrel.get((id(g2m[id(a)]), id(g2m[id(b)])))
            c = _REL_CLASS[g]
            fp[c][1] += 1
            if g == m:
                fp[c][0] += 1
            else:
                disagreements.append({"a": a["name"], "b": b["name"], "gold": g, "model": m})
    agree = sum(v[0] for v in fp.values())
    total = sum(v[1] for v in fp.values())

    gateways = []
    for kind in ("parallel", "choice"):
        for branches in _blocks(gold, kind):
            judged = [(a, b) for a, b in _cross_pairs(branches)
                      if id(a) in g2m and id(b) in g2m]
            found = any(mrel.get((id(g2m[id(a)]), id(g2m[id(b)]))) == _GATE_REL[kind]
                        for a, b in judged)
            gateways.append({"kind": kind, "branches": [[t["name"] for t in br] for br in branches],
                             "found": found, "judged_pairs": len(judged)})
    invented = []
    if ir is not None:
        for kind in ("parallel", "choice"):
            for branches in _blocks(ir, kind):
                judged = [(a, b) for a, b in _cross_pairs(branches)
                          if id(a) in m2g and id(b) in m2g]
                if judged and not any(grel[(id(m2g[id(a)]), id(m2g[id(b)]))] == _GATE_REL[kind]
                                      for a, b in judged):
                    invented.append({"kind": kind, "branches": [[t["name"] for t in br]
                                                                for br in branches]})

    # Split parts: the prompt asks for one task per action, and some gold
    # tasks name two ("Störmeldung quittieren und Anlage sichern"). An
    # unmatched model task that matches the stems of an already matched gold
    # task and runs in sequence with that task's partner counts as part of a
    # split — for precision only, not for recall or the footprint. A copy in
    # another choice case or parallel branch does not count.
    used = set(pairs.values())
    splits = []
    for i, m in enumerate(mtasks):
        if i in used:
            continue
        for j, k in sorted(pairs.items()):
            if (match_strength(m["name"], match.get(gtasks[j]["name"], [])) and
                    mrel.get((id(m), id(mtasks[k]))) in ("->", "<-")):
                splits.append({"gold": gtasks[j]["name"], "model": m["name"]})
                used.add(i)
                break

    recall = len(pairs) / len(gtasks)
    precision = (len(pairs) + len(splits)) / len(mtasks) if mtasks else 0.0
    footprint = agree / total if total else 0.0
    cap_same = sum(gtasks[j].get("capability") == mtasks[i].get("capability")
                   for j, i in pairs.items())
    metrics = {
        "gold_tasks": len(gtasks), "model_tasks": len(mtasks), "matched": len(pairs),
        "task_recall": round(recall, 3), "task_precision": round(precision, 3),
        "footprint": round(footprint, 3), "footprint_pairs": fp,
        "footprint_disagreements": disagreements,
        "gateways": gateways, "invented_gateways": invented,
        "capability_agreement": round(cap_same / len(pairs), 3) if pairs else 0.0,
        "alignment": [{"gold": gtasks[j]["name"], "model": mtasks[i]["name"]}
                      for j, i in sorted(pairs.items())],
        "unmatched_gold": [g["name"] for j, g in enumerate(gtasks) if j not in pairs],
        "split_parts": splits,
        "unmatched_model": [m["name"] for i, m in enumerate(mtasks) if i not in used],
    }
    hits = {
        "valid": ir is not None and not findings,
        "task_recall": recall >= RECALL_MIN,
        "task_precision": precision >= PRECISION_MIN,
        "footprint": total > 0 and footprint >= FOOTPRINT_MIN,
        "gateways": all(g["found"] for g in gateways) and not invented,
    }
    return hits, metrics


def gold_diagram(row):
    return P.diagram(P.compile_ir(row["gold"]))


# ------------------------------------------------------------- selfcheck

def _flatten(step):
    """Every parallel and choice replaced by a sequence of its branches."""
    k = step["kind"]
    if k == "sequence":
        return {"kind": "sequence", "steps": [_flatten(s) for s in step["steps"]]}
    if k == "parallel":
        return {"kind": "sequence", "steps": [_flatten(s) for s in step["branches"]]}
    if k == "choice":
        subs = [c["step"] for c in step["cases"]] + (
            [step["default"]] if step.get("default") is not None else [])
        return {"kind": "sequence", "steps": [_flatten(s) for s in subs]}
    return step


def _reverse(step):
    """Every sequence reversed (same tasks, gateways kept)."""
    step = copy.deepcopy(step)

    def walk(s):
        k = s["kind"]
        if k == "sequence":
            s["steps"] = [walk(x) for x in reversed(s["steps"])]
        elif k == "parallel":
            s["branches"] = [walk(x) for x in s["branches"]]
        elif k == "choice":
            for c in s["cases"]:
                c["step"] = walk(c["step"])
            if s.get("default") is not None:
                s["default"] = walk(s["default"])
        return s
    return walk(step)


def _swap_gateways(step):
    """Every choice becomes a parallel and every parallel a choice (on a
    made-up variable): decisions read as concurrency and vice versa."""
    k = step["kind"]
    if k == "sequence":
        return {"kind": "sequence", "steps": [_swap_gateways(s) for s in step["steps"]]}
    if k == "choice":
        subs = [c["step"] for c in step["cases"]] + (
            [step["default"]] if step.get("default") is not None else [])
        return {"kind": "parallel", "branches": [_swap_gateways(s) for s in subs]}
    if k == "parallel":
        b = [_swap_gateways(s) for s in step["branches"]]
        return {"kind": "choice", "cases": [{"condition": "${x == %d}" % i, "step": s}
                                            for i, s in enumerate(b[:-1])], "default": b[-1]}
    return step


def _all_parallel(ir):
    """All tasks as branches of one big parallel block."""
    return {"kind": "parallel", "branches": [dict(t) for t in P.iter_tasks(ir)]}


_GENERIC = ["Prüfen", "Dokumentieren", "Freigeben", "Buchen", "Informieren",
            "Bearbeiten", "Erstellen", "Abschließen", "Melden", "Durchführen"]


def _generic(step):
    """Same structure, every task renamed to a generic verb (cycling)."""
    step = copy.deepcopy(step)
    for k, t in enumerate(P.iter_tasks({"root": step})):
        t["name"] = _GENERIC[k % len(_GENERIC)]
    return step


def selfcheck(rows):
    """Score the gold IRs and deliberately wrong models against each gold,
    to show what the metric gives credit for. No model call."""
    variants = [
        ("gold", lambda r, o: r["gold"]["root"]),
        ("flattened", lambda r, o: _flatten(r["gold"]["root"])),
        ("reversed", lambda r, o: _reverse(r["gold"]["root"])),
        ("gateways-swapped", lambda r, o: _swap_gateways(r["gold"]["root"])),
        ("all-parallel", lambda r, o: _all_parallel(r["gold"])),
        ("generic-names", lambda r, o: _generic(r["gold"]["root"])),
        ("other-procedure", lambda r, o: o["gold"]["root"]),
    ]
    print("%-17s %s" % ("variant", "  ".join("%-22s" % r["id"] for r in rows)))
    for name, make in variants:
        cells, passed = [], 0
        for k, r in enumerate(rows):
            other = rows[(k + 1) % len(rows)]
            ir = {"id": "x", "root": copy.deepcopy(make(r, other))}
            hits, m = score(ir, r, check(ir)[0])
            passed += all(hits.values())
            cells.append("R%.2f P%.2f F%.2f G%d%s" % (m["task_recall"], m["task_precision"],
                                                     m["footprint"], hits["gateways"],
                                                     "*" if all(hits.values()) else " "))
        print("%-17s %s   passed %d/%d" % (name, "  ".join("%-22s" % c for c in cells),
                                          passed, len(rows)))
    print("\nR recall, P precision, F footprint agreement, G gateways ok, * all hits true")


# ------------------------------------------------------------------- CLI

def _line(rid, m, hits, prefix=""):
    keys = list(hits)
    misses = [k for k in keys if not hits[k]]
    return ("%-4s %s R %.2f  P %.2f  F %.2f  gw %d/%d%s  %s"
            % (rid, prefix, m["task_recall"], m["task_precision"], m["footprint"],
               sum(g["found"] for g in m["gateways"]), len(m["gateways"]),
               " +%d invented" % len(m["invented_gateways"]) if m["invented_gateways"] else "",
               "ok" if not misses else "MISS " + ",".join(misses)))


def rescore(path, rows):
    by_id = {r["id"]: r for r in rows}
    n = ok = 0
    for l in open(path, encoding="utf-8"):
        rec = json.loads(l)
        if rec["id"] not in by_id:
            continue
        hits, m = score(rec["ir"], by_id[rec["id"]], rec["findings"])
        n += 1
        ok += all(hits.values())
        print(_line(rec["id"], m, hits))
    print("all hits true: %d/%d" % (ok, n))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", default=DATA)
    ap.add_argument("--id", help="model and score only this item of the data set")
    ap.add_argument("--text", help="model this procedure text and print the IR")
    ap.add_argument("--file", help="model the procedure in this file and print the IR")
    ap.add_argument("--bpmn", help="with --text/--file/--id: write the BPMN XML here")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--rescore", metavar="JSONL",
                    help="re-score the IRs of a saved run against the current data "
                         "set (no model call), e.g. after editing a match map")
    ap.add_argument("--selfcheck", action="store_true",
                    help="score gold and deliberately wrong IRs, no model call")
    a = ap.parse_args()

    rows = [json.loads(l) for l in open(a.data, encoding="utf-8") if l.strip()]
    if a.selfcheck:
        selfcheck(rows)
        return
    if a.rescore:
        rescore(a.rescore, rows)
        return

    if a.text or a.file:
        text = a.text if a.text else open(a.file, encoding="utf-8").read()
        res = model_process(text)
        print(json.dumps(res["ir"], ensure_ascii=False, indent=2))
        for f in res["findings"]:
            print("FINDING %s %s %s" % (f["code"], f["message"], f.get("where", "")),
                  file=sys.stderr)
        print("attempts: %d   tokens: %d" % (res["attempts"], res["tokens"]), file=sys.stderr)
        if a.bpmn and res["graph"]:
            open(a.bpmn, "w", encoding="utf-8").write(P.to_bpmn_xml(res["graph"]))
            print("bpmn: " + a.bpmn, file=sys.stderr)
        sys.exit(1 if res["findings"] else 0)

    if a.id:
        rows = [r for r in rows if r["id"] == a.id]
        if not rows:
            sys.exit("no item %r in %s" % (a.id, a.data))
    if a.limit:
        rows = rows[:a.limit]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_path = os.path.join(llm.out_dir("text-to-process"), stamp + ".jsonl")
    print("model: %s   procedures: %d   max attempts: %d"
          % (llm.describe(), len(rows), MAX_ATTEMPTS))

    keys = ["valid", "task_recall", "task_precision", "footprint", "gateways"]
    totals = {k: 0 for k in keys}
    all_ok = 0
    sums = {"task_recall": 0.0, "task_precision": 0.0, "footprint": 0.0}
    with open(out_path, "w", encoding="utf-8") as out:
        for row in rows:
            t0 = time.time()
            res = model_process(row["text"])
            dt = time.time() - t0
            hits, m = score(res["ir"], row, res["findings"])
            for k in keys:
                totals[k] += hits[k]
            for k in sums:
                sums[k] += m[k]
            all_ok += all(hits.values())
            print(_line(row["id"], m, hits, "%6.1fs %6d tok  att %d "
                        % (dt, res["tokens"], res["attempts"])), flush=True)
            if a.bpmn and res["graph"]:
                open(a.bpmn, "w", encoding="utf-8").write(P.to_bpmn_xml(res["graph"]))
            out.write(json.dumps({
                "id": row["id"], "title": row["title"], "text": row["text"],
                "ir": res["ir"], "findings": res["findings"], "attempts": res["attempts"],
                "attempt_findings": res["attempt_findings"],
                "attempt_log": res["attempt_log"], "tokens": res["tokens"],
                "seconds": round(dt, 2), "hits": hits, "metrics": m,
                "diagram": res["diagram"], "gold_ir": row["gold"],
                "gold_diagram": gold_diagram(row)}, ensure_ascii=False) + "\n")

    n = len(rows)
    print("\nhit                 count")
    for k in keys:
        print("%-18s %3d/%d" % (k, totals[k], n))
    print("%-18s %3d/%d" % ("all five", all_ok, n))
    print("mean recall %.2f   mean precision %.2f   mean footprint %.2f"
          % tuple(sums[k] / max(n, 1) for k in ("task_recall", "task_precision", "footprint")))
    print("results: " + out_path)


if __name__ == "__main__":
    main()

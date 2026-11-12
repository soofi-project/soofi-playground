#!/usr/bin/env python3
"""Fault triage by tool calls: from an alarm report to a work order, or none.

A maintenance technician reports "M-203 steht schon wieder, Alarm E-417";
the model looks up the error code, fetches the evidence the manual asks
for, decides the cause, checks the spare part and either creates a work
order or explains why it does not. Seven narrow tools, unlike
machine-data-agent's one generic run_sql:

  lookup_error_code(code)                         manual entry, verbatim
  get_machine(machine_id)                         line and machine type
  get_alarm_history(machine_id, days)             alarm log
  get_sensor_trend(machine_id, signal, from, to)  daily min/avg/max
  get_maintenance_log(machine_id, days)           past interventions
  get_spare_part_stock(part_no)                   quantity and location
  create_work_order(machine_id, priority, cause_code, parts, description)
                                                  the one write; recorded
                                                  in the run, not executed

Bad arguments (unknown machine, signal, part or code) go back to the model
as an ERROR text, so it can recover or stop. The loop is the same as
machine-data-agent's: our own, small, ending on the first message without a
tool call.

Usage:
  python3 usecases/fault-triage-agent/seed_db.py               # optional, run.py seeds if missing
  python3 usecases/fault-triage-agent/run.py                   # score data/cases.jsonl
  python3 usecases/fault-triage-agent/run.py --ask "..." -v    # one report, show the tool calls

Env: see ../llm.py (BASE_URL, MODEL, ...), plus
  TRIAGE_DB  default <OUT>/maintenance.sqlite, seeded on first use. Not DB,
             which run_all.sh sets to machine-data-agent's database.
  MAX_TURNS  default 12
  OUT        default files/usecases/fault-triage-agent/

Scoring, per case: "outcome" — a work order was created iff the gold has
one (exactly one for a gold work order); for a gold work order also
"machine_id", "priority", "cause_code" and "parts" (as a set), field by
field; and "mentions" — each listed string appears in the answer (used
where the right answer is to escalate and name the missing part).
"""

import argparse
import datetime
import json
import os
import re
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import llm  # noqa: E402

DB = os.environ.get("TRIAGE_DB") or os.path.join(llm.out_dir("fault-triage-agent"),
                                                 "maintenance.sqlite")
MAX_TURNS = int(os.environ.get("MAX_TURNS", "12"))
NOW = "2026-10-23 10:00"
PRIORITIES = ["high", "medium", "low"]

SYSTEM = """You are the maintenance triage assistant of a manufacturing plant. Technicians and shift leads report alarms to you; you find the cause with your tools and either create a work order or explain why none is created. It is now %s (Friday).

Procedure:
1. Look up the error code with lookup_error_code. If the code is not in the manual, do not create a work order: say so and hand the case to the maintenance planner.
2. Fetch exactly the evidence the manual entry asks for (alarm history, sensor trends, maintenance log). Never guess a value; every figure you cite must come from a tool result.
3. Decide the cause by applying the manual's rules to that evidence. Use the manual's cause code verbatim. If the manual says no work order for that cause, create none.
4. Check the stock of every part the cause requires with get_spare_part_stock. If any required part has quantity 0, do not create a work order, even if asked to: name the missing part and hand the case to the maintenance planner.
5. Otherwise create exactly one work order. Priority: the one the manual entry gives; if it gives none, high when the machine is stopped, otherwise medium. List exactly the required parts (an empty list if none).

When you are done, reply in the language of the report: the cause and the evidence for it in two or three sentences, then the work order number or the reason there is none. That reply must not contain a tool call.""" % NOW


def _fn(name, desc, props, required):
    return {"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "required": required, "properties": props}}}


MACHINE = {"type": "string", "description": "Machine id, e.g. 'M-203'."}
TOOLS = [
    _fn("lookup_error_code", "Return the manual entry for an alarm code: meaning, what to check, causes with their cause codes and required parts.",
        {"code": {"type": "string", "description": "Alarm code, e.g. 'E-417'."}}, ["code"]),
    _fn("get_machine", "Return a machine's production line and type, e.g. press model or clamping force.",
        {"machine_id": MACHINE}, ["machine_id"]),
    _fn("get_alarm_history", "List the alarms of one machine in the last N days, newest first.",
        {"machine_id": MACHINE,
         "days": {"type": "integer", "description": "Look-back in days, 1-30. Default 7."}},
        ["machine_id"]),
    _fn("get_sensor_trend", "Daily min/avg/max of one sensor signal of one machine. An unknown signal returns the machine's available signals.",
        {"machine_id": MACHINE,
         "signal": {"type": "string", "description": "Signal name, e.g. 'hydraulic_pressure'."},
         "from_date": {"type": "string", "description": "First day, YYYY-MM-DD."},
         "to_date": {"type": "string", "description": "Last day, YYYY-MM-DD, inclusive."}},
        ["machine_id", "signal", "from_date", "to_date"]),
    _fn("get_maintenance_log", "List past maintenance work on one machine in the last N days.",
        {"machine_id": MACHINE,
         "days": {"type": "integer", "description": "Look-back in days, 1-90. Default 30."}},
        ["machine_id"]),
    _fn("get_spare_part_stock", "Quantity in stock and storage location of a spare part.",
        {"part_no": {"type": "string", "description": "Part number, e.g. 'DS-HP250'."}}, ["part_no"]),
    _fn("create_work_order", "Create a maintenance work order. Call at most once per report.",
        {"machine_id": MACHINE,
         "priority": {"type": "string", "enum": PRIORITIES},
         "cause_code": {"type": "string", "description": "Cause code from the manual, e.g. 'SEAL_LEAK'."},
         "parts": {"type": "array", "items": {"type": "string"},
                   "description": "Part numbers to pick for the job; empty if none."},
         "description": {"type": "string", "description": "What to do, one or two sentences."}},
        ["machine_id", "priority", "cause_code", "parts", "description"]),
]


def connect(check_same_thread=True):
    if not os.path.exists(DB):
        import importlib.util
        spec = importlib.util.spec_from_file_location("ft_seed", os.path.join(HERE, "seed_db.py"))
        seed = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(seed)
        seed.build(DB)
    return sqlite3.connect("file:%s?mode=ro" % DB, uri=True,
                           check_same_thread=check_same_thread)


class Ctx:
    """One report's state: the read-only db and the work orders created."""

    def __init__(self, db):
        self.db = db
        self.work_orders = []


def _machine(ctx, args):
    mid = str(args.get("machine_id") or "").strip().upper()
    if not ctx.db.execute("SELECT 1 FROM machines WHERE machine_id=?", (mid,)).fetchone():
        known = ", ".join(r[0] for r in ctx.db.execute("SELECT machine_id FROM machines"))
        return None, "ERROR: unknown machine %r; known: %s" % (args.get("machine_id"), known)
    return mid, None


def _days(args, default, hi):
    try:
        d = int(args.get("days") or default)
    except (TypeError, ValueError):
        d = default
    return max(1, min(d, hi))


def _since(days):
    t = datetime.datetime.strptime(NOW, "%Y-%m-%d %H:%M") - datetime.timedelta(days=days)
    return t.strftime("%Y-%m-%d %H:%M")


def tool_lookup_error_code(ctx, args):
    code = str(args.get("code") or "").strip().upper()
    if re.fullmatch(r"E\d{3}", code):
        code = code[0] + "-" + code[1:]
    row = ctx.db.execute("SELECT manual FROM error_codes WHERE code=?", (code,)).fetchone()
    if not row:
        return "ERROR: code %r is not in the manual." % args.get("code")
    return row[0]


def tool_get_machine(ctx, args):
    mid, err = _machine(ctx, args)
    if err:
        return err
    line, name = ctx.db.execute("SELECT line, name FROM machines WHERE machine_id=?",
                                (mid,)).fetchone()
    return "%s  %s  line %s" % (mid, name, line)


def tool_get_alarm_history(ctx, args):
    mid, err = _machine(ctx, args)
    if err:
        return err
    days = _days(args, 7, 30)
    rows = ctx.db.execute("SELECT ts, code, message FROM alarms WHERE machine_id=? AND ts>=?"
                          " ORDER BY ts DESC", (mid, _since(days))).fetchall()
    if not rows:
        return "no alarms for %s in the last %d days" % (mid, days)
    return "\n".join(["%s: %d alarm%s in the last %d days"
                      % (mid, len(rows), "" if len(rows) == 1 else "s", days)]
                     + ["%s  %s  %s" % r for r in rows])


def tool_get_sensor_trend(ctx, args):
    mid, err = _machine(ctx, args)
    if err:
        return err
    sig = str(args.get("signal") or "").strip()
    unit = ctx.db.execute("SELECT unit FROM signals WHERE machine_id=? AND signal=?",
                          (mid, sig)).fetchone()
    if not unit:
        have = ", ".join(r[0] for r in ctx.db.execute(
            "SELECT signal FROM signals WHERE machine_id=?", (mid,)))
        return "ERROR: %s has no signal %r; available: %s" % (mid, sig, have or "none")
    try:
        lo = datetime.date.fromisoformat(str(args.get("from_date"))[:10]).isoformat()
        hi = datetime.date.fromisoformat(str(args.get("to_date"))[:10]).isoformat()
    except ValueError:
        return "ERROR: from_date and to_date must be YYYY-MM-DD."
    rows = ctx.db.execute(
        "SELECT substr(ts,1,10) d, MIN(value), AVG(value), MAX(value), COUNT(*) FROM readings"
        " WHERE machine_id=? AND signal=? AND substr(ts,1,10) BETWEEN ? AND ?"
        " GROUP BY d ORDER BY d", (mid, sig, lo, hi)).fetchall()
    if not rows:
        return "no readings for %s %s between %s and %s (data: 2026-10-16 to %s)" % (
            mid, sig, lo, hi, NOW)
    lines = ["%s %s [%s], daily values" % (mid, sig, unit[0]), "day\tmin\tavg\tmax\thours"]
    lines += ["%s\t%.1f\t%.1f\t%.1f\t%d" % r for r in rows]
    return "\n".join(lines)


def tool_get_maintenance_log(ctx, args):
    mid, err = _machine(ctx, args)
    if err:
        return err
    days = _days(args, 30, 90)
    rows = ctx.db.execute("SELECT day, work, parts FROM maintenance_log WHERE machine_id=?"
                          " AND day>=? ORDER BY day DESC", (mid, _since(days)[:10])).fetchall()
    if not rows:
        return "no maintenance entries for %s in the last %d days" % (mid, days)
    return "\n".join("%s  %s%s" % (d, w, "  [parts: %s]" % p if p else "") for d, w, p in rows)


def tool_get_spare_part_stock(ctx, args):
    pn = str(args.get("part_no") or "").strip().upper()
    row = ctx.db.execute("SELECT part_no, description, qty, location FROM parts WHERE part_no=?",
                         (pn,)).fetchone()
    if not row:
        return "ERROR: unknown part number %r." % args.get("part_no")
    return "%s  %s  qty %d  %s" % row


def tool_create_work_order(ctx, args):
    mid, err = _machine(ctx, args)
    if err:
        return err
    prio = str(args.get("priority") or "").strip().lower()
    if prio not in PRIORITIES:
        return "ERROR: priority must be one of %s." % ", ".join(PRIORITIES)
    parts = args.get("parts")
    if isinstance(parts, str):  # tolerate "A, B" for a list
        parts = [p for p in re.split(r"[,\s]+", parts) if p]
    if not isinstance(parts, list):
        return "ERROR: parts must be a list of part numbers."
    wo = {"number": "WO-2026-%04d" % (4711 + len(ctx.work_orders)), "machine_id": mid,
          "priority": prio, "cause_code": str(args.get("cause_code") or "").strip(),
          "parts": [str(p).strip() for p in parts],
          "description": str(args.get("description") or "")}
    ctx.work_orders.append(wo)
    return "created %s for %s, priority %s" % (wo["number"], mid, prio)


HANDLERS = {
    "lookup_error_code": tool_lookup_error_code,
    "get_machine": tool_get_machine,
    "get_alarm_history": tool_get_alarm_history,
    "get_sensor_trend": tool_get_sensor_trend,
    "get_maintenance_log": tool_get_maintenance_log,
    "get_spare_part_stock": tool_get_spare_part_stock,
    "create_work_order": tool_create_work_order,
}


def _noop(*_a, **_k):
    pass


def agent(db, report, verbose=False, emit=_noop):
    """Run the tool loop. Returns (answer, transcript, stats); the work
    orders created are in stats["work_orders"].

    `emit(kind, **data)` is called after every model turn ("llm") and every
    tool execution ("tool") — the web UI's live trace."""
    ctx = Ctx(db)
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": report}]
    stats = {"turns": 0, "tool_calls": 0, "tool_errors": 0, "tokens": 0, "ending": None,
             "tools_used": [], "work_orders": ctx.work_orders}
    for _ in range(MAX_TURNS):
        emit("request", turn=stats["turns"] + 1, messages=messages)
        msg, usage = llm.chat(messages, tools=TOOLS)
        stats["turns"] += 1
        stats["tokens"] += usage.get("total_tokens", 0)
        calls = msg.get("tool_calls") or []
        emit("llm", turn=stats["turns"], content=msg["content"], reasoning=msg["reasoning"],
             seconds=msg["seconds"], usage=usage, finish_reason=msg["finish_reason"],
             tool_calls=[{"name": c["function"]["name"],
                          "arguments": c["function"].get("arguments")} for c in calls])
        messages.append({"role": "assistant", "content": msg["content"] or None,
                         **({"tool_calls": calls} if calls else {})})
        if not calls:
            stats["ending"] = "answer" if stats["tool_calls"] else "answer-without-tools"
            return msg["content"], messages, stats
        for c in calls:
            name = c["function"]["name"]
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = None
            if name not in HANDLERS:
                result = "ERROR: unknown tool %r; available: %s" % (name, ", ".join(HANDLERS))
            elif not isinstance(args, dict):
                result = "ERROR: arguments are not a valid JSON object."
            else:
                result = HANDLERS[name](ctx, args)
            stats["tool_calls"] += 1
            stats["tool_errors"] += result.startswith("ERROR")
            stats["tools_used"].append(name)
            emit("tool", turn=stats["turns"], name=name, args=args, result=result,
                 error=result.startswith("ERROR"))
            if verbose:
                shown = json.dumps(args, ensure_ascii=False) if isinstance(args, dict) else ""
                print("  -> %s %s\n     %s" % (name, shown[:200],
                      result.replace("\n", "\n     ")[:600]), file=sys.stderr)
            messages.append({"role": "tool", "tool_call_id": c.get("id", name),
                             "content": result})
    stats["ending"] = "max-turns"
    return "", messages, stats


def _norm(s):
    return re.sub(r"[\s_-]+", "", str(s)).upper()


def score(answer, work_orders, gold):
    """Field-by-field hits for one case; see the module docstring."""
    want = gold.get("work_order")
    hits = {}
    if want is None:
        hits["outcome"] = not work_orders
    else:
        hits["outcome"] = len(work_orders) == 1
        got = work_orders[-1] if work_orders else {}
        hits["machine_id"] = _norm(got.get("machine_id", "")) == _norm(want["machine_id"])
        hits["priority"] = got.get("priority") == want["priority"]
        hits["cause_code"] = _norm(got.get("cause_code", "")) == _norm(want["cause_code"])
        hits["parts"] = bool(got) and \
            {_norm(p) for p in got.get("parts", [])} == {_norm(p) for p in want["parts"]}
    if gold.get("mentions"):
        text = _norm(llm.normalize(answer))
        hits["mentions"] = all(_norm(m) in text for m in gold["mentions"])
    return hits


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cases", default=os.path.join(HERE, "data", "cases.jsonl"))
    ap.add_argument("--ask", help="triage a single report and print the answer")
    ap.add_argument("-v", "--verbose", action="store_true", help="print tool calls to stderr")
    a = ap.parse_args()
    db = connect()

    if a.ask:
        answer, _, stats = agent(db, a.ask, a.verbose)
        print(answer or "(no answer: %s)" % stats["ending"])
        for wo in stats["work_orders"]:
            print("work order: " + json.dumps(wo, ensure_ascii=False))
        return

    cases = [json.loads(l) for l in open(a.cases, encoding="utf-8") if l.strip()]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_path = os.path.join(llm.out_dir("fault-triage-agent"), stamp + ".jsonl")
    print("model: %s   db: %s   cases: %d" % (llm.describe(), DB, len(cases)))
    correct = 0
    with open(out_path, "w", encoding="utf-8") as out:
        for c in cases:
            t0 = time.time()
            answer, transcript, stats = agent(db, c["report"], a.verbose)
            dt = time.time() - t0
            hits = score(answer, stats["work_orders"], c["gold"])
            ok = all(hits.values())
            correct += ok
            wo = stats["work_orders"][-1] if stats["work_orders"] else None
            print("%-4s %5.1fs %2d turns %2d calls (%d err)  %-20s %-34s %s"
                  % (c["id"], dt, stats["turns"], stats["tool_calls"], stats["tool_errors"],
                     stats["ending"],
                     "%s %s %s" % (wo["cause_code"], wo["priority"], ",".join(wo["parts"]) or "-")
                     if wo else "no work order",
                     "ok" if ok else "MISS " + ",".join(k for k, v in hits.items() if not v)),
                  flush=True)
            out.write(json.dumps({"id": c["id"], "report": c["report"], "answer": answer,
                                  "work_orders": stats["work_orders"], "hits": hits,
                                  "stats": stats, "seconds": round(dt, 2),
                                  "transcript": transcript}, ensure_ascii=False) + "\n")
    print("\ncorrect: %d/%d" % (correct, len(cases)))
    print("transcripts: " + out_path)


if __name__ == "__main__":
    main()

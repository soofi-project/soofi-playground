#!/usr/bin/env python3
"""Natural-language questions about production data, answered by tool calls.

A shift lead asks "Welche Linie hatte letzte Woche die meisten Stillstände
und warum?"; the model reads the schema, writes SQL, looks at the result and
answers. Two tools, both read-only:

  get_schema()      the CREATE statements, column comments included — they
                    are the data dictionary (see seed_db.py)
  run_sql(query)    one SELECT/WITH statement, at most MAX_ROWS rows back;
                    an error goes back to the model as text so it can fix it

The loop is deliberately our own and small — a few dozen lines instead of
opencode or Hermes. Soofi-S's agent-protocol failures are mostly
triggered by a harness's large context; here the model sees a short system
prompt and two tool schemas, and the loop ends on the first message without
a tool call, as the OpenAI protocol defines it.

Usage:
  python3 usecases/machine-data-agent/seed_db.py               # once
  python3 usecases/machine-data-agent/run.py                   # score data/questions.jsonl
  python3 usecases/machine-data-agent/run.py --ask "..." -v    # one question, show the tool calls

Env: see ../llm.py (BASE_URL, MODEL, ...), plus
  DB         default files/usecases/machine-data-agent/plant.sqlite
  MAX_TURNS  default 10
  MAX_ROWS   default 50
  OUT        default files/usecases/machine-data-agent/

Scoring: each question's gold values are computed from the database by the
SQL in questions.jsonl. "text" golds must appear in the answer (any column
of the gold row), "number"/"percent" golds as a number within "tol"
(German and English number formats both accepted; for "percent" a fraction
like 0.62 counts as 62 %).
"""

import argparse
import json
import os
import re
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import llm  # noqa: E402

DB = os.environ.get("DB") or os.path.join(llm.out_dir("machine-data-agent"), "plant.sqlite")
MAX_TURNS = int(os.environ.get("MAX_TURNS", "10"))
MAX_ROWS = int(os.environ.get("MAX_ROWS", "50"))

SYSTEM = """You are a production data analyst for a manufacturing plant. You answer questions from shift leads and plant managers by querying the plant's SQLite database with the tools you have.

- Call get_schema first, then run_sql as often as you need. Never guess a number; every figure in your answer must come from a query result.
- The data covers calendar week 43, 2026-10-19 (Monday) to 2026-10-23 (Friday). "This week", "last week" and "KW 43" all mean that week.
- OEE per machine = availability x performance x quality, which here reduces to SUM(ideal_cycle_s * good_parts) / SUM(planned_min * 60). Scrap rate = scrap_parts / (good_parts + scrap_parts).
- When you have the answer, reply in the language of the question with the result first, then one or two sentences on how you got it. That reply must not contain a tool call."""

TOOLS = [
    {"type": "function", "function": {
        "name": "get_schema",
        "description": "Return the database schema: all CREATE TABLE statements with column comments.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "run_sql",
        "description": "Run one read-only SQL query (SELECT or WITH) against the SQLite database and return the rows.",
        "parameters": {"type": "object", "required": ["query"], "properties": {
            "query": {"type": "string", "description": "A single SQLite SELECT or WITH statement."}}}}},
]


def connect(check_same_thread=True):
    if not os.path.exists(DB):
        sys.exit("no database at %s — run seed_db.py first" % DB)
    return sqlite3.connect("file:%s?mode=ro" % DB, uri=True,
                           check_same_thread=check_same_thread)


def tool_get_schema(db, _args):
    rows = db.execute("SELECT sql FROM sqlite_master WHERE type='table' ORDER BY name")
    return "\n".join(r[0] + ";" for r in rows)


def tool_run_sql(db, args):
    q = (args.get("query") or "").strip().rstrip(";")
    if not re.match(r"(?is)^\s*(select|with)\b", q) or ";" in q:
        return "ERROR: only a single SELECT or WITH statement is allowed."
    try:
        cur = db.execute(q)
        cols = [c[0] for c in cur.description]
        rows = cur.fetchmany(MAX_ROWS + 1)
    except sqlite3.Error as e:
        return "ERROR: %s" % e
    lines = ["\t".join(cols)] + ["\t".join("" if v is None else str(v) for v in r)
                                  for r in rows[:MAX_ROWS]]
    if len(rows) > MAX_ROWS:
        lines.append("... truncated after %d rows; aggregate or add LIMIT." % MAX_ROWS)
    return "\n".join(lines)


HANDLERS = {"get_schema": tool_get_schema, "run_sql": tool_run_sql}


def _noop(*_a, **_k):
    pass


def agent(db, question, verbose=False, emit=_noop):
    """Run the tool loop. Returns (answer, transcript, stats).

    `emit(kind, **data)` is called after every model turn ("llm") and every
    tool execution ("tool") — the web UI's live trace."""
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": question}]
    stats = {"turns": 0, "tool_calls": 0, "tool_errors": 0, "tokens": 0, "ending": None}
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
            elif args is None:
                result = "ERROR: arguments are not valid JSON."
            else:
                result = HANDLERS[name](db, args)
            stats["tool_calls"] += 1
            stats["tool_errors"] += result.startswith("ERROR")
            emit("tool", turn=stats["turns"], name=name, args=args, result=result,
                 error=result.startswith("ERROR"))
            if verbose:
                shown = args.get("query", "") if isinstance(args, dict) else ""
                print("  -> %s %s\n     %s" % (name, shown,
                      result.replace("\n", "\n     ")[:600]), file=sys.stderr)
            messages.append({"role": "tool", "tool_call_id": c.get("id", name),
                             "content": result})
    stats["ending"] = "max-turns"
    return "", messages, stats


def numbers(text):
    """All plausible readings of the numbers in `text`, German and English."""
    out = []
    for tok in re.findall(r"\d[\d.,']*\d|\d", text):
        tok = tok.replace("'", "")
        cands = {tok.replace(".", "").replace(",", "."),   # 1.234,5 -> 1234.5
                 tok.replace(",", "")}                      # 1,234.5 -> 1234.5
        for c in cands:
            try:
                out.append(float(c))
            except ValueError:
                pass
    return out


def score(answer, q, db):
    answer = llm.normalize(answer)
    hits = []
    for g in q["gold"]:
        row = db.execute(g["sql"]).fetchone()
        if g["kind"] == "text":
            hits.append(any(str(v).lower() in answer.lower() for v in row if v is not None))
        else:
            want = float(row[0])
            nums = numbers(answer)
            if g["kind"] == "percent":
                nums += [n * 100 for n in nums if n <= 1]
            hits.append(any(abs(n - want) <= g["tol"] for n in nums))
    return hits


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--questions", default=os.path.join(HERE, "data", "questions.jsonl"))
    ap.add_argument("--ask", help="answer a single question and print it")
    ap.add_argument("-v", "--verbose", action="store_true", help="print tool calls to stderr")
    a = ap.parse_args()
    db = connect()

    if a.ask:
        answer, _, stats = agent(db, a.ask, a.verbose)
        print(answer or "(no answer: %s)" % stats["ending"])
        return

    qs = [json.loads(l) for l in open(a.questions, encoding="utf-8") if l.strip()]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_path = os.path.join(llm.out_dir("machine-data-agent"), stamp + ".jsonl")
    print("model: %s   db: %s   questions: %d" % (llm.describe(), DB, len(qs)))
    correct = 0
    with open(out_path, "w", encoding="utf-8") as out:
        for q in qs:
            t0 = time.time()
            answer, transcript, stats = agent(db, q["question"], a.verbose)
            dt = time.time() - t0
            hits = score(answer, q, db)
            correct += all(hits)
            print("%-4s %5.1fs %2d turns %2d calls (%d err)  %-20s %s"
                  % (q["id"], dt, stats["turns"], stats["tool_calls"], stats["tool_errors"],
                     stats["ending"], "ok" if all(hits) else "MISS %s" % hits), flush=True)
            out.write(json.dumps({"id": q["id"], "question": q["question"], "answer": answer,
                                  "hits": hits, "stats": stats, "seconds": round(dt, 2),
                                  "transcript": transcript}, ensure_ascii=False) + "\n")
    print("\ncorrect: %d/%d" % (correct, len(qs)))
    print("transcripts: " + out_path)


if __name__ == "__main__":
    main()

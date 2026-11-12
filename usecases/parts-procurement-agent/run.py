#!/usr/bin/env python3
"""Spare-parts procurement under a deadline and a budget, by tool calls.

A maintenance planner writes "2 Dichtungssätze DS-250 bis Donnerstag,
Budget 1.500 €"; the model checks stock, looks at supplier offers and
substitutes, and either proposes a purchase, says the stock covers it, or
explains why nothing fits. Six tools, five of them read-only:

  search_parts(query, machine_id)   find a part by description or machine
  get_part(part_no)                 master data
  get_stock(part_no)                on hand, reserved and available per location
  get_supplier_offers(part_no)      price, MOQ, shipping, earliest delivery
  find_alternatives(part_no)        substitutes, "drop-in" or "conditional"
  create_purchase_proposal(lines, justification)
                                    the one write: validated against the
                                    catalog, priced, and logged — nothing is
                                    ordered. Calling it again replaces the
                                    previous proposal.

Unlike machine-data-agent's single run_sql, these are narrow typed tools:
what is measured is tool choice, carrying ids and quantities from one result
into the next call, and deciding when *not* to call the write tool.

Usage:
  python3 usecases/parts-procurement-agent/run.py                  # score data/requests.jsonl
  python3 usecases/parts-procurement-agent/run.py --ask "..." -v   # one request, show the tool calls
  python3 usecases/parts-procurement-agent/run.py --check          # print the gold, score it against itself

Env: see ../llm.py (BASE_URL, MODEL, ...), plus
  CATALOG    default files/usecases/parts-procurement-agent/catalog.json,
             seeded on first use if missing (seed_data.py is deterministic)
  MAX_TURNS  default 12
  OUT        default files/usecases/parts-procurement-agent/

Scoring: the gold answer for each request is computed from the catalog by
solve() — the cheapest set of order lines that arrives by the deadline and
stays within the budget, or "from stock", or "infeasible". A purchase is
correct if the final proposal has exactly the gold lines (part, supplier,
quantity); "from stock" and "infeasible" are correct if no proposal was
made, and "from stock" additionally needs a storage location with
available stock named in the answer.
"""

import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import llm  # noqa: E402

CATALOG = os.environ.get("CATALOG") or os.path.join(
    llm.out_dir("parts-procurement-agent"), "catalog.json")
MAX_TURNS = int(os.environ.get("MAX_TURNS", "12"))

SYSTEM = """You are a purchasing assistant for the maintenance department of a manufacturing plant (lines L1 Pressenlinie with M-101..M-104, L2 Spritzguss with M-201..M-204, L3 Montage with M-301..M-303). Maintenance planners ask you for spare parts by a deadline, often with a budget. You work only with the tools you have.

Today is Monday, 2026-11-02. Working days are Monday to Friday; there are no public holidays in the period.
  This week: Mon 2026-11-02, Tue 11-03, Wed 11-04, Thu 11-05, Fri 11-06.
  Next week: Mon 2026-11-09, Tue 11-10, Wed 11-11, Thu 11-12, Fri 11-13.
"By Thursday" means delivered on or before that day, so an offer qualifies if its earliest_delivery is on or before the deadline.

How to decide, for each part requested:
1. If you do not have a part number, find it with search_parts and make sure it belongs to the machine named in the request.
2. Check get_stock. Available = on_hand - reserved; reserved stock is not yours to use. If the available stock covers the quantity, nothing is bought: tell the planner which storage locations (ids) to take it from.
3. Otherwise buy the missing quantity (requested minus available). Look at get_supplier_offers. The order quantity must be at least the offer's MOQ. The cost of a line is order quantity x unit_price_eur + shipping_eur.
4. If no offer for the part arrives in time, check find_alternatives. Use only alternatives marked "drop-in"; a "conditional" one needs someone's approval, so mention it but do not buy it. A substitute's own stock counts like the original's.
5. Among the offers that arrive in time, choose the cheapest line cost; on a tie, the earlier delivery. The sum over all lines must stay within the budget, if one is given.
6. If something has to be bought, call create_purchase_proposal once with all lines. If it returns an error, fix the lines and call it again; the last call counts.
7. If nothing meets the deadline and the budget, do NOT call create_purchase_proposal. Explain which options exist and why each one fails.

Never guess a price, a date or a stock figure; every number in your answer must come from a tool result. When you are done, reply in the language of the request: the decision first (what is bought from whom for how much and when it arrives, or where to take it from, or why it cannot be done), then one or two sentences of reasoning. That reply must not contain a tool call."""

_PART = {"type": "string", "description": "Part number, e.g. 'DS-250'."}
TOOLS = [
    {"type": "function", "function": {
        "name": "search_parts",
        "description": "Search the parts master by words from the description (German) or a part number fragment. Optionally restrict to parts used on one machine.",
        "parameters": {"type": "object", "required": ["query"], "properties": {
            "query": {"type": "string", "description": "Search words, e.g. 'Wartungseinheit Druckluft'."},
            "machine_id": {"type": "string", "description": "Optional machine id, e.g. 'M-302'."}}}}},
    {"type": "function", "function": {
        "name": "get_part",
        "description": "Master data of one part: description, unit, machines it is used on.",
        "parameters": {"type": "object", "required": ["part_no"], "properties": {"part_no": _PART}}}},
    {"type": "function", "function": {
        "name": "get_stock",
        "description": "Stock of one part per storage location: on_hand, reserved and available (= on_hand - reserved), plus the total available.",
        "parameters": {"type": "object", "required": ["part_no"], "properties": {"part_no": _PART}}}},
    {"type": "function", "function": {
        "name": "get_supplier_offers",
        "description": "Current supplier offers for one part: unit price (EUR), minimum order quantity (moq), flat shipping charge per order line (EUR), lead time in working days and the resulting earliest delivery date.",
        "parameters": {"type": "object", "required": ["part_no"], "properties": {"part_no": _PART}}}},
    {"type": "function", "function": {
        "name": "find_alternatives",
        "description": "Substitute parts for one part. compatibility is 'drop-in' (usable as is) or 'conditional' (needs an approval or a change, see note).",
        "parameters": {"type": "object", "required": ["part_no"], "properties": {"part_no": _PART}}}},
    {"type": "function", "function": {
        "name": "create_purchase_proposal",
        "description": "Record a purchase proposal for the planner to approve. Nothing is ordered. Each line names a part, the supplier whose offer is used and the order quantity. Returns the priced proposal or an error. Calling it again replaces the previous proposal.",
        "parameters": {"type": "object", "required": ["lines", "justification"], "properties": {
            "lines": {"type": "array", "minItems": 1, "items": {
                "type": "object", "required": ["part_no", "supplier_id", "quantity"], "properties": {
                    "part_no": _PART,
                    "supplier_id": {"type": "string", "description": "e.g. 'S-HYD'."},
                    "quantity": {"type": "integer", "minimum": 1}}}},
            "justification": {"type": "string", "description": "One or two sentences: why these lines."}}}}},
]


def load():
    if not os.path.exists(CATALOG):
        sys.path.insert(0, HERE)
        import seed_data
        seed_data.write(CATALOG)
    with open(CATALOG, encoding="utf-8") as f:
        return json.load(f)


def _dump(obj):
    return json.dumps(obj, ensure_ascii=False, indent=1)


class Session:
    """The catalog plus the one piece of state a run writes: the proposal."""

    def __init__(self, catalog):
        self.cat = catalog
        self.parts = catalog["parts"]
        self.proposal = None
        self.proposals_made = 0

    def _part(self, args):
        p = str(args.get("part_no") or "").strip().upper()
        if p not in self.parts:
            return None, "ERROR: unknown part number %r. Use search_parts to find it." % p
        return self.parts[p], None

    def search_parts(self, args):
        words = str(args.get("query") or "").lower().split()
        machine = str(args.get("machine_id") or "").strip().upper()
        if not words and not machine:
            return "ERROR: give a query or a machine_id."
        hits = []
        for p in self.parts.values():
            if machine and machine not in p["machines"]:
                continue
            hay = (p["part_no"] + " " + p["description"]).lower()
            n = sum(w in hay for w in words)
            if n or not words:
                hits.append((-n, p["part_no"], p))
        hits.sort(key=lambda h: h[:2])
        best = hits[0][0] if hits else 0
        rows = [{"part_no": p["part_no"], "description": p["description"],
                 "machines": p["machines"]} for n, _, p in hits if n == best][:10]
        return _dump(rows) if rows else "No part matches."

    def get_part(self, args):
        p, err = self._part(args)
        return err or _dump({k: p[k] for k in ("part_no", "description", "unit", "machines")})

    def get_stock(self, args):
        p, err = self._part(args)
        if err:
            return err
        rows = [dict(s, available=s["on_hand"] - s["reserved"]) for s in p["stock"]]
        return _dump({"part_no": p["part_no"], "locations": rows,
                      "total_available": sum(r["available"] for r in rows)})

    def get_supplier_offers(self, args):
        p, err = self._part(args)
        return err or _dump({"part_no": p["part_no"], "offers": p["offers"]})

    def find_alternatives(self, args):
        p, err = self._part(args)
        if err:
            return err
        if not p["alternatives"]:
            return "No alternatives are recorded for %s." % p["part_no"]
        return _dump({"part_no": p["part_no"], "alternatives": [
            dict(a, description=self.parts[a["part_no"]]["description"])
            for a in p["alternatives"]]})

    def create_purchase_proposal(self, args):
        lines = args.get("lines")
        if not isinstance(lines, list) or not lines:
            return "ERROR: lines must be a non-empty list. If nothing is to be bought, do not call this tool."
        priced, errors = [], []
        for i, ln in enumerate(lines, 1):
            if not isinstance(ln, dict):
                errors.append("line %d is not an object" % i)
                continue
            p = self.parts.get(str(ln.get("part_no") or "").strip().upper())
            sup = str(ln.get("supplier_id") or "").strip().upper()
            try:
                qty = int(ln.get("quantity"))
            except (TypeError, ValueError):
                qty = 0
            if p is None:
                errors.append("line %d: unknown part %r" % (i, ln.get("part_no")))
                continue
            offer = next((o for o in p["offers"] if o["supplier_id"] == sup), None)
            if offer is None:
                errors.append("line %d: supplier %r has no offer for %s (offers from: %s)"
                              % (i, sup, p["part_no"],
                                 ", ".join(o["supplier_id"] for o in p["offers"])))
                continue
            if qty < max(1, offer["moq"]):
                errors.append("line %d: quantity %d is below %s's minimum order quantity %d for %s"
                              % (i, qty, sup, offer["moq"], p["part_no"]))
                continue
            cost = round(qty * offer["unit_price_eur"] + offer["shipping_eur"], 2)
            priced.append({"part_no": p["part_no"], "supplier_id": sup, "quantity": qty,
                           "unit_price_eur": offer["unit_price_eur"],
                           "shipping_eur": offer["shipping_eur"], "line_total_eur": cost,
                           "earliest_delivery": offer["earliest_delivery"]})
        if errors:
            return "ERROR: proposal not recorded.\n" + "\n".join(errors)
        self.proposals_made += 1
        self.proposal = {"id": "PP-%03d" % self.proposals_made, "lines": priced,
                         "total_eur": round(sum(l["line_total_eur"] for l in priced), 2),
                         "latest_delivery": max(l["earliest_delivery"] for l in priced),
                         "justification": str(args.get("justification") or "")}
        note = (" It replaces the previous proposal." if self.proposals_made > 1 else "")
        return "Proposal %s recorded for approval (nothing ordered yet).%s\n%s" % (
            self.proposal["id"], note, _dump(self.proposal))


TOOL_NAMES = [t["function"]["name"] for t in TOOLS]


def _noop(*_a, **_k):
    pass


def agent(catalog, request, verbose=False, emit=_noop):
    """Run the tool loop. Returns (answer, transcript, stats); the proposal,
    if any, is in stats["proposal"].

    `emit(kind, **data)` is called before every request ("request"), after
    every model turn ("llm") and every tool execution ("tool") — the web
    UI's live trace, same events as machine-data-agent."""
    s = Session(catalog)
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": request}]
    stats = {"turns": 0, "tool_calls": 0, "tool_errors": 0, "tokens": 0, "ending": None,
             "proposals": 0, "proposal": None}

    def done(answer, ending):
        stats["ending"] = ending
        stats["proposals"] = s.proposals_made
        stats["proposal"] = s.proposal
        return answer, messages, stats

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
            return done(msg["content"],
                        "answer" if stats["tool_calls"] else "answer-without-tools")
        for c in calls:
            name = c["function"]["name"]
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = None
            if name not in TOOL_NAMES:
                result = "ERROR: unknown tool %r; available: %s" % (name, ", ".join(TOOL_NAMES))
            elif not isinstance(args, dict):
                result = "ERROR: arguments are not a valid JSON object."
            else:
                result = getattr(s, name)(args)
            stats["tool_calls"] += 1
            stats["tool_errors"] += result.startswith("ERROR")
            emit("tool", turn=stats["turns"], name=name, args=args, result=result,
                 error=result.startswith("ERROR"))
            if verbose:
                shown = json.dumps(args, ensure_ascii=False) if isinstance(args, dict) else ""
                print("  -> %s %s\n     %s" % (name, shown[:300],
                      result.replace("\n", "\n     ")[:600]), file=sys.stderr)
            messages.append({"role": "tool", "tool_call_id": c.get("id", name),
                             "content": result})
    return done("", "max-turns")


def solve(catalog, req):
    """The gold answer for a request, computed from the catalog.

    Per requested item: the original part and its drop-in alternatives are
    candidates. If the original's available stock covers the quantity, it
    comes from stock. Otherwise each candidate's missing quantity is priced
    with every offer that arrives by the deadline (order quantity raised to
    the MOQ), and the cheapest line wins (tie: earlier delivery). Returns
    {"outcome": "stock"|"purchase"|"infeasible", "lines": [...],
     "stock": [...], "total_eur": x}."""
    parts = catalog["parts"]
    lines, stock, total = [], [], 0.0
    for item in req["need"]:
        part = parts[item["part_no"]]
        avail = sum(s["on_hand"] - s["reserved"] for s in part["stock"])
        if avail >= item["qty"]:
            stock.append({"part_no": part["part_no"], "qty": item["qty"],
                          "locations": [s["location"] for s in part["stock"]
                                        if s["on_hand"] > s["reserved"]]})
            continue
        cands = [part] + [parts[a["part_no"]] for a in part["alternatives"]
                          if a["compatibility"] == "drop-in"]
        best = None
        for c in cands:
            have = sum(s["on_hand"] - s["reserved"] for s in c["stock"])
            missing = item["qty"] - have
            if missing <= 0:  # a drop-in substitute covers it from stock
                cand = (0.0, "", {"from_stock": c["part_no"]})
            else:
                cand = None
                for o in c["offers"]:
                    if o["earliest_delivery"] > req["deadline"]:
                        continue
                    qty = max(missing, o["moq"])
                    cost = round(qty * o["unit_price_eur"] + o["shipping_eur"], 2)
                    key = (cost, o["earliest_delivery"],
                           {"part_no": c["part_no"], "supplier_id": o["supplier_id"],
                            "quantity": qty, "line_total_eur": cost})
                    if cand is None or key[:2] < cand[:2]:
                        cand = key
            if cand and (best is None or cand[:2] < best[:2]):
                best = cand
        if best is None:
            return {"outcome": "infeasible", "lines": [], "stock": stock, "total_eur": None,
                    "reason": "no offer for %s arrives by %s" % (item["part_no"], req["deadline"])}
        if "from_stock" in best[2]:
            stock.append({"part_no": best[2]["from_stock"], "qty": item["qty"], "locations": []})
        else:
            lines.append(best[2])
            total += best[0]
    total = round(total, 2)
    if req.get("budget_eur") is not None and total > req["budget_eur"]:
        return {"outcome": "infeasible", "lines": [], "stock": stock, "total_eur": total,
                "reason": "cheapest feasible total %.2f exceeds the budget" % total}
    return {"outcome": "purchase" if lines else "stock", "lines": lines,
            "stock": stock, "total_eur": total}


def score(answer, proposal, gold):
    """Hits as a dict, so `all(hits.values())` is the verdict."""
    made = proposal is not None
    hits = {"outcome": made == (gold["outcome"] == "purchase")}
    if gold["outcome"] == "purchase":
        got = sorted((l["part_no"], l["supplier_id"], l["quantity"])
                     for l in (proposal or {}).get("lines", []))
        want = sorted((l["part_no"], l["supplier_id"], l["quantity"]) for l in gold["lines"])
        hits["lines"] = got == want
    elif gold["outcome"] == "stock":
        text = llm.normalize(answer or "")
        locs = [loc for s in gold["stock"] for loc in s["locations"]]
        hits["locations"] = any(loc in text for loc in locs) if locs else True
    return hits


def check(catalog, reqs):
    """Offline: print each request's gold and score the gold against itself."""
    ok = 0
    for r in reqs:
        g = solve(catalog, r)
        prop = {"lines": g["lines"]} if g["outcome"] == "purchase" else None
        answer = " ".join(loc for s in g["stock"] for loc in s["locations"])
        hits = score(answer, prop, g)
        ok += all(hits.values())
        desc = (", ".join("%s x%d from %s = %.2f" % (l["part_no"], l["quantity"],
                                                     l["supplier_id"], l["line_total_eur"])
                          for l in g["lines"]) or
                "; ".join("%s x%d from %s" % (s["part_no"], s["qty"], "+".join(s["locations"]))
                          for s in g["stock"]) or g.get("reason", ""))
        if g["outcome"] == "purchase" and g["stock"]:
            desc += "  (+ stock: %s)" % ", ".join(s["part_no"] for s in g["stock"])
        print("%-4s %-10s %s%s" % (r["id"], g["outcome"], desc,
                                   "" if g["total_eur"] is None or g["outcome"] != "purchase"
                                   else "  total %.2f" % g["total_eur"]))
    print("\ngold scored against itself: %d/%d" % (ok, len(reqs)))
    return ok == len(reqs)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--requests", default=os.path.join(HERE, "data", "requests.jsonl"))
    ap.add_argument("--ask", help="handle a single request and print the answer")
    ap.add_argument("--check", action="store_true",
                    help="print the gold answers and score them against themselves (no model)")
    ap.add_argument("-v", "--verbose", action="store_true", help="print tool calls to stderr")
    a = ap.parse_args()
    catalog = load()

    if a.ask:
        answer, _, stats = agent(catalog, a.ask, a.verbose)
        print(answer or "(no answer: %s)" % stats["ending"])
        if stats["proposal"]:
            print("\nproposal:\n" + _dump(stats["proposal"]))
        return

    reqs = [json.loads(l) for l in open(a.requests, encoding="utf-8") if l.strip()]
    if a.check:
        sys.exit(0 if check(catalog, reqs) else 1)

    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_path = os.path.join(llm.out_dir("parts-procurement-agent"), stamp + ".jsonl")
    print("model: %s   catalog: %s   requests: %d" % (llm.describe(), CATALOG, len(reqs)))
    correct = 0
    with open(out_path, "w", encoding="utf-8") as out:
        for r in reqs:
            t0 = time.time()
            answer, transcript, stats = agent(catalog, r["request"], a.verbose)
            dt = time.time() - t0
            gold = solve(catalog, r)
            hits = score(answer, stats["proposal"], gold)
            correct += all(hits.values())
            got = ", ".join("%s x%d %s" % (l["part_no"], l["quantity"], l["supplier_id"])
                            for l in (stats["proposal"] or {}).get("lines", [])) or "no proposal"
            print("%-4s %5.1fs %2d turns %2d calls (%d err)  %-10s %-14s %s"
                  % (r["id"], dt, stats["turns"], stats["tool_calls"], stats["tool_errors"],
                     gold["outcome"], stats["ending"],
                     "ok" if all(hits.values()) else "MISS %s  [%s]" % (hits, got)), flush=True)
            out.write(json.dumps({"id": r["id"], "request": r["request"], "answer": answer,
                                  "proposal": stats["proposal"], "gold": gold, "hits": hits,
                                  "stats": stats, "seconds": round(dt, 2),
                                  "transcript": transcript}, ensure_ascii=False) + "\n")
    print("\ncorrect: %d/%d" % (correct, len(reqs)))
    print("transcripts: " + out_path)


if __name__ == "__main__":
    main()

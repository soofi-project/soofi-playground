# Parts-procurement agent: spare parts by a deadline and a budget

A maintenance planner asks for spare parts in plain German. The model
checks stock, compares supplier offers, falls back to a substitute part
when it has to, and ends with a purchase proposal, a pointer to the shelf,
or an explanation of why nothing fits:

```
$ python3 usecases/parts-procurement-agent/run.py -v --ask "Ich brauche bis Freitag \
    6 Rillenkugellager 6205-2RS (BRG-6205) für die Entgratstation. Mehr als 200 € sollte das nicht kosten."
  -> search_parts {"query": "6205-2RS BRG-6205"}
  -> get_stock {"part_no": "BRG-6205"}
  -> get_supplier_offers {"part_no": "BRG-6205"}
  -> create_purchase_proposal {"lines": [{"part_no": "BRG-6205", "supplier_id": "S-EXP", "quantity": 3}], ...}
Nehmen Sie 3 Stück aus dem Lagerort ZL (Zentrallager) und kaufen Sie 3 Stück bei
S-EXP (ExpressTeile24 GmbH) für insgesamt 53,40 €, Lieferung am 2026-11-03. [...]
Das Angebot von S-IND hat eine Mindestbestellmenge von 10 Stück und ist daher für
die benötigte Menge nicht geeignet.
```

(Tool calls and answer verbatim from the first scored run, Soofi-S MLX 6bit-MIX;
tool results omitted.) The model had to see that 5 of the 8 bearings on
hand are reserved, and that the lower unit price comes with an MOQ of 10.

Its sibling `machine-data-agent/` has one generic tool (`run_sql`), so the
model mostly writes code there. This one has six narrow, typed tools, and
it measures something different:
- **tool choice**: which tool to call next;
- **argument fidelity**: part numbers, supplier ids and quantities carried
  from one result into the next call;
- **when not to write**: a purchase is only right for some requests.

## The catalog

`seed_data.py` writes `catalog.json`: the plant of `machine-data-agent/`
(same lines and machine ids), four storage locations, six suppliers, and 46
parts with stock, offers and substitutes. "Today" is fixed at Monday
2026-11-02. Each offer's earliest delivery date is precomputed from its
lead time in working days, so the model never has to count days. The
system prompt spells out this week's and next week's dates, so "bis
Donnerstag" needs no calendar tool either.

Thirteen parts are planted for the requests. The rest is filler drawn from
a fixed seed, so that `search_parts` has something to search through. The
file is byte-identical on every run, and `run.py` seeds it on first use if
it is missing.

## The requests

`data/requests.jsonl` has 8 requests. Each one is built so that exactly one
answer is right:

| id | request | trap | gold |
|---|---|---|---|
| p01 | 4 proximity switches by Wed | offers exist, but stock covers it | no purchase; take from ZL + HL-L3 |
| p02 | 2 seal kits by Thu, 1,500 € | cheapest supplier needs 8 working days | S-HYD, 483.00 (beats S-EXP once shipping counts) |
| p03 | 6 bearings by Fri, 200 € | 8 on hand, 5 of them reserved; lowest unit price has MOQ 10 | 3 from S-EXP, 53.40 |
| p04 | 2 hot-runner thermocouples by Wed, 300 € | original arrives in 12 working days; a type-K substitute is in stock but only "conditional" | drop-in TF-J300B from S-ELK, 136.50 |
| p05 | 3 safety relays by Wednesday next week, 900 € | lowest unit price has MOQ 10, i.e. 920 € | S-IND, 429.00 |
| p06 | 1 servo motor by tomorrow, 2,000 € | fast offer 2,380 €, affordable one arrives 11-10, substitute only conditional | **infeasible**: no proposal, explain |
| p07 | 2 air service units for M-302 by Fri, 600 € | no part number given; the G3/8 unit for other machines is cheaper | WE-G12 from S-PNE, 345.90 |
| p08 | 12 filter cartridges + 3 V-belts by Thu, 500 € total | 4 cartridges in stock; S-HYD's MOQ 12 loses to S-IND for 8 | two lines from S-IND, 277.20 |

The gold is **not stored**. `solve()` in `run.py` computes it from the
catalog, using the same rules the system prompt gives the model.
`run.py --check` prints the result and scores the gold against itself.

## Files

| File | What it is |
|---|---|
| `seed_data.py` | builds `files/usecases/parts-procurement-agent/catalog.json` (gitignored) |
| `data/requests.jsonl` | 8 requests: the German text, the structured need (part, quantity, deadline, budget) that `solve()` reads, and the intent in one line |
| `run.py` | the system prompt, the six tools, the loop, `solve()`, scoring |

## Running

```bash
python3 usecases/parts-procurement-agent/run.py --check             # gold, no model needed
python3 usecases/parts-procurement-agent/run.py                     # score the 8 requests
python3 usecases/parts-procurement-agent/run.py -v --ask "..."      # one request, tool calls on stderr
CATALOG=/path/to/catalog.json python3 usecases/parts-procurement-agent/run.py
```

`MAX_TURNS` (default 12) bounds the loop. The endpoint and model come from
`BASE_URL` / `MODEL`; see [`../llm.py`](../llm.py). Each run writes one
JSONL to `files/usecases/parts-procurement-agent/`, holding the answer, the
final proposal, the gold, the hits and the full transcript per request.

## How it works

| Tool | Kind | Returns |
|---|---|---|
| `search_parts(query, machine_id?)` | read | parts whose number or description matches the most query words |
| `get_part(part_no)` | read | description, unit, machines |
| `get_stock(part_no)` | read | per location `on_hand`, `reserved`, `available`, plus the total |
| `get_supplier_offers(part_no)` | read | unit price, MOQ, shipping per line, lead time, earliest delivery |
| `find_alternatives(part_no)` | read | substitutes, each `drop-in` or `conditional` with a note |
| `create_purchase_proposal(lines, justification)` | **write** | the priced proposal, or an error |

The write tool orders nothing. It validates each line against the catalog
(the part exists, the supplier has an offer for it, the quantity is at
least the MOQ), prices it and records it. Every error goes back to the
model as text: unknown part, a supplier without an offer, a quantity below
the MOQ. The model can then fix the proposal and call the tool again; the
last call counts. The tool does not know the request's deadline or budget,
so checking those stays with the model.

The loop is the one from `machine-data-agent/`: our own, small, and it ends
on the first message without a tool call. It emits the same `request` /
`llm` / `tool` events, so the web UI can show its live trace.

## Scoring

- **purchase**: the final proposal must contain exactly the gold lines,
  i.e. the same part, supplier and quantity per line. The totals follow,
  because the tool computes them.
- **stock**: no proposal, and the answer names at least one storage
  location id that has available stock.
- **infeasible**: no proposal.

The explanation in an infeasible answer is not scored, because judging it
would need a second model.

## Measured

Soofi-S MLX 6bit-MIX, direct to `mlx_lm.server`, M5 Max (2026-11-01), one
run: **8/8**, 3-8 turns and 2-7 tool calls per request, no tool errors,
12-73 s per request. The infeasible request p06 ended without a proposal and
named both offers and the conditional substitute with the reason each one
fails. One run is a wiring check, not a rate; `run_all.sh` is the way to get
one.

Soofi-S bf16 on vLLM v0.26.0, DP=2, called directly, T=0.2, all runs in
parallel (`run_all.sh`, JOBS=512):

- **Three sweeps of 5 runs (2026-11-01): p05 passed 8/15.** The request
  said "nächsten Mittwoch" on a Monday, which can mean the 4th or the 11th;
  5 of the 7 misses took the 4th, where S-EXP is the only offer in time.
  Reworded to "Mittwoch nächster Woche" (2026-11-02).
- **After the rewording, 10 runs: 71/80 with reasoning, p05 10/10.** Left:
  p08 5/10 compares the FP-40 offers for all 12 requested, not the 8
  missing after the 4 in stock: for 12, S-HYD (MOQ 12, 222 €) is cheapest;
  for 8, S-IND (206.10 €) beats S-HYD's forced 12. The answers name the
  stock but do not subtract it (one run takes the 4 from stock and still
  orders 12). p02 7/10 takes S-IND because its
  offer says "Thursday", the Thursday of next week. Both are the traps the
  requests were built with. Without reasoning 34/80.

## Adapting it

- **Your own data:** replace `catalog.json` with an export from the ERP.
  The tools read only the fields shown above. Precompute
  `earliest_delivery` from your own factory calendar rather than letting
  the model count working days.
- **Your own rules:** the decision rules live in the system prompt *and*
  in `solve()`. Change both, or the gold drifts away from what the model
  is told.

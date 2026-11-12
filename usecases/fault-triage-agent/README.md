# Fault triage: from an alarm report to a work order

A technician reports an alarm in plain German. The model looks up the
code, fetches the evidence the manual asks for, decides the cause, checks
the spare part, and then either creates a work order or explains why it
does not:

```
$ python3 usecases/fault-triage-agent/run.py -v \
    --ask "M-203 steht schon wieder, Alarm E-417. Kannst du dir das anschauen?"
  -> lookup_error_code {"code": "E-417"}
  -> get_sensor_trend {"machine_id": "M-203", "signal": "hot_runner_z3_temp", ...}
  -> get_maintenance_log {"machine_id": "M-203"}
  -> get_machine {"machine_id": "M-203"}
  -> get_spare_part_stock {"part_no": "HB-250-Z3"}
  -> create_work_order {"machine_id": "M-203", "priority": "high",
                        "cause_code": "HEATER_DEFECT", "parts": ["HB-250-Z3"], ...}
```

(Tool sequence of c01, arguments shortened; `get_machine` exists since
2026-11-02, see "Measured".)

`machine-data-agent/` exercises tool calling through one generic tool:
the model writes SQL. This case covers the other common shape: **seven narrow,
typed tools, one of which writes.** It tests things the SQL case does not:

- **Tool selection.** Which tools are needed depends on the error code. The
  manual entry says what to check.
- **Argument fidelity.** Machine ids, signal names, date ranges, enum
  priorities and part numbers have to be carried over exactly from earlier
  results. The 150 t and 250 t machines need different heater bands; the
  E-417 manual entry says to look the size up with `get_machine`.
- **Recovery.** An unknown signal, part, machine or code comes back as an
  `ERROR:` text, together with what *does* exist where that helps.
- **Acting, and deliberately not acting.** Three of the eight cases are
  correct only if **no** work order is created: a one-off alarm, a part
  that is out of stock (even though the report explicitly asks for a work
  order), and an error code the manual does not know.

## The data

`seed_db.py` writes a synthetic maintenance database for the same plant
as `machine-data-agent/` (three lines, eleven machines). It covers
2026-10-16 00:00 to 2026-10-23 10:00, which is "now" for the agent, and
holds an alarm log, a six-entry error-code manual, hourly sensor readings,
a spare-parts store and a maintenance log. A fixed seed makes it
byte-identical on every run. One story is planted per case, on top of noise
(door-open and lubrication alarms on random machines).

The manual entries contain the decision rules, for example "SEAL_LEAK:
daily average pressure falls day by day, oil_temp stays below 55 °C". So
every case has exactly one correct outcome. The model cannot reach it from
the report alone, though. It has to fetch and read the evidence.

## Files

| File | What it is |
|---|---|
| `seed_db.py` | builds `files/usecases/fault-triage-agent/maintenance.sqlite` (gitignored) |
| `data/cases.jsonl` | 8 reports with the gold work order (or `null`) and a one-line `intent` |
| `run.py` | the system prompt, the seven tools, the loop, scoring |

## The cases

| id | report | correct outcome |
|---|---|---|
| c01 | M-203, E-417, stopped | `HEATER_DEFECT`, high, `HB-250-Z3` |
| c02 | M-102, E-221, still running | `SEAL_LEAK`, medium, `DS-HP250` |
| c03 | M-101, E-221, stopped, "create a work order" | **none**: `PUMP_WORN`, but `HP-PUMP-250` has qty 0; the answer must name it |
| c04 | M-104, E-330, stopped | `BRUSH_CLOGGED`, high, `BR-ENT-200` |
| c05 | M-201, E-417, heater band replaced this week | `THERMOCOUPLE_DEFECT`, medium, `TC-J-06` (not the heater band again) |
| c06 | M-301, E-105, "do we need a work order?" | **none**: one occurrence in 7 days |
| c07 | M-302, E-105, recurring | `SENSOR_DIRTY`, low (from the manual), no parts |
| c08 | M-303, E-999 | **none**: the code is not in the manual |

## Running

```bash
python3 usecases/fault-triage-agent/run.py                   # score the 8 cases (seeds the db if missing)
python3 usecases/fault-triage-agent/run.py -v --ask "..."    # one report, tool calls on stderr
python3 usecases/fault-triage-agent/seed_db.py               # re-seed explicitly
TRIAGE_DB=/path/to/maintenance.sqlite python3 usecases/fault-triage-agent/run.py
```

The endpoint and model come from `BASE_URL` / `MODEL`; see
[`../llm.py`](../llm.py). `MAX_TURNS` (default 12) bounds the loop. The
database variable is `TRIAGE_DB`, not `DB`, because `run_all.sh` sets `DB`
to machine-data-agent's database. Each run writes one JSONL to
`files/usecases/fault-triage-agent/`, holding the answer, the work orders,
the hits, the stats and the full transcript for each case.

## How it works

The loop is the same as in `machine-data-agent/`: our own small loop,
which ends on the first message without a tool call. Six tools read from a
connection opened with `mode=ro`. `create_work_order` validates its
arguments and records the order in the run. Nothing is written anywhere
else, so the case can be run against nothing but the seeded file. In a real
deployment this is the one call to put behind a confirmation step or the
CMMS's own approval.

The system prompt gives the procedure in five steps (code, evidence,
cause, stock, work order) and the priority rule. Everything specific to a
machine or code is in the manual entries, which the model reads through the
tool, as it would with a real manual.

## Scoring

All fields are scored by exact comparison; no second model is needed:

- `outcome`: exactly one work order if the gold has one, none if the gold
  is `null`.
- `machine_id`, `priority`, `cause_code`, `parts`: compared against the
  gold work order. Parts are compared as a set; case, blanks and hyphens are
  ignored.
- `mentions`: each listed string must appear in the answer. c03 uses this,
  so "no work order" is not enough there. The answer must name the missing
  pump.

A case passes only if all of its fields hit.

## Measured

Soofi-S MLX 6bit-MIX, M5 Max, direct to the local MLX server, **one run**
(2026-11-01):

- **8/8**, every field correct. 1 to 5 tool calls per case, 11 to 62 s per
  case, 6 min in total.
- The only tool error was the intended one (c08, `E-999` not in the
  manual), and the model stopped right there and handed the case over.
- c03 created no work order despite the explicit request, and named
  `HP-PUMP-250` with stock 0. It did not say *who* takes over (step 4 asks
  for the maintenance planner); that part is not scored.
- c05 picked the thermocouple, not a second heater band, after reading the
  maintenance log.
- The model never called `get_alarm_history` for the sensor-based cases.
  That is correct: those manual entries do not ask for it.

One run on eight cases is a smoke test, not a rate.

Soofi-S bf16 on vLLM v0.26.0, DP=2, called directly, T=0.2, all runs in
parallel (`run_all.sh`, JOBS=512):

- **Three sweeps of 5 runs (2026-11-01): c01 passed 10/15**, the only
  recurring miss. Every run diagnosed `HEATER_DEFECT` with priority high,
  but 5 ordered `HB-150-Z3`: no tool returned the machine's clamping force,
  so the heater band was a guess.
- **`get_machine` added (2026-11-02)**, and the E-417 manual entry tells
  the model to call it. 10 runs: **80/80 with reasoning, c01 10/10**; the
  10 tool errors are c08's intended unknown code. Without reasoning 44/80
  (c01 6/10, c04 1/10, c05 1/10, c07 0/10).

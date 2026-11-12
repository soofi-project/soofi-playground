# Maintenance reports → structured records

Shift logs and maintenance notes are written quickly, in shorthand, by people
with a machine to fix. That makes them the most honest record of what
breaks in a plant, and the hardest one to analyse. This use case turns each
free-text entry into a validated JSON record that a CMMS, a MES or a
spreadsheet can take (verbatim model output, Soofi-S MLX 6bit-MIX):

```
Spätschicht 14.10. – Presse HP-3 (Anl. 4711) steht seit 15:20, Hydraulikdruck
fällt unter 180 bar ab. Leckage am Zylinder links unten, Dichtung getauscht,
Öl nachgefüllt (ca. 8 l HLP46). Läuft wieder ab 16:35. Dichtungssatz
nachbestellen, nur noch 1 auf Lager.
```

```json
{"asset_id": "4711", "asset_description": "Presse HP-3",
 "symptom": "Hydraulikdruck fällt unter 180 bar ab, Leckage am Zylinder links unten",
 "suspected_cause": null,
 "actions_taken": ["Dichtung getauscht", "Öl nachgefüllt (ca. 8 l HLP46)"],
 "downtime_min": 75, "category": "hydraulic", "severity": "high",
 "followup_required": true, "followup": "Dichtungssatz nachbestellen",
 "spare_parts": ["Dichtungssatz"]}
```

Note what the model has to do beyond copying: compute 75 minutes from two
clock times, choose the equipment number over the machine name, and notice
that "nur noch 1 auf Lager" means open follow-up work.

## Files

| File | What it is |
|---|---|
| `prompt.md` | the system prompt: extraction rules, the category catalogue, one worked example |
| `schema.json` | the record's JSON Schema, used for validation and, with `STRICT=1`, for constrained decoding |
| `data/reports.jsonl` | 12 synthetic German entries with gold values |
| `run.py` | extraction, validation, one retry, scoring |

## Running

```bash
python3 usecases/maintenance-reports/run.py                  # score the 12 entries
python3 usecases/maintenance-reports/run.py --text "..."     # one entry, prints the record
python3 usecases/maintenance-reports/run.py --data mine.jsonl
THINKING=0 python3 usecases/maintenance-reports/run.py       # no reasoning: ~20x faster, less accurate
STRICT=1 python3 usecases/maintenance-reports/run.py         # schema as response_format (vLLM)
```

The endpoint and model come from `BASE_URL` / `MODEL`; see
[`../llm.py`](../llm.py). Each run writes one JSONL to
`files/usecases/maintenance-reports/`, holding the record, any validation
errors and the per-field hits for each entry.

## How it works

One request per entry, with no tools. The output is parsed, with or without
a ```json fence, and validated against `schema.json`: required fields,
types, enums. If validation fails, the model gets the error list back and
one more try. An entry still invalid after that is reported, not repaired.

`STRICT=1` sends the schema as `response_format` instead, which vLLM
enforces during decoding. It is off by default because not every server
supports it, and because validate-and-retry already reached zero invalid
records in the runs so far.

## Scoring

Four fields are scored: `asset_id`, `category`, `downtime_min` and
`followup_required`. Symptom and cause are free text, and judging them
automatically would need a second model. Each gold value is a **list of
accepted answers**, because some entries are genuinely ambiguous: a dirty
light-curtain receiver is `safety` or `sensor`, a motor with rough bearings
that tripped its breaker is `mechanical` or `electrical`. A real deployment
should settle such cases in the category catalogue, not leave them to the
model.

## Adapting it

- **Your own entries:** one JSON object per line with a `"text"` field.
  `"gold"` is optional; entries without it are extracted but not scored.
- **Your own catalogue:** change the `category` enum in `schema.json` and
  its description in `prompt.md` together. Swap the worked example for one
  of your own entries. It does more for the output than any rule.
- **More fields** (shift, reporter, cost centre): add them to both files.
  `run.py` validates whatever the schema says.

## Measured

Soofi-S MLX 6bit-MIX, M5 Max, one or two runs each (2026-11-01):

| | entries right (all four fields) | time per entry |
|---|---|---|
| reasoning on | 12/12 | ~24 s, ~3k tokens |
| `THINKING=0` | 9-10/12 | ~1.3 s, ~750 tokens |

Without reasoning, IDs, minutes and follow-up flags stay right, but
categories slip: coolant was filed as `hydraulic`, a light curtain as
`electrical`. A sensible split for volume: extract without reasoning, and
re-run only the category with reasoning on, or have a person check it.
Twelve entries make a smoke test, not an error rate. Use
[`../run_all.sh`](../run_all.sh) for repetitions.

Serve bf16 or `6bit-MIX` for German text. 4-bit builds lose noticeably more
on German than on English (see the main README's German perplexity sweep).

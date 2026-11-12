# Process planning: order → process plan → BPMN

A planner states a production goal in plain German. The model turns it into
an executable process plan that uses only what the plant can do: its
capability catalog. A deterministic checker validates the plan, sends every
finding back to the model for another attempt, and compiles a clean plan
to BPMN 2.0, which opens in the Camunda Modeler or bpmn-js.

This is the job of an LLM planning agent in front of a process engine. The
model writes the plan, the code checks it. Nobody had measured how well
Soofi-S does that job. This use case measures it.

Goal p04 and the plan Soofi-S produced for it on the first attempt
(verbatim model output, Soofi-S MLX 6bit-MIX, reasoning on; the JSON is
reformatted onto one line per step, the content is unchanged):

```
Vor der Montage eines Ventilblocks VB-40 den Lagerbestand an Dichtringen
prüfen. Sind weniger als 2 da, 50 Stück nachbestellen und den Wareneingang
von einem Mitarbeiter bestätigen lassen. Dann den Ventilblock in Zelle M2
montieren.
```

```json
{"id": "vb40_plan", "name": "Ventilblock VB-40 Montage mit Dichtring-Prüfung", "root": {"kind": "sequence", "steps": [
  {"kind": "task", "name": "Dichtring Lagerbestand prüfen", "capability": "lager_bestand_pruefen", "inputs": {"material": "Dichtring"}, "outputs": ["bestand"]},
  {"kind": "choice", "cases": [{"condition": "${bestand < 2}", "step": {"kind": "sequence", "steps": [
      {"kind": "task", "name": "50 Dichtringe nachbestellen", "capability": "material_bestellen", "inputs": {"material": "Dichtring", "menge": 50}, "outputs": ["bestellnummer"]},
      {"kind": "user_task", "name": "Wareneingang Dichtringe bestätigen lassen"}]}}],
   "default": {"kind": "sequence", "steps": [{"kind": "user_task", "name": "Bestand ausreichend, keine Nachbestellung"}]}},
  {"kind": "task", "name": "Grundkörper nach M2", "capability": "amr_transport", "inputs": {"material": "Grundkörper", "menge": 1, "ziel": "M2"}, "outputs": []},
  {"kind": "task", "name": "Grundkörper montieren", "capability": "roboter_montage", "inputs": {"bauteil": "Grundkörper", "menge": 1, "zelle": "M2"}, "outputs": []},
  {"kind": "task", "name": "Dichtring nach M2", "capability": "amr_transport", "inputs": {"material": "Dichtring", "menge": 2, "ziel": "M2"}, "outputs": []},
  {"kind": "task", "name": "Dichtringe montieren", "capability": "roboter_montage", "inputs": {"bauteil": "Dichtring", "menge": 2, "zelle": "M2"}, "outputs": []},
  {"kind": "task", "name": "Ventileinsatz nach M2", "capability": "amr_transport", "inputs": {"material": "Ventileinsatz", "menge": 2, "ziel": "M2"}, "outputs": []},
  {"kind": "task", "name": "Ventileinsätze montieren", "capability": "roboter_montage", "inputs": {"bauteil": "Ventileinsatz", "menge": 2, "zelle": "M2"}, "outputs": []},
  {"kind": "task", "name": "Abdeckkappe nach M2", "capability": "amr_transport", "inputs": {"material": "Abdeckkappe", "menge": 1, "ziel": "M2"}, "outputs": []},
  {"kind": "task", "name": "Abdeckkappe montieren", "capability": "roboter_montage", "inputs": {"bauteil": "Abdeckkappe", "menge": 1, "zelle": "M2"}, "outputs": []}]}}
```

The goal did not spell most of this out. The model took the part
quantities from the parts list, brought each part to M2 before it is
assembled, and followed the assembly order. It also set the condition on
the variable `bestand`, which the stock check produced one step earlier.
The checker found nothing to report.

## Files

| File | What it is |
|---|---|
| `data/scenario.json` | a synthetic plant: 7 stations, a catalog of 9 capabilities, 3 products with parts lists and assembly orders |
| `data/tasks.jsonl` | 8 German production goals, each with machine-checkable expectations |
| `prompt.md` | the system prompt: plan format, rules, one worked example (a product that is not in the scenario). The plant and the catalog are inserted at `{{PLANT}}` and `{{CATALOG}}` |
| `run.py` | prompt assembly, the check-and-retry loop, the domain checks, scoring |

The IR, `check_ir`, `check_graph`, `compile_ir`, `to_bpmn_xml` and
`diagram` live in the shared [`../process_ir.py`](../process_ir.py).

## Running

```bash
python3 usecases/process-planning/run.py                    # score the 8 goals
python3 usecases/process-planning/run.py --ids p03,p08 -v   # a subset, findings of every attempt on stderr
python3 usecases/process-planning/run.py --product SG-200 \
    --goal "Zwei SG-200 in M1 montieren, testen und verpacken." --units 2 --bpmn sg200.bpmn
THINKING=0 python3 usecases/process-planning/run.py         # no reasoning
MAX_ATTEMPTS=1 python3 usecases/process-planning/run.py     # no feedback loop
```

The endpoint and the model come from `BASE_URL` / `MODEL`, see
[`../llm.py`](../llm.py). `MAX_TOKENS` defaults to 16384 here, not to 4096,
because reasoning plus a plan of 20 to 40 steps does not fit in 4096 (p08
used 17k tokens in total). Each run writes one JSONL file to
`files/usecases/process-planning/`. A row holds the goal, the final IR,
the findings of every attempt, the BPMN XML and the drawing data for the
web UI.

`--units` only affects the quantity check (D201): it tells the checker how
many units the goal asks for. In the bundled goals that number comes from
`expect.units`.

## How it works

1. **Prompt.** The system prompt holds the plant, the catalog as one line
   per capability (`amr_transport(material* [Bauteil], menge*, ziel*
   {M1|M2|HA}) -> none`, plus its description), the IR format, ten rules and
   one example. The user message holds the product (parts list, assembly
   order, test program) and the goal.
2. **Check.** The answer is parsed, then three checkers run on it:
   - `check_ir(ir, catalog)` reports I-codes: shape, unknown capability,
     missing or extra inputs, and variables used before any task sets them.
     That last check also covers the rule that a quality decision must come
     after its test.
   - `check_graph(compile_ir(ir))` reports S-codes, the BPMN structure.
   - `domain_checks` in `run.py` reports D-codes, this plant's rules:

   | code | finding |
   |---|---|
   | D201 | a part is not assembled, or in too small a quantity (parts list × units; assemblies inside a choice do not count) |
   | D202 | assembly order violated: in the same cell, B is not preceded by enough A. Counted per unit, so two units built one after the other in one cell are checked unit by unit, and A running in a parallel branch next to B is reported as such |
   | D203 | a part is assembled in a cell, but no transport of that part to that cell happens before it |
   | D204 | less of a part transported to a cell than is assembled there |
   | D205 | an input value outside the catalog's allowed values (e.g. `zelle: "M3"`) |
   | D206 | a material input names a part that is not in the parts list |
   | D207 | the test bench runs another product's test program |
   | D208 | the plan tests, but an assembly is not followed by any test |

   "Before" means the `->` relation of `process_ir.relations`: always
   earlier on every path. A task in a parallel branch is concurrent (`||`),
   not before.
3. **Retry.** If there is any finding, the model's answer and a list of the
   findings (code, task name, message) are appended to the conversation,
   and the model is asked for the complete corrected plan. This repeats up
   to `MAX_ATTEMPTS` times (default 3).
4. **Compile.** The last plan is compiled to BPMN XML, with service tasks as
   Camunda external tasks whose topic is the capability.

For the web UI, `plan(goal, product, emit=...)` reports every step as it
happens: `request`, `llm` and `validation` per attempt, and `result` once at
the end.

## Scoring

Each goal in `tasks.jsonl` carries an `expect` object. All keys are
optional:

| key | holds when |
|---|---|
| `units` | (not a check) the number of units, used by D201 |
| `capabilities` / `absent` | these capabilities appear / do not appear |
| `cells` | `roboter_montage` uses all of these cells |
| `parallel`, `choice` | the plan has / has no parallel block or choice |
| `choice_on` | each of these variables appears in some choice condition |
| `in_choice` | each of these capabilities appears inside some choice |
| `user_task`, `user_task_in_choice` | a user task exists, or exists inside a choice |
| `before` | `[A, B]`: every B task has an A task before it (`->`) |
| `refs` | `[cap, param, var]`: every `cap` task's `param` reads `${var}` |

A goal **passes** when all three `hits` are true:

- `valid_final`: the final plan parses, compiles, and has no I or S findings.
- `domain_ok`: no D findings.
- `expectations_met`: every expectation holds. The row also lists them one
  by one.

`valid_first_attempt` (no findings on the first attempt) and `attempts` are
reported next to `hits`, not in it. A plan that the feedback loop repaired
still counts as a pass, and these two fields show whether repair was
needed.

The goals cover: plain assembly (p01), test with a rework branch (p02),
two units in parallel in two cells with packing and shipping (p03), a stock
check with a reorder path (p04), testing with conditional laser marking
(p05), a step no capability offers, painting, which must become a user task
(p06), two quality gates (p07), and a combination of stock check, parallel
build, tests and shipping (p08).

## Adapting it

- **Your plant:** edit `scenario.json`. A capability needs a `description`
  (the model reads it), `inputs` with `required`, optionally `values` (an
  enum, checked by D205) and `material: true` (checked by D206), and the
  `outputs` it sets. The domain checks look for three capabilities by name,
  `roboter_montage`, `amr_transport` and `pruefstand_funktionstest` (the
  constants `ASSEMBLY`, `TRANSPORT` and `TEST` in `run.py`). Rename those if
  your catalog differs.
- **Your rules:** add a check to `domain_checks` with its own D-code, and
  add the rule to `prompt.md`. The model only learns a rule through the
  prompt or through a finding.
- **The example in `prompt.md`** shapes the output more than any rule. Keep
  it a product the goals do not use, or the measurement turns into a copy
  test.

## Known limits

- **"Otherwise do nothing" is an empty default.** Since 2026-11-01
  `process_ir.check_ir` accepts `{"kind": "sequence", "steps": []}` as a
  choice's default and compiles it to a default flow straight to the join.
  Before that, rule 7 of the prompt asked for a filler user task such as
  "Bestand ausreichend, keine Aktion", which in a real engine waits for a
  person to click it. Every choice still needs a default: I124 for one case,
  I125 for several, consistent with `check_graph`'s S051.
- **The checker knows parts, cells and order, not intent.** In p08 the
  model built both units in parallel, and then ran two tests one after the
  other, "Gerät 1" and "Gerät 2". Neither test is tied to a cell. The plan
  is valid and plausible, but no check here could tell which unit failed.
- **Tasks are matched by capability, part name and cell**, case-insensitive
  and exact otherwise. "Dichtringe" would not count as "Dichtring", and the
  prompt asks for the names from the parts list.

## Measured

Soofi-S MLX 6bit-MIX on `mlx_lm.server` (M5 Max), 2026-11-01. The full set
of 8 goals was run once in each mode by `run_all.sh`. One run per mode is a smoke
test, not a rate:

| | valid on 1st attempt | valid at the end | domain ok | expectations met | **pass** | s/goal | tokens/goal |
|---|---|---|---|---|---|---|---|
| reasoning on | 8/8 | 8/8 | 8/8 | 7/8 | **7/8** | 38-137 | 6-16k |
| `THINKING=0` | 1/8 | 1/8 | 2/8 | 2/8 | **1/8** | 10-50 | 3-18k |

**With reasoning, every plan was valid and correct on the first attempt**,
including p08: stock check with a reorder branch, two units in parallel in
M1 and M2 with a transport before every assembly, tests, packing for two,
and shipping. So the feedback loop was never needed, and whether findings
repair a broken plan remains untested in this mode.

**The one miss with reasoning was a data-flow error that no structural check
can see.** p08's shipping step has the input
`"packstueck": "packstueck_id"`, the literal *name* of the variable, where
`"${packstueck_id}"` was required. A real engine would ship a parcel called
"packstueck_id". Only the `refs` expectation catches it. A check that
inputs naming another task's output must use `${...}` would turn this into
a finding the loop could fix.

**Without reasoning, the model mostly fails on syntax, not on planning.**
Six of eight goals never produced parseable JSON in three attempts (P001).
The error is always near the end of a nested choice, one closing bracket
too many or too few. In the development runs this happened at the same
spot in all 9 attempts on p05, even after the feedback quoted the text
around the error and counted the open brackets. p04 failed differently:
the model applied the "empty default" rule to a *case*, an empty sequence
where a step belonged (I120). Worth trying for this mode: constrained
decoding (`response_format` with the JSON schema on vLLM), the bracket
repair `text-to-process/` uses, or a flatter output format that the code
nests.

From the development runs, still relevant:

- **Without an explicit rule, the model added unrequested steps.** Before
  prompt rule 9 ("plan exactly what the goal asks for, do not invent
  values"), p01, "Montiere ein SG-200 in M1", came back structurally
  perfect but added a camera check, a function test, laser marking with an
  invented serial number, packing, and shipping to an invented customer.
  The worked example primed it. The checker cannot see this kind of error,
  which is what the `absent` expectations on p01 and p06 are for. With the
  rule in place it did not happen again with reasoning on. Without
  reasoning, the model still ignored the rule.
- **The parts list's rendering leaks into names.** Rendered as
  "Gehäuseunterteil 1", the model used "Gehäuseunterteil 1" as the part
  name. It is now rendered as "1 x Gehäuseunterteil".
- **With reasoning, plans cost 6,000-17,000 tokens.** llm.py's default
  `MAX_TOKENS` of 4096 cut every attempt off, which is why this use case
  defaults to 16384.

Next steps: repeated runs (`RUNS=5 CASES=process-planning
../run_all.sh`), the `${...}` reference check above, and goals that are
designed to fail on the first attempt, so the feedback loop is actually
exercised.

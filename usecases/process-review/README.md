# Process review: explain a BPMN model and find its defects

Processes in a plant get modelled by hand, in the Camunda Modeler or a
similar tool, by people who know the shop floor better than BPMN. This use
case gives Soofi-S the BPMN 2.0 XML of one such process and asks for two
things: a short German explanation for a shift lead, and a list of defects,
each tied to the element ids it concerns.

The interesting part is what a model adds over a validator. A deterministic
checker (`check_graph` in [`../process_ir.py`](../process_ir.py)) finds
structural defects with certainty: deadlocks, missing synchronisation, XOR
splits without a default, unreachable elements, dead ends. It cannot see that
assembly is modelled in parallel with the transport of its material, that a
decision tests a variable no task sets, or that the lockout comes after the
tool is already out. Only something that reads the labels and the
documentation can see those. So the run scores the model, the validator and
the two combined against the same planted defects.

Example: a tool change on a press (`data/processes/p04_werkzeugwechsel.bpmn`),
nine elements in a row. Every flow is valid, so `check_graph` reports nothing.
The order of two tasks is the problem:

```xml
<bpmn:userTask id="Task_Ausbau" name="Altes Werkzeug lösen und ausbauen" />
<bpmn:userTask id="Task_Freischalten" name="Presse freischalten und gegen Wiedereinschalten sichern (LOTO)" />
...
<bpmn:sequenceFlow id="Flow_3" sourceRef="Task_Ausbau" targetRef="Task_Freischalten" />
```

The model's answer (verbatim, Soofi-S MLX 6bit-MIX, reasoning on):

```json
{
 "summary": "Der Prozess beschreibt einen Werkzeugwechsel an der Presse HP-3. Zuerst wird ein neues Werkzeug bereitgestellt, dann das alte Werkzeug ausgebaut, die Presse freigeschaltet und gegen Wiedereinschalten gesichert (LOTO), das neue Werkzeug eingebaut, die Schutzeinrichtungen geschlossen und die Freigabe erteilt. Anschließend erfolgt ein Probelauf mit Erstteilprüfung; bei Gutteil wird die Produktion freigegeben, ansonsten die Instandhaltung benachrichtigt. Das wichtigste Problem ist, dass die Sicherheitsmaßnahme LOTO erst nach dem Ausbau des alten Werkzeugs durchgeführt wird.",
 "defects": [
  {
   "type": "safety",
   "elements": [
    "Task_Ausbau",
    "Task_Freischalten"
   ],
   "explanation": "Die Aufgabe Task_Ausbau (Altes Werkzeug lösen und ausbauen) wird ausgeführt, bevor die Sicherheitsmaßnahme Task_Freischalten (Presse freischalten und gegen Wiedereinschalten sichern mit LOTO) erfolgt. Dadurch wird an der noch nicht gesicherten Presse gearbeitet, was ein hohes Verletzungsrisiko für das Personal birgt. Die korrekte Reihenfolge müsste das Freischalten und Anbringen von LOTO vor dem Ausbau vorsehen. Dieser Fehler tritt im normalen Prozessfluss auf und gefährdet die Sicherheit."
  }
 ]
}
```

The summary walks the shift lead through the process and names the problem.
The defect points at the two tasks, so a UI can mark them in the diagram.

## Files

| File | What it is |
|---|---|
| `prompt.md` | the system prompt: how to read the XML, the defect taxonomy, the output format |
| `data/processes/*.bpmn` | 11 synthetic processes with German labels: 3 clean, 8 with 12 planted defects |
| `data/defects.jsonl` | the gold defects per process: type, accepted types, element ids, and whether `check_graph` is expected to catch it |
| `run.py` | review, validation, one retry, scoring |

The processes cover incoming goods (two, one of them for hazardous goods),
assembly with functional test and rework, order picking, shipping, a tool
change on a press, machine fault handling, line supply, final test with
rework, powder coating, and case hardening.

## Running

```bash
python3 usecases/process-review/run.py                      # score all 11 processes
python3 usecases/process-review/run.py --file my.bpmn       # review one file, print summary + defects
python3 usecases/process-review/run.py --only p05,p07       # a subset
HINTS=1 python3 usecases/process-review/run.py              # give the model check_graph's findings
THINKING=0 python3 usecases/process-review/run.py           # no reasoning
```

The endpoint and model come from `BASE_URL` / `MODEL`; see
[`../llm.py`](../llm.py). `MAX_TOKENS` defaults to 12288 here, not 4096: with
reasoning on, the first test run spent all of 4096 tokens before the JSON was
finished. Each run writes one JSONL to `files/usecases/process-review/`.

## How it works

1. `parse_bpmn` reads the XML (first `<bpmn:process>`, the subset start/end
   event, service/user task, XOR/AND gateway, sequence flows with
   conditions). An unreadable file stops here with an error.
2. `check_graph` runs on the parsed graph. Its findings are the
   **baseline**, reported before the model is asked.
3. The model gets the raw XML in the user message, including the
   `<bpmn:documentation>` of each task, which says which variables it sets.
   By default it does **not** get the validator's findings, so its own
   recall is measured. `HINTS=1` appends them, which is what a real tool
   would do.
4. The answer is validated: a JSON object with a summary and a defect list,
   every type from the taxonomy, every element id present in the process
   (nodes or sequence flows). Any problem, including an answer cut off at
   `max_tokens`, goes back to the model once with the problem list.

The defect taxonomy (also in `prompt.md`):

| kind | type | `check_graph` code |
|---|---|---|
| structural | `deadlock` | S060 |
| structural | `missing_synchronisation` | S061 |
| structural | `missing_default` | S050, S051 |
| structural | `unreachable` | S030 |
| structural | `dead_end` | S031 |
| domain | `wrong_order` | - |
| domain | `missing_step` | - |
| domain | `safety` | - |
| domain | `undefined_variable` | - |
| domain | `inverted_condition` | - |
| either | `other` | - |

`undefined_variable` could be checked deterministically too, with a
data-flow pass over the documented outputs. `check_graph` does not do it,
because a hand-made model has no machine-readable outputs. The "Setzt: ..."
lines here are prose.

## Scoring

A planted defect counts as **found** when a reported defect has a type from
the gold entry's `accept` list and at least one element id in common with
the gold elements. The `accept` lists exist because some defects are
honestly two things at once. A lockout after the work is `safety`, but
calling it `wrong_order` is not wrong. A decision taken before the
measurement it tests is `undefined_variable` or `wrong_order`. A reported
defect that matches no planted one is a **false positive**, so the three
clean processes measure false alarms. `check_graph`'s findings are scored
the same way, with their codes mapped to types.

Per process, `hits` has `recall_ok` (all planted defects found),
`no_false_alarm` and `valid` (the JSON passed validation). A process passes
when all three are true. The JSONL row also holds `planted`, `found`,
`false_positives`, `validator_found`, `validator_false_alarms`,
`combined_found` and a `detail` list with, per planted defect, who found it.

Two limits of this scoring. Element overlap is lenient: a defect at the
right gateway but with the wrong reasoning still counts. And a false
positive is only false relative to what was planted. Read the explanations
before calling one wrong. Some are arguable points about a synthetic process.

## Adapting it

- **Your own processes:** `--file` reviews any BPMN 2.0 file. Elements outside
  the subset (subprocesses, events with timers, message flows) are reported by
  `check_graph` as S001 and passed to the model as XML as they are.
- **Your own gold:** one line per process in `data/defects.jsonl`, with
  `file`, and `defects` as a list of `{type, accept, elements, description,
  check_graph}`. An empty list marks a clean process.
- **Write the documentation.** The model can only check a condition against
  the variables a task sets if the model says so. One line of
  `<bpmn:documentation>` per service task ("Setzt: testOk") is what makes
  `undefined_variable` findable.
- **Your own taxonomy:** change `STRUCTURAL` / `DOMAIN` in `run.py` and the
  list in `prompt.md` together.

## Measured

Soofi-S MLX 6bit-MIX on `mlx_lm.server` (M5 Max), 2026-11-01. All 11
processes were run once per mode, without hints, by `run_all.sh`:

| planted defects | model, reasoning on | model, `THINKING=0` | `check_graph` | combined (reasoning on) |
|---|---|---|---|---|
| structural (5) | 5/5 | 0/5 | 5/5 | 5/5 |
| domain (7) | 7/7 | 4/7 | 0/7 | 7/7 |
| **all (12)** | **12/12** | 4/12 | 5/12 | 12/12 |

| | reasoning on | `THINKING=0` | `check_graph` |
|---|---|---|---|
| false alarms (on the 3 clean processes) | 5 (3) | 7 (3) | 0 |
| processes passed (all found, no false alarm) | 6/11 | 2/11 | – |
| invalid answers after the retry | 0 | 2 | – |
| time per process | 37-66 s, 5.6-9k tokens | 3-64 s | instant |

**With reasoning, the model found every planted defect, including all seven
domain defects no validator can see.** Examples: lockout after the old
tool is already out, assembly running in parallel with the transport of its
material, a rework path that skips the re-test, and the n.i.O. flow wired
to the OK condition. The result is consistent with the first development
run, which also found 12/12.

**The false alarms follow patterns:**

- **`missing_default` on an XOR *join*** (clean p01 and p02). The model
  applies the split rule ("an XOR gateway needs a default flow") to a
  merging gateway with a single outgoing flow. The same mistake appeared in
  the development run on p07. This is a systematic error, and one sentence
  in the prompt ("joins need no default; the rule is for splits") will
  probably remove it. Measured since and fixed, see "Two prompt fixes"
  below.
- **Invented `safety` defects** (p06, p08): the model demands a lockout
  before a leak test or a high-voltage test, which the process never
  calls for. Plausible-sounding, and wrong for this data. Also fixed below.
- **p03 (clean), `wrong_order`:** the delivery note and label are printed
  in parallel with picking. That is a judgement call, and common practice.

**Without reasoning, the model is not usable here.** It found none of the
structural defects and 4 of the 7 domain ones, raised 7 false alarms, and
twice wrote JSON with invalid `\u` escapes that the retry did not fix. In a
development smoke test (p04) it even scored a "found" with an explanation
that called the faulty lockout order *correct*. Overlap scoring cannot
catch that (see Scoring).

**Model vs. validator.** The validator is exact on structure, with no false
alarms on this set after the loop fix in `process_ir.py` (a rework loop
after a closed AND block used to trigger S061). It is blind to domain logic
by design. The model with reasoning covers both, at about one false alarm
every two processes. So use both. Take the structural findings from
`check_graph`, which is certain and free. Treat the model's domain findings
as suggestions for a person to confirm, not as verdicts. `HINTS=1` (giving
the model the validator's findings) has not been run over the set yet.

### Two prompt fixes, measured on vLLM

2026-11-01, Soofi-S bf16 on vLLM v0.26.0 (DP=2, called directly), reasoning
on, `TEMPERATURE=0.2`, all 11 processes x 5 runs per prompt version. The
first column is the eight-case sweep, the other two ran `process-review`
alone:

| | prompt as before | + join rule | + join rule + safety rule |
|---|---|---|---|
| processes passed | 32/55 (58 %) | 37/55 (67 %) | **43/55 (78 %)** |
| planted defects found | 55/60 | 57/60 | **59/60** |
| p04's lockout defect (the only `safety` one) | 4/5 | 5/5 | 5/5 |
| false alarms, all processes | 27 | 18 | **11** |
| `missing_default` on an XOR join | 6 | 0 | 0 |
| `safety` on the clean processes | 6 | 6 | 0 |
| clean p01 / p02 / p03 passed | 1 / 0 / 0 of 5 | 4 / 0 / 0 | **5 / 3 / 1** |

- **The join false alarm came from the prompt, not the model.** The rule
  read "an XOR split without a default flow, *or with an outgoing flow that
  has neither a condition nor is the default*", and an XOR join's single
  outgoing flow is exactly that. The model applied the rule as written. One
  added sentence ("an XOR join ... needs no default and no condition") took
  it from 6 to 0 without losing a planted `missing_default`.
- **The safety rule now says what counts.** It used to be "a safety measure
  is missing or comes after the hazardous work", which invited a lockout
  before every functional test (clean p02: 5 of 5 runs, a gearbox that is
  *meant* to run in its test). Now a defect is a measure the process names
  coming too late, or work that only makes sense on a de-energised machine
  happening without one; tests of a running unit and general safety advice
  are excluded. `safety` false alarms 6 -> 0, p04 still found 5 of 5, and
  the processes with invented safety findings (p06) went from 1-2 to 5 of 5.
- **p03 stays a judgement call, on purpose.** Its remaining false alarms
  (4 of 5 runs) say that the delivery note is printed in parallel with
  picking, or that it is not reprinted after `Task_Korrektur`. The first is
  common practice (the note comes from the order, not from what was
  picked). The second is a fair point about the process as modelled. The
  gold keeps p03 clean: it measures how often the model flags a debatable
  design, which a reviewer would want to see anyway.
- **The 0.2 sweep and the two experiments differ in load** (80 vs 55
  concurrent runs), hence 115 vs 60 s per process. The pass rates do not
  depend on it.

Eleven processes with twelve planted defects make a smoke test, not an error
rate. Every defect type occurs once or twice, and the processes are
synthetic and short (8-16 elements). Real models have lanes, subprocesses
and events this subset does not cover. Run
`CASES=process-review RUNS=5 ../run_all.sh` for repetitions.

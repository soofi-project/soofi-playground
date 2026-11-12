# Text to process: a written procedure becomes a BPMN model

Every plant has its procedures in prose: Verfahrensanweisungen,
Arbeitsanweisungen, checklists in the QM handbook. Turning one into a process
model (for a workflow engine, a simulation or just a reviewable diagram) means
reading three things out of the text that the text never draws: **order**,
**decisions** ("bei Befund n.i.O. ...") and **concurrency** ("parallel dazu",
"gleichzeitig", "während ..."). This use case asks Soofi-S to do that
reading, in the style of ProMoAI and the "LLMs as process modellers" papers:
the model writes a block-structured process IR (see `../process_ir.py`),
the IR is checked, and it compiles to BPMN 2.0 that opens in the Camunda
Modeler or bpmn-js.

Verbatim model output (Soofi-S MLX 6bit-MIX, reasoning on, 73 s, first
attempt) for procedure p06 of the data set:

```
Ist die Reklamation berechtigt, laufen zwei Stränge gleichzeitig: Der
Vertrieb veranlasst eine Ersatzlieferung oder Gutschrift, und die QS
erstellt einen 8D-Report mit Sofortmaßnahmen und Ursachenanalyse. Ist die
Reklamation nicht berechtigt, schickt der Vertrieb dem Kunden eine
schriftliche Ablehnung mit dem Prüfbericht.
```

```json
{"kind": "choice",
 "cases": [{"condition": "${berechtigt == 'ja'}",
            "step": {"kind": "parallel", "branches": [
              {"kind": "task", "name": "Ersatzlieferung veranlassen", "capability": "vertrieb"},
              {"kind": "task", "name": "8D-Report erstellen", "capability": "qs",
               "outputs": ["8d_report"]}]}}],
 "default": {"kind": "task", "name": "Ablehnung versenden", "capability": "vertrieb"}}
```

That is the middle of the answer (the whole IR has 10 tasks, re-indented
here). The decision becomes a choice and the "gleichzeitig" a parallel
block nested inside its case, as the text says. The variable `berechtigt`
comes from an extra task the model inserted, "Reklamationsberechtigung
entscheiden", which the gold IR folds into "Rückmuster analysieren". The
scorer counts that task as unmatched and also misses "Vorgang im CRM
schließen" (the gold stem is `abschlie`), so this item scores recall 0.89,
precision 0.80.

## Files

| File | What it is |
|---|---|
| `prompt.md` | the system prompt: the IR format, the role list for `capability`, the modelling rules, one worked example (a paint-shop check, not one of the procedures) |
| `data/procedures.jsonl` | 8 synthetic German procedures (113-153 words each) with a hand-written gold IR and a keyword `match` map per gold task |
| `run.py` | modelling with bracket repair and check-and-retry, scoring against gold, `--selfcheck`, `--rescore`, BPMN export |

## Running

```bash
python3 usecases/text-to-process/run.py                        # score the 8 procedures
python3 usecases/text-to-process/run.py --id p05               # one item of the data set
python3 usecases/text-to-process/run.py --file sop.txt --bpmn sop.bpmn
python3 usecases/text-to-process/run.py --text "Nach dem ..."  # prints the IR, findings on stderr
python3 usecases/text-to-process/run.py --selfcheck            # the scoring sanity check, no model
python3 usecases/text-to-process/run.py --rescore files/usecases/text-to-process/<run>.jsonl
THINKING=0 python3 usecases/text-to-process/run.py             # no reasoning
```

The endpoint and model come from `BASE_URL` / `MODEL`; see
[`../llm.py`](../llm.py). `MAX_ATTEMPTS` (default 3) bounds the model calls
per procedure, `MAX_TOKENS` defaults to 16384 here, not llm.py's 4096 (see
"Measured"). Each data-set run writes one JSONL to
`files/usecases/text-to-process/`: per procedure the model's IR, the
findings of every attempt, the scores, and the diagrams of model and gold
side by side (`diagram`, `gold_diagram`, from `process_ir.diagram`).
`--rescore` scores the IRs of a saved run against the current data set
without calling the model, after a change to a `match` map or to the
scorer.

## How it works

One request per procedure, no tools. The system prompt fixes the IR format,
the modelling rules and one small worked example. The answer is parsed,
checked with `process_ir.check_ir` (schema, single-case choice without
default, conditions over variables no earlier task sets, ...) and, if it
compiles, the BPMN graph with `check_graph`. On any finding the model gets
the list back and another try, up to `MAX_ATTEMPTS`. An answer cut off by
the token limit before any JSON gets a different follow-up ("keep your
reasoning short") rather than an empty findings list.

**Bracket repair.** The block IR nests five or six levels deep, and the
model often gets one bracket wrong, without reasoning nearly always. The
typical slip starts in a condition string: it writes `"${befund == 'nio'"`,
apparently counting the `}` as a JSON bracket, and then gets the closers
after it wrong. Worse, a retry with the parser error reproduces the
identical text. So `parse()` repairs before it gives up: it closes an
unclosed `${` inside a string, then at every closing bracket that does not
match the innermost open one it tries both readings (one closer too many,
dropped; closers forgotten, inserted) and keeps the candidate that parses
with the fewest `check_schema` findings, then the fewest edits. The repair
is not hidden: `attempt_log[i].repaired` records it, and the repaired IR
still has to pass every check. It can pick a wrong nesting that happens to
be well-formed; the footprint scoring would show that, the checks would not.

**Every choice gets a default.** `check_ir` demands it (I124 for one case,
I125 for several, consistent with `check_graph`'s S051), so the prompt asks
for the last outcome as the default ("i.O. as a case, n.i.O. as the
default") rather than as a case of its own. If the text says nothing
happens otherwise, the default is an empty sequence, which compiles to a
default flow straight to the join.

**What `capability` means here.** There is no capability catalogue, so
`capability` is the performing role, one of a fixed list: `produktion`,
`schichtleitung`, `qs`, `lager`, `versand`, `instandhaltung`, `vertrieb`,
or `erp` for what the IT system does by itself. `check_ir` runs without a
catalogue, so the names are not enforced; the agreement with gold is
reported (`capability_agreement`) but not part of the pass/fail hits,
because several steps are genuinely ambiguous ("das Lager bucht im ERP
ein": `lager` or `erp`?). `user_task` is for a pure sign-off that sets no
variable (one in the data set, p07's signature). A check whose result
drives a decision must be a `task`, because only tasks have `outputs`, and
conditions may only use variables an earlier task set.

## Scoring

Deterministic, no LLM judge, against the hand-written gold IR.

1. **Task alignment.** Each gold task has keyword alternatives in the row's
   `match` map, e.g. `"Lieferantenreklamation erstellen": [["reklamation"],
   ["8d"]]`. An alternative is a list of stems that must *all* occur in the
   model task's name, after folding case, umlauts and ß and dropping
   everything but letters and digits (`"Maß- und Sichtprüfung"` ->
   `masssichtpruefung`). Gold and model tasks are then paired **one to one**
   by maximum bipartite matching (augmenting paths); each gold task tries its
   candidates strongest match first (longest matched stems), ties in document
   order. `task_recall` = matched / gold tasks. `task_precision` =
   (matched + split parts) / model tasks, where a *split part* is a further
   model task that matches an already matched gold task's stems and runs in
   sequence with its partner. The prompt asks for one task per action and
   some gold tasks name two ("Störmeldung quittieren und Anlage sichern"),
   so a model that splits them should not lose precision for it. A copy of a
   task in another choice case or parallel branch is not a split part.
2. **Footprint agreement.** `process_ir.relations` gives for every task pair
   the process-mining footprint relation: `->` / `<-` (order), `||`
   (concurrent), `#` (exclusive). Over the gold pairs whose tasks are both
   matched, `footprint` is the share where the model's matched pair has the
   same relation; `footprint_pairs` splits it by the gold relation.
3. **Gateways.** A gold parallel (choice) is *found* if at least one pair of
   matched tasks from two of its branches is `||` (`#`) in the model as well.
   A model parallel (choice) is *invented* if it separates matched tasks of
   which no pair is `||` (`#`) in gold.

`hits` (all must be true for an item to pass):

| hit | threshold | why |
|---|---|---|
| `valid` | no findings after the last attempt | an IR that does not check cannot be deployed |
| `task_recall` | >= 0.8 | allows one or two missed steps out of 9-13 |
| `task_precision` | >= 0.7 | invented steps, duplicated steps and splits the stems do not recognise land here; legitimate splits of compound gold steps are already credited (split parts) |
| `footprint` | >= 0.8 | most pairs are order pairs; see the self-check below for why this alone is not enough |
| `gateways` | every gold gateway found, none invented | the point of the exercise: decisions and concurrency |

The raw numbers, the alignment, the unmatched tasks on both sides and every
disagreeing pair are stored in the row's `metrics`.

**What the matching cannot do.** It reads only task names. A model task
named after the right object but the wrong action can match (stems are
chosen to be specific, but `"sperr"` matches "Ware sperren" and "Sperrschein
anbringen" alike); a correct task with a wording nobody anticipated
("Packstück etikettieren" for "Etiketten anbringen") does not. Stems were
written before the first model run and then not tuned to model output;
misses are listed in `unmatched_gold` / `unmatched_model`, so read those
before trusting a recall number. Matching is by name only, so two model
tasks with the same name in different branches ("Störung beheben" by the
operator in one case, by maintenance in the other) cannot be told apart by
position; the one-to-one matching takes the first in document order. The
stems were written before the first model run. Since then exactly one entry
was widened, after the first reasoning run: p03's "Störung selbst beheben"
also accepts `stoerung`+`beheb`, because the model's correct "Störung
beheben" in the operator branch went unmatched and the choice went
undetected.

**Self-check** (`--selfcheck`, no model call): the gold IR scores 1.0
everywhere; deliberately wrong models against each of the 8 golds:

```
variant           p01                     p02                     p03                     p04                     p05                     p06                     p07                     p08                   
gold              R1.00 P1.00 F1.00 G1*   R1.00 P1.00 F1.00 G1*   R1.00 P1.00 F1.00 G1*   R1.00 P1.00 F1.00 G1*   R1.00 P1.00 F1.00 G1*   R1.00 P1.00 F1.00 G1*   R1.00 P1.00 F1.00 G1*   R1.00 P1.00 F1.00 G1*    passed 8/8
flattened         R1.00 P1.00 F0.89 G0    R1.00 P1.00 F0.92 G0    R1.00 P1.00 F0.89 G0    R1.00 P1.00 F0.91 G0    R1.00 P1.00 F0.95 G0    R1.00 P1.00 F0.92 G0    R1.00 P1.00 F0.89 G0    R1.00 P1.00 F0.85 G0     passed 0/8
reversed          R1.00 P1.00 F0.11 G1    R1.00 P1.00 F0.08 G1    R1.00 P1.00 F0.11 G1    R1.00 P1.00 F0.09 G1    R1.00 P1.00 F0.05 G1    R1.00 P1.00 F0.08 G1    R1.00 P1.00 F0.11 G1    R1.00 P1.00 F0.15 G1     passed 0/8
gateways-swapped  R1.00 P1.00 F0.89 G0    R1.00 P1.00 F0.92 G0    R1.00 P1.00 F0.89 G0    R1.00 P1.00 F0.91 G0    R1.00 P1.00 F0.95 G0    R1.00 P1.00 F0.92 G0    R1.00 P1.00 F0.89 G0    R1.00 P1.00 F0.85 G0     passed 0/8
all-parallel      R1.00 P1.00 F0.00 G0    R1.00 P1.00 F0.03 G0    R1.00 P1.00 F0.03 G0    R1.00 P1.00 F0.06 G0    R1.00 P1.00 F0.04 G0    R1.00 P1.00 F0.03 G0    R1.00 P1.00 F0.06 G0    R1.00 P1.00 F0.03 G0     passed 0/8
generic-names     R0.00 P0.00 F0.00 G0    R0.08 P0.15 F0.00 G0    R0.11 P0.11 F0.00 G0    R0.08 P0.15 F0.00 G0    R0.15 P0.23 F0.00 G0    R0.11 P0.11 F0.00 G0    R0.11 P0.11 F0.00 G0    R0.17 P0.25 F0.00 G0     passed 0/8
other-procedure   R0.11 P0.08 F0.00 G0    R0.00 P0.00 F0.00 G0    R0.11 P0.08 F0.00 G0    R0.08 P0.08 F0.00 G0    R0.08 P0.11 F0.00 G0    R0.00 P0.00 F0.00 G0    R0.00 P0.00 F0.00 G0    R0.17 P0.22 F0.00 G0     passed 0/8

R recall, P precision, F footprint agreement, G gateways ok, * all hits true
```

Flattening every gateway into a sequence, or swapping decisions and
concurrency, keeps recall and precision at 1.0 and still agrees on 85-95 %
of the footprint pairs, because order pairs dominate. Only the gateway
check catches it, which is why `gateways` is a hit of its own and not
folded into `footprint`. Generic task names ("Prüfen", "Freigeben", ...)
on the right structure reach at most 0.17 recall, and another procedure's
gold IR at most 0.17, so the stems are specific enough not to give credit
for a wrong model. What the self-check cannot show is the opposite error:
correct model tasks that the stems miss (see above and "Measured").

## Adapting it

- **Your own procedures:** `--file sop.txt` models one and prints the IR;
  `--bpmn` writes the XML. For a scored data set, add rows to
  `data/procedures.jsonl` with `id`, `title`, `text`, a `gold` IR that passes
  `process_ir.check_ir`, and a `match` entry for every gold task name.
  `--selfcheck` then shows whether your stems are specific enough.
- **Roles:** change the list in `prompt.md` (and in the gold IRs). If a
  workflow engine is the target, the roles become external-task topics
  (`camunda:topic`) in the BPMN export, so name them after your workers.
- **Loops** ("Erstteil erneut prüfen, bis i.O.") are not representable in the
  block IR; the data set avoids them. A procedure that needs one must be
  modelled as a bounded repetition or an escalation, as p02 does.

## Measured

Soofi-S MLX 6bit-MIX on `mlx_lm.server` (M5 Max), 2026-11-01. All 8
procedures were run once per mode by `run_all.sh`:

| | valid | recall ≥ 0.8 | precision ≥ 0.7 | footprint ≥ 0.8 | gateways | **pass** | mean recall / precision / footprint | s/item |
|---|---|---|---|---|---|---|---|---|
| reasoning on | 8/8 | 8/8 | 8/8 | 8/8 | 7/8 | **7/8** | 0.98 / 0.91 / 0.97 | 53-131 |
| `THINKING=0` | 6/8 | 6/8 | 6/8 | 5/8 | 3/8 | **2/8** | 0.73 / 0.71 / 0.68 | 4-19 |

**With reasoning, the models are close to the reference.** Every procedure
gave a valid model, six of eight on the first attempt, and every decision
in the texts became a choice in the right place. The one miss is p02
(set-up). The text has two preparation steps run in parallel with removing
the old tool, and the model drew the parallel block one step too narrow:
"Neues Werkzeug und Granulat bereitstellen" ∥ "Granulat im Trockner
vortrocknen", with "Altes Werkzeug ausbauen" before both. The footprint is
still 0.96, and only the gateway hit sees it. p08's footprint (0.85, a
"während …" branch stretched too wide) passed the threshold this time. It
failed in a development run (0.79).

**Without reasoning, the model is 5-15x faster and much worse at
concurrency.**
- Two procedures (p04, p06) never produced a usable model in three
  attempts, even with the bracket repair in `parse()`.
- Of the six that came out valid, four misplaced or invented a parallel
  block (gateways 3/8), and p08 merged the calibration branch into the
  main flow (footprint 0.71).
- Task recall on the valid ones stayed high (0.89-1.0).

So reading the steps works, and placing them in the structure does not.

From the development runs, still relevant:

- **Concurrency is the weak spot, decisions are not.** p07's whole parallel
  first paragraph was dropped once (recall 0.67), and p08's parallel branch
  was drawn too wide. No parallel ever appeared in a procedure whose text
  has no concurrency.
- **Without reasoning, syntax breaks before the content does.** The
  typical error is a `"${…"` condition missing its `}`, followed by wrong
  brackets. `parse()` repairs this (on the saved development answers,
  parseable went from 17 to 37 of 38), and records `repaired` per attempt.
- **With reasoning, a 130-word procedure costs 7,000-17,000 tokens.**
  llm.py's default `MAX_TOKENS` of 4096 cut every first attempt off before
  any JSON, which is why this use case defaults to 16384.
- **The scorer was checked against deliberately wrong models** (see
  Scoring): gold passes 8/8, while flattened, reversed, gateway-swapped,
  all-parallel and wrong-procedure variants pass 0/8. One stem was widened
  after seeing model output (p03 "Störung selbst beheben").

Eight procedures with one run each are a smoke test, not rates. Read the
per-item notes, and use `CASES=text-to-process RUNS=5 ../run_all.sh` for
repetitions.

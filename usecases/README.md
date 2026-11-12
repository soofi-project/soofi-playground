# Industrial use cases

Eight small, runnable examples of what Soofi-S does in a plant setting:
three on documents and data, three on process models (BPMN), and two more
tool-calling agents with narrow typed tools and one write tool each.
Each one shows a different pattern, and each has its own README with
example output, how to adapt it to your data, and what has been measured:

| Use case | Pattern | What goes in | What comes out |
|---|---|---|---|
| [`maintenance-reports/`](maintenance-reports/README.md) | extraction into a fixed schema | a free-text shift-log or maintenance entry (German) | a validated JSON record: asset, symptom, cause, actions, downtime in minutes, category, follow-up |
| [`manual-qa/`](manual-qa/README.md) | long-context Q&A, no RAG | an operating manual plus an operator's question | a short answer with section citations, or `[not in manual]` |
| [`machine-data-agent/`](machine-data-agent/README.md) | tool calling | a question about production data | an answer computed by the model's own SQL against a read-only database |
| [`process-planning/`](process-planning/README.md) | planning against a capability catalog, check-and-retry loop | a production order (German) for a synthetic plant | a process plan (block IR) that passes structural, variable-flow and assembly-logic checks, compiled to BPMN |
| [`text-to-process/`](text-to-process/README.md) | prose → formal model | a written shop-floor procedure (German) | a process model, scored against a reference model task by task and pair by pair |
| [`process-review/`](process-review/README.md) | reasoning over a given structure | a hand-modelled BPMN process | a plain-German explanation plus structural and domain defects, compared with a deterministic validator |
| [`fault-triage-agent/`](fault-triage-agent/README.md) | tool selection over seven typed tools, one write | an alarm report from a technician (German) | a work order (machine, priority, cause code, parts), or none with the reason: unknown code, part out of stock, one-off alarm |
| [`parts-procurement-agent/`](parts-procurement-agent/README.md) | constrained choice over typed tools, one write | a spare-parts request with deadline and budget (German) | a validated, priced purchase proposal, or "take it from stock", or "not feasible" with the reason |

The three process use cases share [`process_ir.py`](process_ir.py): the
block-structured plan format (the same shape a production-simulation
planning agent uses, rebuilt here so this repo stays self-contained), its
checker, a compiler to BPMN 2.0 with diagram layout,
a BPMN parser, a structural validator (deadlock, missing synchronisation,
missing default, unreachable, dead end), and the pairwise
order/concurrency/exclusivity relations used for scoring.

All data is **synthetic**: the manual, the machines, the log entries and
the production week are invented, so the examples can live in a public repo.
Swapping in real data is the point of each one: a JSONL file of your own log
entries, your own manual as Markdown, `DB=` pointed at your own SQLite
database (which needs comments on its columns), your own capability catalog,
procedures or `.bpmn` files.

## Web UI

```bash
python3 usecases/webui/server.py          # all cases, one page: http://localhost:8765
```

One server for all eight cases, one tab each. Every tab has an input with
the data-set examples in a picker, a reasoning toggle, and a live trace of
what happens: the request that goes to the model, each model turn with its
reasoning, time and token counts, each tool call with its SQL and result
table, schema validation and retries, and the final result rendered for the
case (a record card, an answer with clickable `§` citations that scroll the
manual, the agent's answer, and for the process cases a drawn process
diagram with flagged elements, the reference model beside the model's, and
a BPMN download that opens in the Camunda Modeler). An example sent unchanged from the picker is
also checked against its gold values. The manual tab takes your own
`.md`/`.txt` manual, the review tab your own `.bpmn` file.

Standard library only. It calls the same `extract` / `ask` / `agent`
functions as the CLI, through their `emit` hook, and the endpoint comes from
the same env vars (`BASE_URL`, `MODEL`, ...). It binds to `127.0.0.1:8765`
(`HOST`, `PORT`). There is no authentication, so keep it on loopback unless
the network is yours. Header of [`webui/server.py`](webui/server.py) has
the details.

A live strip under the header shows the hardware and the backend, polled
every 2 s: GPU utilization, memory, power and temperature from `nvidia-smi`
(only where the UI runs on the GPU host, `NVIDIA_SMI`), on a Mac GPU
utilization and GPU-allocated unified memory from `ioreg` (no sudo, so no
power or temperature); and from the backend's Prometheus `/metrics`
(`METRICS_URL`, vLLM on `:8000` or llama.cpp on `:8081`) generation and
prompt tokens/s, running/waiting requests, KV cache use and prefix cache hit
rate. Those are the backend's counters, so they include other clients.
Without one, oMLX's `/api/status` next to `BASE_URL` is used (same API
key): the session-average prefill and decode tokens/s its own dashboard
shows, the rates of the requests finished since the last poll, running and
waiting requests, cache efficiency and model memory. Those counters only move
when a request finishes; the live figures (prefill progress, decode tokens/s
of each running request) come from oMLX's `/admin/api/activity`, for which
the server logs in once with `API_KEY` — oMLX's main key, a sub key cannot.
Plain mlx_lm.server has none of this. Every model turn in the trace also gets
a tok/s chip — completion tokens over the request's wall time, prefill and
queueing included, so below the backend's decode rate.

## Running

Python 3 on the host, standard library only. Each `run.py` scores its bundled
question set and writes one JSONL per run to `files/usecases/<name>/`
(gitignored); `--text` / `--ask` handles a single input.

```bash
# against the stack: vllm or cpp profile + litellm up (the defaults)
python3 usecases/maintenance-reports/run.py
python3 usecases/manual-qa/run.py --ask "Wie oft muss der Rücklauffilter gewechselt werden?"
python3 usecases/machine-data-agent/seed_db.py       # once
python3 usecases/machine-data-agent/run.py -v

# against an MLX build on a Mac, no stack at all
.venv/bin/mlx_lm.server --model files/Soofi-S-FP16-MLX-6bit-MIX --port 10240 &
export BASE_URL=http://localhost:10240/v1 MODEL=files/Soofi-S-FP16-MLX-6bit-MIX
```

The shared client is [`llm.py`](llm.py). Its header documents the env vars
(`BASE_URL`, `MODEL`, `THINKING`, `RETRIES`, ...). The default `MODEL` is
LiteLLM's backend-neutral `Soofi-S (Agent Backend)` entry.

That default is convenient, not robust. The entry has two deployments, one
per backend, and only one of them is ever up. LiteLLM puts the dead one on a
cooldown of 5 s after a failure, but a use case sends its next
request only after a reasoning turn, so the cooldown has usually expired by
then and the router picks the dead deployment again. On vLLM this
aborted 8 of 19 runs with `HTTP 500 ... Connection error` (2026-11-01).
`llm.chat()` now retries connection errors, 5xx and 429 (`RETRIES`, default
3, with a short backoff; the retries go to stderr, so into each run's
`log.txt`), and `litellm/config.yaml` now probes both deployments every 30 s
and routes only to the reachable one (health-check routing; the comment
there says what each setting does). For measurements, skip the router
anyway and address one backend:

```bash
export BASE_URL=http://localhost:8000/v1 MODEL=soofi-s          # vLLM directly
export MODEL="Soofi-S (vLLM)"                                   # or via LiteLLM, vLLM only
```

## Repeating: `run_all.sh`

One run per question set shows that things work; rates need repetitions.
[`run_all.sh`](run_all.sh) runs every case `RUNS` times (default 5) with
reasoning on and off, then writes `summary.md` (via
[`summarize.py`](summarize.py)) with a table per case and mode, plus the items
that failed at least once:

```bash
# on the GPU server, from the repo root, with the vllm profile up
BASE_URL=http://localhost:8000/v1 MODEL=soofi-s RUNS=5 JOBS=512 \
  LABEL="bf16, vLLM v0.26.0, DP=2" usecases/run_all.sh
```

First it runs [`probe_thinking.py`](probe_thinking.py): the same tiny prompt
with and without `enable_thinking: false`, which records whether the switch
reaches the chat template through this endpoint. If it does not, the
`THINKING=0` runs are skipped rather than measuring reasoning-on twice.
`JOBS` sets how many runs are in flight at once (default 1). Every
(case, mode, run) is one job; the items inside a run stay sequential, because
the agent cases are conversations. Parallel runs do not interfere: each has
its own output directory, so its own seeded `TRIAGE_DB` and `CATALOG`, and the
shared `plant.sqlite` is opened read-only. A full sweep is 8 cases x 2 modes x
`RUNS` jobs, 80 at the default, so on two GPUs (vLLM, DP=2, which takes
hundreds of concurrent sequences) `JOBS=512` simply starts all of them. With
`JOBS=1` the `s/item` column is single-session latency; with `JOBS>1` it is
latency under that load, and `summary.md`'s label says so. `JOBS>1` also
raises `TIMEOUT` to 900 s, since a long reasoning turn decodes slower under
load. On a Mac behind `mlx_lm.server`, which serves one request at a time,
leave `JOBS` at 1. Everything lands in `files/usecases/runs/<stamp>/`: per run
a `log.txt` and the JSONL records, plus `progress.log`, `probe.json`,
`summary.md` and a private copy of the seeded database.

For German-language use, serve bf16 or `6bit-MIX`, not a 4-bit build. The
README's German perplexity sweep shows 4 bit costing German about three times
what it costs English.

## Measured so far

All measurements below were made on a pre-release Soofi-S checkpoint with
the released architecture, not on the published downloads.

### All eight cases on vLLM, five repetitions

2026-11-01, `run_all.sh` with `RUNS=5 JOBS=512`: Soofi-S bf16 on
`vllm/vllm-openai:v0.26.0`, DP=2 across two RTX PRO 6000, prefix caching on,
called directly (`BASE_URL=http://localhost:8000/v1`, no LiteLLM),
`TEMPERATURE=0.2` (the `llm.py` default; the checkpoint's
`generation_config.json` says 0.55). All 80 runs at once, 26 min wall, no
request failed. Items passed over all five runs:

| use case | reasoning on | `THINKING=0` | s/item on / off |
|---|---|---|---|
| manual-qa | **65/65 (100 %)** | 60/65 (92 %) | 20 / 1.7 |
| maintenance-reports | **60/60 (100 %)** | 50/60 (83 %) | 67 / 5 |
| fault-triage-agent | **39/40 (98 %)** | 18/40 (45 %), 10 tool errors | 76 / 17 |
| process-planning | **37/40 (92 %)** | 12/40 (30 %) | 179 / 92 |
| machine-data-agent | 26/30 (87 %) | 23/30 (77 %), 11 SQL errors | 53 / 11 |
| parts-procurement-agent | 34/40 (85 %) | 16/40 (40 %) | 76 / 18 |
| text-to-process | 32/40 (80 %) | 16/40 (40 %) | 175 / 35 |
| process-review | 32/55 (58 %) | 9/55 (16 %) | 115 / 21 |

How to read these:

- **The times are latency under load**, up to 80 concurrent sessions on two
  engines, not single-session latency. Compare them within this table only.
- **With reasoning, six of eight cases are at 85 % or better**, and most
  misses scatter: the failing item passes 3 or 4 of 5 runs. The exceptions
  are `parts-procurement-agent` `p08` (1/5) and `process-review`.
- **`process-review` fails systematically, not by chance**: `p02` and `p03`
  0/5, `p01` 1/5 with reasoning on. These are the three *clean* processes,
  so every miss is a false alarm. Two prompt rules caused most of them; with
  both fixed the case passes 43/55 (78 %) instead of 32/55, see
  [`process-review/README.md`](process-review/README.md#two-prompt-fixes-measured-on-vllm).
  The table here is the prompt before that fix.
- **Without reasoning the agent and process cases are not usable** (16-45 %),
  and many items fail in all five runs (`maintenance-reports` `r02`/`r04`,
  five of eight `process-planning` goals). Those are reproducible errors, not
  sampling noise. The two document cases hold above 80 %.
- **`machine-data-agent` `a04` is still the known miss** from the MLX runs
  below ("die Montagelinie" not resolved to L3): 3/5 with reasoning here.
- **The LiteLLM router aborted the first attempt at this sweep** (see
  "Running" above): 8 of 19 runs died on `Soofi-S (Agent Backend)`. Through
  vLLM directly, 0 of 80.

**The same sweep at `TEMPERATURE=0.55`**, the checkpoint's
`generation_config.json` value, everything else identical, right afterwards
(24 min, 0 failed requests, 0 retries):

| use case | on, T=0.2 | on, T=0.55 | off, T=0.2 | off, T=0.55 |
|---|---|---|---|---|
| manual-qa | 65/65 | 64/65 | 60/65 | 58/65 |
| maintenance-reports | 60/60 | 58/60 | 50/60 | 51/60 |
| fault-triage-agent | 39/40 | 38/40 | 18/40 | 19/40 |
| process-planning | 37/40 | 39/40 | 12/40 | 13/40 |
| machine-data-agent | 26/30 | 28/30 | 23/30 | 22/30 |
| parts-procurement-agent | 34/40 | 36/40 | 16/40 | 18/40 |
| text-to-process | 32/40 | 33/40 | 16/40 | 12/40 |
| process-review | 32/55 | 31/55 | 9/55 | 4/55 |
| **total** | **325/370 (88 %)** | **327/370 (88 %)** | **204/370 (55 %)** | **197/370 (53 %)** |

- **Temperature does not matter here.** With reasoning the totals are equal
  and every case moves by one or two items, which five runs cannot tell
  apart from noise. Without reasoning 0.55 is slightly worse
  (`process-review` 9 -> 4, `text-to-process` 16 -> 12), also not beyond
  noise at this size. So 0.2 stays the `llm.py` default, and serving at
  the checkpoint's own 0.55 does not cost the use cases anything measurable.
- **The higher temperature spreads the misses**, it does not add new
  systematic ones: `maintenance-reports` `r02`/`r04` without reasoning go
  from 0/5 to 2-3/5, while `r05`, `r07`, `r11` and (with reasoning) `r12`
  appear as one-off misses.
- **Only `process-review` fails systematically at both temperatures**:
  `p01`-`p03` with reasoning 1/15 at 0.2, 2/15 at 0.55. Sampling does not
  explain that; the prompt did (see above). The other repeat misses
  recur but do not hold a pattern: `machine-data-agent` `a04` 3/5 and 4/5,
  `parts-procurement-agent` `p05` 3/5 both times, `p08` 1/5 at 0.2 but 4/5
  at 0.55.

**Repeated after the `process-review` prompt fix**, same setup as the first
sweep (T=0.2, 80 runs at once, 25 min, 0 failed requests, 0 retries). The
table now
reflects the current prompts:

| use case | reasoning on | `THINKING=0` | on, first sweep |
|---|---|---|---|
| manual-qa | 64/65 (98 %) | 58/65 (89 %) | 65/65 |
| maintenance-reports | **60/60 (100 %)** | 50/60 (83 %) | 60/60 |
| fault-triage-agent | 37/40 (92 %) | 15/40 (38 %) | 39/40 |
| process-planning | 36/40 (90 %) | 12/40 (30 %) | 37/40 |
| machine-data-agent | 27/30 (90 %) | 23/30 (77 %) | 26/30 |
| parts-procurement-agent | 35/40 (88 %) | 17/40 (42 %) | 34/40 |
| text-to-process | 34/40 (85 %) | 17/40 (42 %) | 32/40 |
| process-review | **43/55 (78 %)** | 4/55 (7 %) | 32/55 |
| **total** | **336/370 (91 %)** | **196/370 (53 %)** | 325/370 (88 %) |

- **The `process-review` fix holds under full load**: 43/55, exactly the
  number of the isolated experiment. Its remaining misses are p03 (0/5, the
  judgement call the gold keeps on purpose) and scattered 3-4/5 elsewhere.
  Without reasoning the fix does nothing (4/55, 9/55 before, both noise
  around "unusable").
- **Every other case moved by at most two items**, which five runs cannot
  separate from noise. Seven of eight cases are now at 85 % or better with
  reasoning.
- **Three sweeps make the recurring misses visible** (reasoning on, passed
  over 15 runs at 0.2 / 0.55 / 0.2): `fault-triage-agent` `c01` 10/15,
  `parts-procurement-agent` `p05` 8/15, `text-to-process` `p02` 4/15,
  `process-review` `p03` 0/15 (judgement call). These are the items to
  read next; the rest fail at most once per sweep.

**Reading the recurring misses (2026-11-02).** Two of the three were test
bugs, one is the model:

- **`fault-triage-agent` `c01`: the information was missing.** The E-417
  manual entry picks the heater band by clamping force (150 t or 250 t),
  but no tool returned a machine's type, so the model guessed `HB-150-Z3`
  5 times in 15. Diagnosis and priority were right every time. Fixed with a
  seventh tool, `get_machine`, which the E-417 entry now names.
- **`parts-procurement-agent` `p05`: the request was ambiguous.** "Nächsten
  Mittwoch", asked on a Monday, can mean the 4th or the 11th. Gold assumed
  the 11th; under the other reading S-EXP, the only offer before the 4th,
  is right, and 5 of the 7 misses read it that way (one more named the 11th
  and still took S-EXP, one never called the write tool). The request now
  says "Mittwoch nächster Woche".
- **`text-to-process` `p02`: a real weakness, left as it is.** All 11
  misses attach "Parallel dazu" to the wrong clause: they run the old tool's
  removal first and then put providing and pre-drying the granulate in
  parallel, instead of removal ∥ (provide → dry). The same mistake the MLX
  run made (`text-to-process/README.md`). The text is clear enough;
  rewording it would tune the test to the model.

Remeasured with the two fixes, 10 runs each, same settings as above:
**`c01` 10/10, `p05` 10/10**,
`fault-triage-agent` 80/80 with reasoning (44/80 without),
`parts-procurement-agent` 71/80 (34/80). The procurement misses left are
model errors, not test bugs: `p08` 5/10 compares the FP-40 offers for
all 12 requested instead of the 8 missing after the 4 in stock. For 12,
S-HYD (MOQ 12, 222 €) beats S-IND (305.70 €); for 8, S-IND (206.10 €)
beats S-HYD, which still has to be ordered at 12. The answers name the
stock and ignore it in the quantity; one run even takes the 4 from stock
*and* orders 12. `p02` 7/10 takes S-IND because its offer says "Thursday", which is the
Thursday of next week, after the deadline.

### First runs on a Mac (MLX)

2026-11-01, **one run each**, Soofi-S MLX 6bit-MIX behind
`mlx_lm.server` (mlx-lm 0.31.3) on an M5 Max, called directly, without
vLLM or LiteLLM:

| Use case | Result | Time |
|---|---|---|
| maintenance-reports, reasoning on | 12/12 entries, all four scored fields right; 2 needed the one retry (invalid JSON first) | ~25 s/entry, ~3k tokens |
| maintenance-reports, `THINKING=0` | 10/12: coolant filed as `hydraulic`, a dirty light-curtain receiver as `electrical` | ~1.3 s/entry, ~750 tokens |
| manual-qa | 10/10 answerable (facts + citation), 3/3 correctly `[not in manual]` | 2-8 s/question |
| machine-data-agent | 6/6, 2-4 tool calls per question, no SQL errors, no protocol failure | 10-24 s/question |

How to read these:

- **Twelve, thirteen and six items are a smoke test, not a benchmark.** They
  show that the wiring and the prompts work. They say little about
  error rates.
- **Reasoning is worth it for classification**, at roughly 20x the time. The
  two `THINKING=0` misses are real errors, not scoring noise. Extraction of
  IDs, minutes and follow-up flags was perfect either way. One option: run
  without reasoning, then re-check only the category with reasoning on.
- **The gold for maintenance-reports admits more than one category** where
  the entry is genuinely ambiguous (a broken ejector pin is `tooling` or
  `mechanical`). One of those widenings, `r06`, was made after seeing a
  reasoning-on answer. The README of a benchmark would have to say so, and so
  does this one.
- **The agent loop is not opencode.** Soofi-S's agent-protocol failures
  are mostly triggered by a harness's large context. Here the model sees
  a ~250-token system prompt and two tool schemas, and none of those failure
  shapes appeared in six questions. Six is still not zero.
- **Substring scoring needs normalizing.** The model writes no-break spaces
  (`HLP 46`); `llm.normalize()` folds them, and before that fix two
  correct manual answers were scored as misses.

**The same day, through LiteLLM** (`ghcr.io/berriai/litellm:main-latest`
in a local container, one-entry config in front of the same `mlx_lm.server`).
This exercised the default `MODEL` name and `run_all.sh` (vLLM followed the
same evening, see the section above):

- **LiteLLM forwards `chat_template_kwargs`.** In `probe_thinking.py`, the
  reasoning-on reply took 71 completion tokens with a reasoning block; the
  `THINKING=0` reply took 3 tokens and had no reasoning block.
- **With reasoning on, the model translated the refusal marker.** It wrote
  `[nicht im Handbuch]` for German questions, or left the marker out and
  just wrote the refusal (0/3 refusals scored, all three correct in
  content). Without reasoning it kept the marker. `prompt.md` now asks for
  the literal English marker, untranslated. After that, 3 runs scored 39/39.
- **`machine-data-agent` a04 failed 2 of 3 runs, a real error.** "Die
  Montagelinie" was not resolved to L3. The model summed `good_parts` over
  all lines and reported 241,210 instead of 83,187, with a confident
  explanation and no sign of doubt. The other five questions were 15/15. A
  plausible-looking wrong number is the failure mode of a SQL agent that a
  plant has to plan for, which is why the question stays as it is.
  Mitigations worth measuring: give the line names in the system prompt,
  or make the answer state the filter it used.

### The process use cases

2026-11-01, `run_all.sh` with `RUNS=1`, Soofi-S MLX 6bit-MIX on
`mlx_lm.server`, M5 Max. Items
passed means every hit was true:

| use case | reasoning on | `THINKING=0` | what decides it |
|---|---|---|---|
| process-planning (8 goals) | **7/8**, all valid on the 1st attempt | 1/8 | the miss with reasoning is a data-flow error (`"packstueck_id"` instead of `"${packstueck_id}"`) no structural check sees; without reasoning, nested JSON breaks |
| text-to-process (8 procedures) | **7/8**, recall 0.98, footprint 0.97 | 2/8 | decisions are found reliably; parallel blocks are where it goes wrong, much more so without reasoning |
| process-review (11 processes) | 6/11; **12/12 planted defects found**, 5 false alarms | 2/11; 4/12 found | `check_graph` alone finds 5/12 (the structural ones) with no false alarm; the model adds the 7 domain defects but also reports defects that are not there |

All three need reasoning; without it the model is 5-15x faster and not
usable for structured process output. Single runs, small synthetic sets:
see each README for the per-item notes before reading the totals.

### The two typed-tool agents

2026-11-01, **one run each**, same MLX 6bit-MIX build on `mlx_lm.server`,
reasoning on, called directly (no LiteLLM, no vLLM):

| use case | result | per item |
|---|---|---|
| fault-triage-agent (8 reports, 3 of them "no work order") | **8/8**, every field right; the one tool error was the planted unknown code | 1-5 tool calls, 11-62 s |
| parts-procurement-agent (8 requests, 1 infeasible, 1 from stock) | **8/8**, no tool errors | 2-7 tool calls, 12-73 s |

The two runs shared the server at the same time, so the times are not
single-session latency. A smoke test, not a rate; `THINKING=0` and
repetitions are not measured yet.

## Ideas not built yet

Proposed alongside the BPMN use cases and kept on the list. Each follows the
same pattern: synthetic data, a deterministic score, an `emit` hook, a web-UI
tab.

- **Test certificate vs. purchase specification** (two-document comparison
  with numbers and tolerances). A supplier's material certificate or data
  sheet is checked against the order spec, and the output lists every
  deviation as characteristic, required, actual, tolerance and verdict.
  Traps are unit conversions (MPa vs. N/mm²), asymmetric tolerances and
  values the certificate leaves out. Scored against deviations planted in
  the certificates.
- **Shift handover report** (multi-source summary without invented
  numbers). A handover is written from `plant.sqlite` and shift-log entries:
  what ran, what stopped and why, and what is open. Every number in the
  report is checked against the database, and the planted stories (M-203's
  tool trouble, M-102's scrap day) and every open follow-up must appear.
- **Work instruction → plain German or translation** (rewriting that must
  not lose content). Translation to English, Polish or Romanian follows a
  term glossary. Scored on invariants: numbers, units, part numbers, safety
  notes and step order must survive, and glossary terms must be used. This
  is also where bf16 vs. 6bit-MIX vs. 4bit-MIX would show, since 4 bit
  costs German the most.
- **Disruption handling and replanning** (tool calls plus planning). A
  mobile robot fails mid-process. The model queries the process state, then
  replans only what is left as IR. This builds on `process-planning/`.

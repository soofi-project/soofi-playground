# Machine-data agent: questions answered with SQL

A shift lead asks a question in plain German, and the model reads the
schema, writes SQL, looks at the result and answers:

```
$ python3 usecases/machine-data-agent/run.py -v \
    --ask "Welche Linie hatte in KW 43 die meisten Stillstandsminuten, und warum?"
  -> get_schema
  -> run_sql SELECT l.line_id, l.name, SUM(de.minutes) AS total_minutes FROM downtime_events de
             JOIN machines m ... GROUP BY l.line_id, l.name ORDER BY total_minutes DESC LIMIT 1
     L2  Spritzguss  1341
  -> run_sql SELECT rc.description, SUM(de.minutes) ... WHERE l.line_id = 'L2' ...
     Werkzeugproblem  457
Linie L2 (Spritzguss) hatte mit 1341 Minuten die meisten Stillstandsminuten,
hauptsächlich aufgrund von Werkzeugproblemen (457 Minuten).
```

This is the use case that exercises Soofi-S's tool calling, through the
`qwen3_coder` parser on vLLM and through LiteLLM like every other client.

## The database

`seed_db.py` writes a synthetic production week: one plant, three lines
(presses, injection moulding, assembly), eleven machines, Monday
2026-10-19 to Friday 2026-10-23, two shifts per day. It contains downtime
events with reason codes and operator notes, plus good and scrap parts per
machine and day. A fixed seed makes it byte-identical on every run. Two
stories are planted in the noise: M-203 loses long stretches to tool
problems every day, and M-102 has an 11 % scrap day on 2026-10-21.

The column comments in the `CREATE TABLE` statements are the agent's data
dictionary. SQLite keeps them in `sqlite_master`, and `get_schema` returns
them verbatim. For your own database, those comments are where units, codes
and conventions belong.

## Files

| File | What it is |
|---|---|
| `seed_db.py` | builds `files/usecases/machine-data-agent/plant.sqlite` (gitignored) |
| `data/questions.jsonl` | 6 questions; the gold answers are SQL, run against the database at scoring time |
| `run.py` | the system prompt, the two tools, the loop, scoring |

## Running

```bash
python3 usecases/machine-data-agent/seed_db.py               # once
python3 usecases/machine-data-agent/run.py                   # score the 6 questions
python3 usecases/machine-data-agent/run.py -v --ask "..."    # one question, tool calls on stderr
DB=/path/to/plant.sqlite python3 usecases/machine-data-agent/run.py --ask "..."
```

`MAX_TURNS` (default 10) bounds the loop and `MAX_ROWS` (default 50) bounds a
result. Transcripts of every run go to `files/usecases/machine-data-agent/`.

## How it works

Two tools, both read-only:

- `get_schema()` returns the `CREATE TABLE` statements with their comments.
- `run_sql(query)` runs one `SELECT`/`WITH` statement on a connection
  opened with `mode=ro`, and returns at most `MAX_ROWS` rows as
  tab-separated text. An SQL error goes back to the model as text so it can
  correct itself.

Read-only is enforced twice: by the statement check, and by SQLite itself.
Even a statement that slipped past the check could not write.

The loop is deliberately our own, a few dozen lines rather than opencode or
Hermes. Soofi-S's agent-protocol failures (Terminus blocks written as text,
completion signalled by a shell command) are mostly triggered by the large
context such harnesses send. Here the model sees a short system prompt and
two tool schemas, and the loop ends on the first message without a tool
call, as the OpenAI protocol defines it. None of those failure shapes has
appeared so far. That has been measured on small samples only.

## Scoring

Each gold entry is a SQL query plus a kind:
- `text`: one of the values in the gold row must appear in the answer.
- `number`: some number in the answer must be within `tol`.
- `percent`: same as `number`, and `0.74` also counts as 74 %.

German and English number formats are both read.

## Measured

Soofi-S MLX 6bit-MIX, M5 Max (2026-11-01):

- Direct to `mlx_lm.server`: 6/6, 2-4 tool calls per question, no SQL
  errors, 10-24 s per question.
- Through LiteLLM, 3 runs: **16/18**. Both misses are the same question,
  a04, "Wie viele Gutteile hat die Montagelinie ...?". "Montagelinie" was
  not mapped to L3, and the model summed over **all** lines: 241,210
  instead of 83,187, with a confident explanation and no hint of doubt. The
  run that got it right had first queried the `lines` table.

This is the failure mode to plan for with any text-to-SQL agent: not an
error message, but a plausible number from a filter that was never applied.
The question stays in the set because of that. Mitigations worth measuring:
- put the line and machine names into the system prompt;
- require the answer to state the filter it used, so a person can see that
  no line filter was applied;
- offer narrow domain tools (`downtime_by_line(week)`) instead of free SQL
  for the questions that matter most.

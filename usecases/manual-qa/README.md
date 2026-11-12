# Manual Q&A: the whole manual in context

An operator at the machine asks "An der HMI steht E115. Was heißt das und was
muss ich tun?" and gets a short answer with the section it came from
(verbatim model output, Soofi-S MLX 6bit-MIX):

```
E115 bedeutet, dass der Rücklauffilter verschmutzt ist (Differenzdruck über
3,5 bar). Wechseln Sie den Rücklauffilter. [§6.1]
```

When the manual does not hold the answer, the model must say so rather than
fill the gap with plausible general knowledge:

```
[not in manual] Im Abschnitt [§3.1] wird lediglich angegeben, dass die Presse
auf einem Fundament nach Fundamentplan FP-HP250 aufzustellen und mit vier
Ankerbolzen M30 zu befestigen ist; ein Anzugsmoment wird nicht genannt.
```

On a shop floor the second property matters more than the first. A wrong
torque value is worse than no value.

## Why no RAG

Soofi-S serves 131,072 tokens of context here (`MAX_MODEL_LEN`). That covers
roughly 300 pages of plain-text manual. Most operating manuals fit, so the
simplest working architecture is to put the whole manual in the system
prompt. That way there is no chunking, no embedding model, no vector store,
and no retrieval step that can miss the one table holding the answer. With
vLLM's prefix caching on (`VLLM_PREFIX_CACHING` in `.env`), the manual is
prefilled once, and every further question pays only for itself.

RAG becomes worth it when the corpus stops fitting: a whole plant's
documentation, every revision of every manual. For that, Open WebUI, which
runs in this stack anyway, has document retrieval built in.

## Files

| File | What it is |
|---|---|
| `prompt.md` | the system prompt: answering rules, citation format, the `[not in manual]` contract; `{manual}` is replaced by the manual |
| `data/hp250-manual.md` | a synthetic operating manual for a hydraulic press (~2,600 tokens): safety, data, commissioning, maintenance plan, error codes |
| `data/questions.jsonl` | 10 answerable questions with expected facts and sections, 3 whose answer is deliberately absent |
| `run.py` | builds the prompt, checks the size, asks, scores |

## Running

```bash
python3 usecases/manual-qa/run.py                                  # score the 13 questions
python3 usecases/manual-qa/run.py --ask "Wie oft wird das Öl gewechselt?"
python3 usecases/manual-qa/run.py --manual my-manual.md --ask "..."
```

`run.py` estimates the prompt size at three characters per token and refuses
a manual that will not fit `CONTEXT` (default 131072) minus `MAX_TOKENS`.
Answers go to `files/usecases/manual-qa/`.

## Using your own manual

Convert it to Markdown or plain text. Tables carry much of a manual's
content (error codes, intervals, part numbers) and survive best as Markdown
tables. A PDF converter that keeps them is worth more than any prompt
tuning. Keep the section numbering; the citations depend on it.

For questions in your own set:
- **answerable:** `"expect"` is a list of groups, and each group lists
  alternative spellings, at least one of which must appear in the answer
  (`[["HLP 46", "HLP46"], ["450"]]`). `"sections"` lists the sections a
  correct citation may name.
- **not answerable:** `"not_in_manual": true`. Good trap questions are ones
  where the manual says something nearby. The M30 anchor bolts are in the
  manual; their torque is not.

## Scoring

An answerable question passes if every fact group matches and one of the
expected sections is cited. An unanswerable one passes if the answer carries
`[not in manual]`. Matching is a case-insensitive substring test after
`llm.normalize()`, which folds the no-break spaces the model writes
(`HLP 46`). It is crude on purpose, so read the answers in the output file
before trusting a number.

## Measured

Soofi-S MLX 6bit-MIX, M5 Max (2026-11-01):

- First runs: 10/10 answerable right with citation, 3/3 refused, 2-8 s per
  question with reasoning, ~0.5 s without.
- **With reasoning on, the model translated the marker.** For German
  questions it wrote `[nicht im Handbuch]`, or wrote the refusal with no
  marker at all, in 3 of 3 cases. The content was correct every time. Since
  then `prompt.md` asks for the literal English marker, untranslated, and 3
  runs through LiteLLM scored 39/39.

That is the lesson to carry to real deployments. If a downstream system
keys on a marker, say so explicitly in the prompt, and test it in every
language your users write in.

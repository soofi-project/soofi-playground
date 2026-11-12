#!/usr/bin/env python3
"""Question answering over a technical manual, by long context — no RAG.

The whole manual goes into the system prompt (prompt.md), the question into
the user turn. With MAX_MODEL_LEN=131072 that covers manuals of roughly 300
pages of plain text without a vector store, chunking or an embedding model;
with vLLM's prefix caching on (VLLM_PREFIX_CACHING in .env) the manual is
prefilled once and every further question only pays for itself.

Answers must cite sections ([§5.1]) and say [not in manual] instead of
guessing — the second is the property that matters on a shop floor, and the
question set contains three questions whose answer is deliberately absent.

Usage:
  python3 usecases/manual-qa/run.py                       # score data/questions.jsonl
  python3 usecases/manual-qa/run.py --ask "Wie oft ...?"  # one question
  python3 usecases/manual-qa/run.py --manual my.md --ask "..."

Any manual works that is plain text or Markdown; for a PDF, convert it first
(e.g. with PyMuPDF) — tables survive best as Markdown tables.

Env: see ../llm.py (BASE_URL, MODEL, ...), plus
  CONTEXT  default 131072   the server's max_model_len; the script refuses a
                            manual whose rough token estimate does not fit
  OUT      default files/usecases/manual-qa/

Scoring (questions with "expect"): every group in "expect" must be matched by
one of its alternatives (case-insensitive substring), and one of "sections"
must be cited. Questions with "not_in_manual" must answer with the
[not in manual] marker. Substring scoring is crude on purpose — read the
answers in the output file before trusting a number.
"""

import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import llm  # noqa: E402

MARKER = "[not in manual]"


def build_system(manual_path):
    try:
        return build_system_text(open(manual_path, encoding="utf-8").read())
    except ValueError as e:
        sys.exit(str(e))


def build_system_text(manual):
    """The system prompt for `manual` (text) and its token estimate. Raises
    ValueError if the manual cannot fit the context."""
    template = open(os.path.join(HERE, "prompt.md"), encoding="utf-8").read()
    system = template.replace("{manual}", manual.strip())
    # ~3 characters per token: the sample manual measures 3.2 with this
    # tokenizer (German with tables), so this errs on the safe side.
    est = len(system) / 3.0
    budget = int(os.environ.get("CONTEXT", "131072")) - llm.MAX_TOKENS - 512
    if est > budget:
        raise ValueError("manual too long: ~%d tokens estimated, %d available "
                 "(CONTEXT minus MAX_TOKENS). Split it or use retrieval."
                 % (est, budget))
    return system, int(est)


def _noop(*_a, **_k):
    pass


def ask(system, question, emit=_noop):
    """One question. `emit(kind, **data)` reports the model call ("llm")."""
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": question}]
    emit("request", messages=messages)
    msg, usage = llm.chat(messages)
    emit("llm", content=msg["content"], reasoning=msg["reasoning"],
         seconds=msg["seconds"], usage=usage, finish_reason=msg["finish_reason"])
    return msg["content"], usage


def cited(answer):
    return set(re.findall(r"§\s*(\d+(?:\.\d+)?)", answer))


def score(answer, q):
    low = llm.normalize(answer).lower()
    if q.get("not_in_manual"):
        return {"refused": MARKER in low}
    hits = {"facts": all(any(alt.lower() in low for alt in group)
                         for group in q["expect"]),
            "cited": bool(cited(answer) & set(q["sections"]))}
    return hits


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--manual", default=os.path.join(HERE, "data", "hp250-manual.md"))
    ap.add_argument("--questions", default=os.path.join(HERE, "data", "questions.jsonl"))
    ap.add_argument("--ask", help="answer a single question and print it")
    a = ap.parse_args()

    system, est = build_system(a.manual)
    if a.ask:
        answer, _ = ask(system, a.ask)
        print(answer)
        return

    qs = [json.loads(l) for l in open(a.questions, encoding="utf-8") if l.strip()]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_path = os.path.join(llm.out_dir("manual-qa"), stamp + ".jsonl")
    print("model: %s   manual: %s (~%d tokens)   questions: %d"
          % (llm.describe(), os.path.basename(a.manual), est, len(qs)))

    ok_answerable = n_answerable = ok_refused = n_refused = false_marker = 0
    with open(out_path, "w", encoding="utf-8") as out:
        for q in qs:
            t0 = time.time()
            answer, usage = ask(system, q["question"])
            dt = time.time() - t0
            hits = score(answer, q)
            if q.get("not_in_manual"):
                n_refused += 1
                ok_refused += hits["refused"]
                verdict = "ok" if hits["refused"] else "MISS answered instead of refusing"
            else:
                n_answerable += 1
                ok = hits["facts"] and hits["cited"]
                ok_answerable += ok
                false_marker += MARKER in answer.lower()
                misses = [k for k, v in hits.items() if not v]
                verdict = "ok" if ok else "MISS " + ",".join(misses)
            print("%-4s %5.1fs %6d prompt tok  %s"
                  % (q["id"], dt, usage.get("prompt_tokens", 0), verdict), flush=True)
            out.write(json.dumps({"id": q["id"], "question": q["question"],
                                  "answer": answer, "hits": hits,
                                  "seconds": round(dt, 2), "usage": usage},
                                 ensure_ascii=False) + "\n")

    print("\nanswerable, facts + citation right: %d/%d" % (ok_answerable, n_answerable))
    print("not in manual, correctly refused:   %d/%d" % (ok_refused, n_refused))
    print("answerable but marked %s (partial or false refusal): %d"
          % (MARKER, false_marker))
    print("answers: " + out_path)


if __name__ == "__main__":
    main()

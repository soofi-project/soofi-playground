#!/usr/bin/env python3
# ---------------------------------------------------------------------------
# Builds a German perplexity corpus from a Wikipedia dump, in the two shapes
# the quantization pipelines here expect:
#
#   <OUT>/train.jsonl   one {"text": ...} object per line  -> mlx  (DATA=<OUT>)
#   <OUT>/corpus.txt    the same articles as flat text     -> gguf (CORPUS=...)
#
# Why a local corpus at all: `mlx_lm.perplexity --data-path` forwards its
# argument to `datasets.load_dataset(path, split="train")` and nothing else, so
# no dataset *config name* gets through — and every usable German set needs one
# (`wikimedia/wikipedia` -> `20231101.de`, `allenai/c4` -> `de`, CulturaX and
# OSCAR likewise, the latter two also gated). Materializing the rows locally is
# the way around that. Verified against mlx-lm 0.31.3: a directory holding
# `train.jsonl` loads as-is, rows are tokenized raw (no chat template), EOS
# appended, then concatenated until SAMPLES*SEQLEN tokens are collected — so
# short articles are harmless, only the total matters.
#
# HOST script. Needs `datasets`, which mlx/setup_env.sh installs:
#   .venv/bin/python scripts/make_de_corpus.py
#
#   OUT        output directory                    Default: files/de-corpus
#   DATASET    HF dataset id                       Default: wikimedia/wikipedia
#   CONFIG     dataset config name                 Default: 20231101.de
#   ARTICLES   articles to keep                    Default: 20000
#              ~500k tokens are consumed by the default protocol (1024 samples
#              x 512); this is a deliberate surplus so the sampler draws from a
#              broad pool rather than reading the file end to end.
#   MIN_CHARS  drop articles shorter than this     Default: 1000
#              after cleaning. Stubs are mostly infobox residue, not prose.
#   SEED       shuffle seed                        Default: 123
#              Shuffling an IterableDataset also permutes the *shard* order, so
#              this avoids the dump's own ordering (oldest articles first) while
#              still streaming only the shards it actually touches.
#   BUFFER     shuffle buffer size                 Default: 10000
#   TXT        1 = also write corpus.txt           Default: 1
#   FORCE      1 = rebuild an existing corpus      Default: 0
#
# The dump is plain text, not wikitext: section headings are bare lines and the
# category list is a run of bare lines at the very end. Both are stripped —
# scoring a model on "Geboren 1954 / Mann" measures nothing about German prose.
# ---------------------------------------------------------------------------

import json
import os
import re
import sys
from pathlib import Path

OUT = Path(os.environ.get("OUT", "files/de-corpus"))
DATASET = os.environ.get("DATASET", "wikimedia/wikipedia")
CONFIG = os.environ.get("CONFIG", "20231101.de")
ARTICLES = int(os.environ.get("ARTICLES", "20000"))
MIN_CHARS = int(os.environ.get("MIN_CHARS", "1000"))
SEED = int(os.environ.get("SEED", "123"))
BUFFER = int(os.environ.get("BUFFER", "10000"))
TXT = os.environ.get("TXT", "1") == "1"
FORCE = os.environ.get("FORCE", "0") == "1"

# Apparatus sections. Everything from the first one onward is reference lists,
# link dumps and categories — no running prose.
APPARATUS = {
    "Literatur",
    "Weblinks",
    "Einzelnachweise",
    "Siehe auch",
    "Quellen",
    "Anmerkungen",
    "Fußnoten",
    "Belege",
    "Nachweise",
    "Bibliographie",
    "Filmografie",
    "Diskografie",
    "Werke",
    "Auszeichnungen",
}

SENTENCE_END = re.compile(r'[.!?:;»"\')\]]\s*$')


def clean(text):
    """Cut the apparatus, then trim trailing non-prose lines (categories)."""
    lines = text.split("\n")

    for i, line in enumerate(lines):
        if line.strip().rstrip(" ") in APPARATUS:
            lines = lines[:i]
            break

    # Categories survive when an article has no apparatus heading at all: a run
    # of short, unpunctuated lines. Walk back over them.
    while lines:
        last = lines[-1].strip()
        if last == "" or (len(last) < 80 and not SENTENCE_END.search(last)):
            lines.pop()
        else:
            break

    return "\n".join(lines).strip()


def main():
    train = OUT / "train.jsonl"
    if train.exists() and not FORCE:
        print(f">> {train} exists — nothing to do (FORCE=1 to rebuild)")
        return 0

    try:
        import datasets
    except ImportError:
        print("!! The 'datasets' package is missing. Install it: mlx/setup_env.sh",
              file=sys.stderr)
        return 1

    OUT.mkdir(parents=True, exist_ok=True)

    print(f">> streaming {DATASET} [{CONFIG}] — target {ARTICLES} articles")
    ds = datasets.load_dataset(DATASET, CONFIG, split="train", streaming=True)
    ds = ds.shuffle(seed=SEED, buffer_size=BUFFER)

    kept = 0
    dropped = 0
    chars = 0
    tmp = train.with_suffix(".jsonl.tmp")
    txt_path = OUT / "corpus.txt"
    tmp_txt = txt_path.with_suffix(".txt.tmp") if TXT else None

    fh_txt = open(tmp_txt, "w", encoding="utf-8") if TXT else None
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            for row in ds:
                text = clean(row["text"])
                if len(text) < MIN_CHARS:
                    dropped += 1
                    continue
                fh.write(json.dumps({"text": text}, ensure_ascii=False) + "\n")
                if fh_txt:
                    fh_txt.write(text + "\n\n")
                kept += 1
                chars += len(text)
                if kept % 1000 == 0:
                    print(f"   {kept}/{ARTICLES} kept ({chars/1e6:.1f} MB)")
                if kept >= ARTICLES:
                    break
    finally:
        if fh_txt:
            fh_txt.close()

    tmp.replace(train)
    if TXT:
        tmp_txt.replace(txt_path)

    print(f">> {kept} articles, {dropped} dropped below {MIN_CHARS} chars")
    print(f">> {chars/1e6:.1f} MB of prose -> {train}")
    if TXT:
        print(f">>                          -> {txt_path}")
    # ~3 chars/token is typical for German on a multilingual tokenizer; the
    # default protocol needs 1024*512 = 524288.
    print(f">> rough token estimate: {chars/3/1e6:.1f} M (protocol needs 0.52 M)")
    print()
    print("Use it:")
    print(f"  SRC=<checkpoint> DATA={OUT} mlx/perplexity_compare.sh")
    print("  (a new DATA is its own cache key — every build, baseline included,")
    print("   is re-measured, which is the point: the numbers are not")
    print("   comparable across corpora.)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

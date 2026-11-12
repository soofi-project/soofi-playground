#!/usr/bin/env bash
set -euo pipefail

# ---------------------------------------------------------------------------
# Measures perplexity for a set of MLX builds against their bf16 source and
# prints a Markdown table — the numbers that go into the model cards.
#
# HOST script, like the rest of mlx/ (see mlx_convert.sh for why there is no
# image). Needs the environment from mlx/setup_env.sh, which installs the
# `datasets` package `mlx_lm.perplexity` imports but mlx-lm does not depend on.
#
# What perplexity buys you: it is exp(mean negative log-likelihood) on held-out
# text — how surprised the model is by the next token, lower is better. For
# quantization it answers the only question that matters: how far has this build
# drifted from the unquantized model? That is why the bf16 source is measured
# too and reported as the baseline; a build's absolute perplexity means little,
# its distance from bf16 means everything.
#
#   SRC       bf16/fp16 source checkpoint                Default: ./model
#             Measured as the baseline unless BASELINE=0.
#   NAME      base name of the build directories         Default: basename of SRC
#   OUT       directory holding the builds               Default: dirname of SRC
#   QUANTS    build suffixes to evaluate (space-sep.)    Default:
#             "4bit 4bit-MIX 6bit 6bit-MIX 8bit" -> ${OUT}/${NAME}-MLX-<quant>
#   BASELINE  1 = also measure SRC itself                Default: 1
#   SAMPLES   samples to score                           Default: 1024
#             The reported +/- is the standard error and shrinks with 1/sqrt(N).
#             A difference smaller than the error bars has not been shown: 32
#             samples give ~+/-0.135, far too coarse for quantization effects.
#   SEQLEN    sequence length per sample                 Default: 512
#   SEED      data sampling seed                         Default: 123
#             Comparisons are only valid across runs that share SEED, SAMPLES
#             and SEQLEN, since the seed picks *which* samples are scored.
#   DATA      dataset to score on                        Default: (mlx-lm's own,
#             allenai/tulu-3-sft-mixture). It is **English**, so the result says
#             nothing about German or the other target languages — point this at
#             a German corpus before trusting the numbers for a European
#             deployment.
#             It goes to `mlx_lm.perplexity --data-path`, which forwards it to
#             `datasets.load_dataset(DATA, split="train")` and nothing else. Two
#             consequences, both read off mlx-lm 0.31.3's source:
#               * **No dataset config name gets through.** mlx-lm's `hf_config`
#                 stays empty here, so anything requiring one — `wikimedia/
#                 wikipedia` with `20231101.de`, CulturaX, OSCAR — is simply not
#                 addressable this way.
#               * **The rows must carry `messages`, `prompt`+`completion`, or
#                 `text`**, in a `train` split. A plain German dump with a
#                 `content` column (GlotCC) or nested `conversations`
#                 (alpaca-gpt4-deutsch) is rejected as "Unsupported data format".
#             The reliable route is therefore a **local** corpus, which also
#             pins the protocol properly: a directory holding `train.jsonl` with
#             one `{"text": "..."}` object per line loads as-is (verified), e.g.
#               DATA=/path/to/de-corpus mlx/perplexity_compare.sh
#             Re-measure *every* build including the bf16 baseline after
#             changing it — the cache key covers DATA, so it does that for you.
#   RESULTS   TSV cache file                             Default: ${OUT}/perplexity-${NAME}.tsv
#             A full sweep costs ~40 min, so measured builds are cached and
#             skipped on a re-run. FORCE=1 re-measures everything.
#   FORCE     1 = ignore the cache                       Default: 0
#
# Perplexity is comparable only between models sharing a tokenizer — true here,
# since mlx_convert.sh restores the source tokenizer into every build — and only
# within one tool. Do NOT compare these numbers against llama.cpp's
# llama-perplexity: different corpus, different chunking, different arithmetic.
# Across tools, only the delta to each tool's own bf16 baseline is meaningful.
#
# Usage:
#   mlx/setup_env.sh && source .venv/bin/activate
#   SRC=files/Soofi-S-FP16 mlx/perplexity_compare.sh
#   SRC=files/Soofi-S-FP16 QUANTS="4bit 4bit-MIX" mlx/perplexity_compare.sh
# ---------------------------------------------------------------------------

SRC="${SRC:-./model}"
NAME="${NAME:-$(basename "${SRC%/}")}"
OUT="${OUT:-$(dirname "${SRC%/}")}"
QUANTS="${QUANTS:-4bit 4bit-MIX 6bit 6bit-MIX 8bit}"
BASELINE="${BASELINE:-1}"
SAMPLES="${SAMPLES:-1024}"
SEQLEN="${SEQLEN:-512}"
SEED="${SEED:-123}"
DATA="${DATA:-}"
RESULTS="${RESULTS:-$OUT/perplexity-${NAME}.tsv}"
FORCE="${FORCE:-0}"

if ! command -v mlx_lm.perplexity >/dev/null 2>&1; then
  echo "!! mlx_lm.perplexity not found. Set the environment up: mlx/setup_env.sh" >&2
  exit 1
fi

# `datasets` is imported lazily by mlx_lm.perplexity, so without this check the
# run dies with a bare ModuleNotFoundError *after* loading a 30B model.
if ! python3 -c "import datasets" 2>/dev/null; then
  echo "!! The 'datasets' package is missing — mlx_lm.perplexity needs it." >&2
  echo "   Install it: mlx/setup_env.sh   (or: pip install datasets)" >&2
  exit 1
fi

if [[ -z "${HF_TOKEN:-}" ]]; then
  echo ">> Note: HF_TOKEN is unset. The eval dataset is public, but a gated or"
  echo "   private DATA would fail. Load it with:"
  echo "     set -a; . ~/.env.secrets; set +a; export HF_TOKEN=\"\$HF_API_KEY\""
fi

DATA_FLAG=()
if [[ -n "$DATA" ]]; then DATA_FLAG=(--data-path "$DATA"); fi

# ---- Collect the targets: baseline first, so the table reads top-down --------
# Parallel arrays rather than an associative one: macOS ships bash 3.2, which
# has no `declare -A`.
LABELS=()
PATHS=()
if [[ "$BASELINE" == "1" ]]; then
  LABELS+=("bf16 (source)")
  PATHS+=("$SRC")
fi
for Q in $QUANTS; do
  LABELS+=("$Q")
  PATHS+=("$OUT/${NAME}-MLX-${Q}")
done

if [[ ${#PATHS[@]} -eq 0 ]]; then
  echo "!! Nothing to measure (QUANTS empty and BASELINE=0)." >&2
  exit 1
fi

# ---- Measure ----------------------------------------------------------------
# The cache key includes the protocol, so changing SAMPLES/SEQLEN/SEED/DATA
# invalidates old entries instead of silently mixing incomparable numbers.
KEY="${SAMPLES}/${SEQLEN}/${SEED}/${DATA:-default}"
if [[ ! -f "$RESULTS" ]]; then
  printf 'label\tprotocol\tsize_mb\tppl\terr\n' > "$RESULTS"
fi

I=0
while [[ $I -lt ${#PATHS[@]} ]]; do
  LABEL="${LABELS[$I]}"
  MODEL="${PATHS[$I]}"
  I=$((I + 1))

  if [[ ! -f "$MODEL/config.json" ]]; then
    echo ">> skip $LABEL — no config.json at $MODEL"
    continue
  fi

  if [[ "$FORCE" != "1" ]] && grep -qF "$(printf '%s\t%s\t' "$LABEL" "$KEY")" "$RESULTS" 2>/dev/null; then
    echo ">> cached $LABEL"
    continue
  fi

  echo ">> measuring $LABEL  ($MODEL)"
  OUTPUT="$(mlx_lm.perplexity --model "$MODEL" \
      --num-samples "$SAMPLES" --sequence-length "$SEQLEN" --seed "$SEED" \
      "${DATA_FLAG[@]+"${DATA_FLAG[@]}"}" 2>&1)" || {
    echo "$OUTPUT" | tail -5 >&2
    echo "!! mlx_lm.perplexity failed for $LABEL" >&2
    exit 1
  }

  # "Perplexity: 6.595 ± 0.028"
  PPL="$(echo "$OUTPUT" | awk '/Perplexity:/ {print $2; exit}')"
  ERR="$(echo "$OUTPUT" | awk '/Perplexity:/ {print $4; exit}')"
  if [[ -z "$PPL" ]]; then
    echo "$OUTPUT" | tail -5 >&2
    echo "!! could not parse a perplexity for $LABEL" >&2
    exit 1
  fi
  SIZE_MB="$(du -sm "$MODEL" | awk '{print $1}')"

  # Drop any stale row for this label+protocol before appending the new one.
  if [[ "$FORCE" == "1" ]]; then
    TMP="$RESULTS.tmp.$$"
    grep -vF "$(printf '%s\t%s\t' "$LABEL" "$KEY")" "$RESULTS" > "$TMP" || true
    mv "$TMP" "$RESULTS"
  fi
  printf '%s\t%s\t%s\t%s\t%s\n' "$LABEL" "$KEY" "$SIZE_MB" "$PPL" "$ERR" >> "$RESULTS"
  echo "   $LABEL: $PPL +/- $ERR  (${SIZE_MB} MB)"
done

# ---- Report -----------------------------------------------------------------
echo
echo "Perplexity — $NAME"
echo "protocol: $SAMPLES samples, seqlen $SEQLEN, seed $SEED, data ${DATA:-mlx-lm default (English)}"
echo
awk -F'\t' -v key="$KEY" '
  # n must start numeric: an uninitialised awk variable is "", so label[n]
  # would key the first row under the string index "" and drop it from the
  # 0..n-1 loop below.
  BEGIN { n = 0; base = "" }
  NR == 1 { next }
  $2 != key { next }
  {
    label[n] = $1; size[n] = $3; ppl[n] = $4; err[n] = $5; n++
    if ($1 ~ /^bf16/) base = $4
  }
  END {
    print "| Build | Size | Perplexity | Delta vs bf16 |"
    print "|---|---:|---:|---:|"
    for (i = 0; i < n; i++) {
      d = (base == "") ? "n/a" : sprintf("%+.3f", ppl[i] - base)
      if (base != "" && label[i] ~ /^bf16/) d = "—"
      printf "| %s | %.1f GB | %s ± %s | %s |\n", label[i], size[i]/1024, ppl[i], err[i], d
    }
    if (base == "")
      print "\n(no bf16 baseline in this run — deltas need BASELINE=1)"
  }
' "$RESULTS"

echo
echo "cache: $RESULTS"

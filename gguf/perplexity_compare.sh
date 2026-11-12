#!/usr/bin/env bash
set -euo pipefail

# ---------------------------------------------------------------------------
# Measures perplexity for a set of GGUF quantizations against the unquantized
# base GGUF and prints a Markdown table — the numbers that go into the model
# cards. The GGUF counterpart of mlx/perplexity_compare.sh.
#
# Runs wherever a `llama-perplexity` binary exists: inside the GGUF image
# (`docker run --entrypoint ppl …`, see below) or on any host with llama.cpp
# built. BIN is auto-detected from PATH, then from the image's build dir.
#
# What perplexity buys you: it is exp(mean negative log-likelihood) on held-out
# text — how surprised the model is by the next token, lower is better. For
# quantization it answers the only question that matters: how far has this build
# drifted from the unquantized model? That is why the base GGUF is measured too
# and reported as the baseline; a build's absolute perplexity means little, its
# distance from the baseline means everything.
#
#   SRC       directory holding the GGUFs                 Default: /work/gguf
#   NAME      base name of the GGUF files                 Default: soofi-s
#             -> ${SRC}/${NAME}-base.gguf and ${SRC}/${NAME}-<quant>.gguf,
#                exactly the names convert_quantize.sh writes.
#   QUANTS    quantizations to evaluate (space-sep.)      Default: "Q8_0 Q5_K_M"
#   BASELINE  1 = also measure ${NAME}-base.gguf          Default: 1
#             Without it there is nothing to take a delta against.
#   CORPUS    raw text file to score                      Default: /work/corpus.txt
#             Must be mounted — the image ships no corpus, deliberately: the
#             text is part of the protocol, so it has to be pinned by the caller
#             rather than downloaded fresh per run. The usual choice is
#             wikitext-2's test split, which llama.cpp itself uses:
#               scripts/get-wikitext-2.sh   (in the llama.cpp checkout)
#             or, by hand:
#               curl -LO https://huggingface.co/datasets/ggml-org/ci/resolve/main/wikitext-2-raw-v1.zip
#               unzip wikitext-2-raw-v1.zip   # -> wikitext-2-raw/wiki.test.raw
#             It is **English**. For a statement about German, point CORPUS at a
#             German text of comparable size and re-measure every build.
#   CTX       context size per chunk                      Default: 512
#             512 is llama.cpp's conventional perplexity context; published
#             numbers elsewhere assume it.
#   CHUNKS    number of chunks to score, "" = whole file  Default: 200
#             200 chunks x 512 tokens keeps a 30B sweep in the hours rather than
#             the day. The full file is the stricter protocol — either way, only
#             runs sharing CORPUS/CTX/CHUNKS may be compared.
#   THREADS   -t for llama-perplexity, "" = its default   Default: ""
#   NGL       layers offloaded to the GPU (-ngl)          Default: 0
#             The GGUF image is CPU-only; raise it on a host with a CUDA/Metal
#             build. It changes speed, not the result.
#   EXTRA     extra flags passed through verbatim         Default: ""
#   RESULTS   TSV cache file                              Default: ${SRC}/perplexity-${NAME}.tsv
#             A sweep is expensive, so measured builds are cached and skipped on
#             a re-run. FORCE=1 re-measures everything.
#   FORCE     1 = ignore the cache                        Default: 0
#
# Perplexity is comparable only between models sharing a tokenizer — true across
# quantizations of one checkpoint — and only within one tool. Do **not** hold
# these numbers against mlx/perplexity_compare.sh's: different corpus, different
# chunking, different arithmetic. Across tools, only the delta to each tool's
# own unquantized baseline is meaningful.
#
# Usage:
#   # in the GGUF image (build it first: docker build -t soofi-gguf-builder gguf/)
#   docker run --rm --user "$(id -u):$(id -g)" --entrypoint ppl \
#       -v /path/to/gguf:/work/gguf \
#       -v /path/to/wiki.test.raw:/work/corpus.txt:ro \
#       -e NAME=soofi-s \
#       soofi-gguf-builder
#
#   # or on a host with llama.cpp on PATH
#   SRC=/path/to/gguf NAME=soofi-s CORPUS=~/wiki.test.raw \
#       gguf/perplexity_compare.sh
#
# A note on the better metric: llama.cpp can also compute the KL divergence
# between a quantized model and the unquantized one token by token
# (`--kl-divergence-base` on the base model, then `--kl-divergence` on the
# quant), which measures the distribution shift directly instead of inferring it
# from two perplexities. It needs a large intermediate logits file and is not
# wired up here — untested against this architecture.
# ---------------------------------------------------------------------------

SRC="${SRC:-/work/gguf}"
NAME="${NAME:-soofi-s}"
QUANTS="${QUANTS:-Q8_0 Q5_K_M}"
BASELINE="${BASELINE:-1}"
CORPUS="${CORPUS:-/work/corpus.txt}"
CTX="${CTX:-512}"
CHUNKS="${CHUNKS:-200}"
THREADS="${THREADS:-}"
NGL="${NGL:-0}"
EXTRA="${EXTRA:-}"
RESULTS="${RESULTS:-$SRC/perplexity-${NAME}.tsv}"
FORCE="${FORCE:-0}"

# ---- Locate the binary ------------------------------------------------------
# PATH first (a host build), then the image's build dir. The image builds only
# the targets it needs, so a stale image without llama-perplexity is a likely
# failure mode — say so explicitly instead of "command not found".
BIN="${BIN:-}"
if [[ -z "$BIN" ]]; then
  if command -v llama-perplexity >/dev/null 2>&1; then
    BIN="$(command -v llama-perplexity)"
  elif [[ -x /opt/llama.cpp/build/bin/llama-perplexity ]]; then
    BIN=/opt/llama.cpp/build/bin/llama-perplexity
  fi
fi
if [[ -z "$BIN" || ! -x "$BIN" ]]; then
  echo "!! llama-perplexity not found." >&2
  echo "   In the image: rebuild it — the Dockerfile must build the" >&2
  echo "   llama-perplexity target (docker build -t soofi-gguf-builder gguf/)." >&2
  echo "   On a host: put it on PATH or set BIN=/path/to/llama-perplexity." >&2
  exit 1
fi

if [[ ! -f "$CORPUS" ]]; then
  echo "!! No corpus at $CORPUS — mount one (see the header of this script)." >&2
  exit 1
fi

# ---- Collect the targets: baseline first, so the table reads top-down --------
# Parallel arrays rather than an associative one, to stay bash 3.2 compatible
# (macOS /bin/bash) like the rest of the repo's host scripts.
LABELS=()
PATHS=()
if [[ "$BASELINE" == "1" ]]; then
  LABELS+=("base (unquantized)")
  PATHS+=("$SRC/${NAME}-base.gguf")
fi
for Q in $QUANTS; do
  LABELS+=("$Q")
  PATHS+=("$SRC/${NAME}-${Q}.gguf")
done

if [[ ${#PATHS[@]} -eq 0 ]]; then
  echo "!! Nothing to measure (QUANTS empty and BASELINE=0)." >&2
  exit 1
fi

# ---- Measure ----------------------------------------------------------------
# The cache key includes the protocol, so changing CORPUS/CTX/CHUNKS invalidates
# old entries instead of silently mixing incomparable numbers. The corpus enters
# the key by basename plus size: a path alone would not notice a swapped file.
CORPUS_ID="$(basename "$CORPUS"):$(wc -c < "$CORPUS" | tr -d ' ')"
KEY="${CTX}/${CHUNKS:-all}/${CORPUS_ID}"
if [[ ! -f "$RESULTS" ]]; then
  printf 'label\tprotocol\tsize_mb\tppl\terr\n' > "$RESULTS"
fi

FLAGS=(-c "$CTX" -ngl "$NGL" -f "$CORPUS")
if [[ -n "$CHUNKS" ]]; then FLAGS+=(--chunks "$CHUNKS"); fi
if [[ -n "$THREADS" ]]; then FLAGS+=(-t "$THREADS"); fi
if [[ -n "$EXTRA" ]]; then
  # Word-split on purpose: EXTRA is a flag string, not a single argument.
  # shellcheck disable=SC2206
  FLAGS+=($EXTRA)
fi

I=0
while [[ $I -lt ${#PATHS[@]} ]]; do
  LABEL="${LABELS[$I]}"
  MODEL="${PATHS[$I]}"
  I=$((I + 1))

  if [[ ! -f "$MODEL" ]]; then
    echo ">> skip $LABEL — no such file: $MODEL"
    continue
  fi

  if [[ "$FORCE" != "1" ]] && grep -qF "$(printf '%s\t%s\t' "$LABEL" "$KEY")" "$RESULTS" 2>/dev/null; then
    echo ">> cached $LABEL"
    continue
  fi

  echo ">> measuring $LABEL  ($MODEL)"
  OUTPUT="$("$BIN" -m "$MODEL" "${FLAGS[@]}" 2>&1)" || {
    echo "$OUTPUT" | tail -5 >&2
    echo "!! llama-perplexity failed for $LABEL" >&2
    exit 1
  }

  # "Final estimate: PPL = 6.5952 +/- 0.03895" — recent llama.cpp builds log
  # this with a timestamp/level prefix glued to the previous token (e.g.
  # "[9]4.4620,0.16.592.500 I Final estimate: ..."), which shifts absolute
  # field numbers. Isolate "PPL = <val> +/- <err>" first so field positions
  # inside that substring stay fixed regardless of what precedes it.
  MATCH="$(echo "$OUTPUT" | grep -oE 'PPL = [0-9.]+ \+/- [0-9.]+' | tail -1)"
  PPL="$(echo "$MATCH" | awk '{print $3}')"
  ERR="$(echo "$MATCH" | awk '{print $5}')"
  if [[ -z "$PPL" ]]; then
    echo "$OUTPUT" | tail -5 >&2
    echo "!! could not parse a perplexity for $LABEL" >&2
    exit 1
  fi
  SIZE_MB="$(du -m "$MODEL" | awk '{print $1}')"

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
echo "Perplexity — $NAME (llama.cpp)"
echo "protocol: ctx $CTX, ${CHUNKS:-all} chunks, corpus $(basename "$CORPUS")"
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
    if ($1 ~ /^base/) base = $4
  }
  END {
    print "| Build | Size | Perplexity | Delta vs base |"
    print "|---|---:|---:|---:|"
    for (i = 0; i < n; i++) {
      d = (base == "") ? "n/a" : sprintf("%+.4f", ppl[i] - base)
      if (base != "" && label[i] ~ /^base/) d = "—"
      printf "| %s | %.1f GB | %s ± %s | %s |\n", label[i], size[i]/1024, ppl[i], err[i], d
    }
    if (base == "")
      print "\n(no unquantized baseline in this run — deltas need BASELINE=1)"
  }
' "$RESULTS"

echo
echo "cache: $RESULTS"

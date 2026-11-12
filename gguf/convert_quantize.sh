#!/usr/bin/env bash
set -euo pipefail

# ---------------------------------------------------------------------------
# Converts fp16 safetensors -> GGUF and produces several quantizations.
#   SRC      path to the fp16 HF directory (mounted)    Default: /work/model
#   NAME     base name (lowercase, hyphenated)          Default: soofi-s
#   OUT      output directory (mounted)                 Default: /work/gguf
#   QUANTS   desired quantizations (space-separated)    Default: "Q8_0 Q5_K_M"
#            (Q6_K is intentionally omitted: this architecture's tensor cols
#             — 2688/1856/3712 — are not divisible by 256, so all K-quant
#             tensors fall back to q8_0, making Q6_K ~as large as Q8_0 for no
#             gain. Q5_K_M falls back to q5_1 and still shrinks. Q4_K_M is
#             also omitted: its q4_1 fallback loses noticeable quality
#             without an importance matrix, and imatrix is not built here.)
#   OUTTYPE  intermediate format: f16 | bf16 | auto     Default: auto
#            (auto keeps the source dtype, e.g. bf16 -> bf16, avoiding a
#             lossy bf16->f16 cast before quantization)
# The GGUF is then served locally: register it with Ollama
# (files/soofi-s.modelfile) or point the llama.cpp server at it
# (COMPOSE_PROFILES=cpp,litellm). See the README.
# ---------------------------------------------------------------------------

SRC="${SRC:-/work/model}"
NAME="${NAME:-soofi-s}"
OUT="${OUT:-/work/gguf}"
QUANTS="${QUANTS:-Q8_0 Q5_K_M}"
OUTTYPE="${OUTTYPE:-auto}"
LCPP=/opt/llama.cpp

mkdir -p "$OUT"

# ---- 1) Conversion fp16 safetensors -> GGUF -------------------------------
# Name the intermediate file by role ("base"), not by OUTTYPE, so "auto"
# does not produce a misleading "-auto.gguf".
BASE="$OUT/${NAME}-base.gguf"
if [[ ! -f "$BASE" ]]; then
  echo ">> [1/2] Converting $SRC -> $BASE  (outtype=$OUTTYPE)"
  python "$LCPP/convert_hf_to_gguf.py" "$SRC" \
      --outfile "$BASE" \
      --outtype "$OUTTYPE"
else
  echo ">> [1/2] $BASE already exists – skipping."
fi

# ---- 1.5) Sanitize the embedded chat template -----------------------------
# Some variants bake the full system prompt (with € / ü) into the chat template
# as JSON unicode escapes (€, ü). llama.cpp's Jinja engine (minja)
# rejects \u escapes ("lexer: unknown escape character \u") and Ollama hits the
# same embedded template, so the model fails to load. Rewrite \uXXXX -> real
# UTF-8 here, before quantization, so every quant inherits a clean template.
# Idempotent: a no-op when the template has no \u escapes (e.g. Instruct).
echo ">> [1.5] Sanitizing embedded chat template in $BASE"
python "$(dirname "$0")/sanitize_chat_template.py" "$BASE"

# ---- 2) Quantizations -----------------------------------------------------
for Q in $QUANTS; do
  TARGET="$OUT/${NAME}-${Q}.gguf"
  if [[ -f "$TARGET" ]]; then
    echo ">> [2/2] $TARGET already exists – skipping."
    continue
  fi
  echo ">> [2/2] Quantizing -> $TARGET"
  "$LCPP/build/bin/llama-quantize" "$BASE" "$TARGET" "$Q"
done

echo ">> Done."
ls -lh "$OUT"/*.gguf

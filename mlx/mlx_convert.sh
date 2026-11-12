#!/usr/bin/env bash
set -euo pipefail

# ---------------------------------------------------------------------------
# Converts an fp16/bf16 HF checkpoint to MLX and produces several quantizations
# for Apple Silicon (mlx-lm).
#
# HOST script — there is no Docker image for this path, unlike gguf/:
# MLX runs on Metal, which Docker on macOS does not expose to containers.
# mlx-lm's own dependency spec even pulls `mlx` only on Darwin. Run it natively;
# mlx/setup_env.sh builds and verifies that environment:
#   mlx/setup_env.sh && source .venv/bin/activate
#
#   SRC      source HF directory or hub id (fp16/bf16)   Default: ./model
#   NAME     base name for the output directories        Default: basename of SRC
#   OUT      parent directory for the outputs            Default: dirname of SRC
#   QUANTS   quantizations to build (space-separated)    Default: "6bit"
#            "<N>bit" quantizes to N bits; "bf16" / "fp16" only convert the
#            format (no quantization; METHOD and SUFFIX do not apply). Each produces a *separate* directory
#            ${OUT}/${NAME}-MLX-<quant>, one per target HF repo — mlx-lm resolves
#            a repo id to its root only, so subfolders inside one repo would not
#            be loadable via `--model <repo-id>`.
#   METHOD   mixed | affine                              Default: mixed
#            affine = data-free, one bit width for every module; scales derived
#              from the weights alone (the GGUF-without-imatrix equivalent; what
#              mlx-community publishes).
#            mixed = architecture-aware mixed precision via mlx_mixed_quant.py:
#              the MoE experts (the parameter bulk) stay at <N>bit while the
#              sensitive modules — Mamba-2 in_proj/out_proj, attention, embeddings
#              and the output head — go to HIGH_BITS. Quality per GB, and the
#              right choice when quality outranks size. Outputs get a -MIX suffix.
#            Defaults: 6bit + mixed is the README's recommended build — within
#              the error bars of bf16 on English and German perplexity, while
#              4 bit costs German noticeably even when mixed.
#            There is deliberately no awq option: mlx-lm's AWQ needs a per-
#              architecture ScaleConfig and its registry covers only llama/
#              mistral/qwen2/qwen3/gemma3/deepseek_v2, so nemotron_h raises
#              "AWQ support for nemotron_h models NYI". See AGENTS.md.
#   HIGH_BITS  bit width for the sensitive modules (METHOD=mixed)  Default: 8
#   HIGH       override which modules count as sensitive (METHOD=mixed); same
#              name/`re:` syntax as a quantizer ignore-list. See mlx_mixed_quant.py.
#   SUFFIX   override the output-name suffix ("" / -MIX), e.g. to publish
#            a mixed build under the plain ${NAME}-MLX-4bit repo name.
#   GROUP    quantization group size                     Default: 64
#            All of this architecture's tensor columns (2688/1856/3712) are
#            divisible by 64, so nothing falls back — unlike the GGUF K-quants,
#            which need 256. Set GROUP= (empty) to let mlx-lm pick the default
#            for the mode (mxfp4 wants 32, nvfp4 16).
#   QMODE    affine | mxfp4 | nvfp4 | mxfp8              Default: affine
#            Only with METHOD=affine (the script refuses it otherwise). mxfp4 is
#            the OCP microscaling 4-bit format.
#
# Serving happens straight from the output directory — nothing is uploaded:
#   oMLX (https://omlx.ai) pointed at <OUT>/Soofi-S-FP16-MLX-6bit-MIX, or
#   mlx_lm.generate --model <OUT>/Soofi-S-FP16-MLX-6bit-MIX --prompt ...
# Quantize the KV cache too with --kv-bits 8; see the README.
#
# Usage:
#   SRC=files/Soofi-S-FP16 mlx/mlx_convert.sh                  # -> ...-MLX-6bit-MIX
#   SRC=files/Soofi-S-FP16 QUANTS=4bit mlx/mlx_convert.sh      # -> ...-MLX-4bit-MIX
#   SRC=files/Soofi-S-FP16 QUANTS="4bit 6bit 8bit" METHOD=affine mlx/mlx_convert.sh
# ---------------------------------------------------------------------------

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

SRC="${SRC:-./model}"
NAME="${NAME:-$(basename "${SRC%/}")}"
OUT="${OUT:-$(dirname "${SRC%/}")}"
QUANTS="${QUANTS:-6bit}"
METHOD="${METHOD:-mixed}"
GROUP="${GROUP-64}"        # GROUP= (empty) is meaningful: let mlx-lm decide
QMODE="${QMODE:-affine}"

case "$METHOD" in
  affine) DEFAULT_SUFFIX="" ;;
  mixed)  DEFAULT_SUFFIX="-MIX" ;;
  awq)
    echo "!! METHOD=awq was removed: mlx-lm's AWQ dispatches on model_type and" >&2
    echo "   its registry has no nemotron_h entry, so it raises 'AWQ support for" >&2
    echo "   nemotron_h models NYI'. Use METHOD=mixed instead." >&2
    exit 1 ;;
  *) echo "!! METHOD must be 'affine' or 'mixed' (got: $METHOD)" >&2; exit 1 ;;
esac
SUFFIX="${SUFFIX-$DEFAULT_SUFFIX}"   # SUFFIX= (empty) is a meaningful override

# QMODE only reaches the affine CLI path; mlx_mixed_quant.py always quantizes
# affine. Refuse rather than silently build something else than asked for.
if [[ "$METHOD" == "mixed" && "$QMODE" != "affine" ]]; then
  echo "!! QMODE=$QMODE needs METHOD=affine (METHOD is mixed, the default)." >&2
  exit 1
fi

# mixed precision needs the Python API (a callable quant_predicate), which the
# CLI cannot express — so it runs through mlx_mixed_quant.py instead of the
# console script mlx-lm ships.
if [[ "$METHOD" == "mixed" ]]; then
  python3 -c "import mlx_lm" 2>/dev/null || {
    echo "!! mlx_lm is not importable. Install it on the host: mlx/setup_env.sh" >&2
    exit 1
  }
else
  if ! command -v mlx_lm.convert >/dev/null 2>&1; then
    echo "!! mlx_lm.convert not found. Install it on the host: mlx/setup_env.sh" >&2
    exit 1
  fi
fi

mkdir -p "$OUT"

# ---- 0) Preflight: is this architecture known to mlx-lm? ------------------
# mlx-lm maps config.json's `model_type` to a module in mlx_lm.models — there is
# no auto-detection and no remote-code path. A checkpoint whose model_type has
# no module fails at convert time, so surface it up front. `nemotron_h` is the
# module implementing this hybrid (Mamba-2 + attention + MoE with a shared
# expert), including the weight sanitization that stacks the per-expert tensors.
if [[ -f "$SRC/config.json" ]]; then
  python3 - "$SRC" <<'PY'
import importlib.util, json, sys

with open(f"{sys.argv[1]}/config.json") as f:
    cfg = json.load(f)  # tolerates the non-strict Infinity literal, see step 2
mt = cfg.get("model_type", "<missing>")
arch = ", ".join(cfg.get("architectures") or ["<missing>"])
print(f">> [0/3] model_type={mt}  architectures={arch}")
if importlib.util.find_spec(f"mlx_lm.models.{mt}") is None:
    sys.exit(
        f"!! mlx-lm has no module mlx_lm.models.{mt} — mlx_lm.convert will fail.\n"
        f"   Either upgrade mlx-lm, or map this checkpoint onto a supported\n"
        f"   architecture (nemotron_h implements the same hybrid layout)."
    )
print(f">> [0/3] mlx_lm.models.{mt} found")
PY
else
  echo ">> [0/3] $SRC has no local config.json (hub id?) — skipping the architecture check."
fi

# ---- 1) Convert / quantize, one output directory per quant ----------------
BUILT=()
for Q in $QUANTS; do
  # A format conversion has no quantization method, hence no suffix.
  case "$Q" in
    bf16|bfloat16|fp16|float16) TARGET="$OUT/${NAME}-MLX-${Q}" ;;
    *)                          TARGET="$OUT/${NAME}-MLX-${Q}${SUFFIX}" ;;
  esac

  # Idempotent: a directory counts as built only once it has a config.json, so
  # an aborted run that left a half-written directory is retried, not skipped.
  if [[ -f "$TARGET/config.json" ]]; then
    echo ">> [1/3] $TARGET already exists – skipping."
    BUILT+=("$TARGET")
    continue
  fi

  # An empty GROUP omits the flag and leaves the choice to mlx-lm's per-mode
  # default (mxfp4 wants 32, nvfp4 16).
  GROUP_FLAG=()
  if [[ -n "$GROUP" ]]; then
    GROUP_FLAG=(--q-group-size "$GROUP")
  fi

  case "$Q" in
    bf16|bfloat16|fp16|float16)
      case "$Q" in
        fp16|float16) DTYPE=float16 ;;
        *)            DTYPE=bfloat16 ;;
      esac
      echo ">> [1/3] Converting $SRC -> $TARGET  (dtype=$DTYPE, no quantization)"
      mlx_lm.convert --hf-path "$SRC" --mlx-path "$TARGET" --dtype "$DTYPE"
      ;;
    [0-9]bit|[0-9][0-9]bit)
      BITS="${Q%bit}"
      if [[ "$METHOD" == "mixed" ]]; then
        echo ">> [1/3] Mixed-precision quantizing $SRC -> $TARGET  (bulk=${BITS} bit, sensitive=${HIGH_BITS:-8} bit)"
        # The env vars not set here fall back to mlx_mixed_quant.py's defaults
        # (HIGH_BITS=8, HIGH=the Mamba/attention/embedding/head pattern set).
        SRC="$SRC" DST="$TARGET" BITS="$BITS" GROUP="$GROUP" \
          python3 "$SCRIPT_DIR/mlx_mixed_quant.py"
      else
        echo ">> [1/3] Quantizing $SRC -> $TARGET  (bits=$BITS, group=${GROUP:-mlx-default}, mode=$QMODE)"
        mlx_lm.convert --hf-path "$SRC" --mlx-path "$TARGET" \
            -q --q-bits "$BITS" "${GROUP_FLAG[@]+"${GROUP_FLAG[@]}"}" \
            --q-mode "$QMODE"
      fi
      ;;
    *)
      echo "!! Unknown quant '$Q' (expected <N>bit, bf16 or fp16)" >&2
      exit 1
      ;;
  esac
  BUILT+=("$TARGET")
done

if [[ ${#BUILT[@]} -eq 0 ]]; then
  echo "!! QUANTS was empty – nothing to do." >&2
  exit 1
fi

# ---- 2) Restore the source tokenizer files --------------------------------
# mlx_lm.convert re-saves the tokenizer through transformers, and transformers
# v5 writes it in its own format: `tokenizer_class: TokenizersBackend` (a class
# that does not exist in transformers 4.x), the 1000-entry
# `added_tokens_decoder` dropped, `special_tokens_map.json` gone entirely, plus
# runtime junk (`is_local`, `local_files_only`) that has no business in a
# published checkpoint. Nothing is *lost* — the added tokens all live in
# tokenizer.json — but a consumer on transformers 4.x cannot load the result.
# Copying the source files back restores byte-identical tokenizer metadata;
# mlx-lm loads them fine (verified: same token counts, same output).
# Idempotent, and skipped when SRC is a hub id rather than a local directory.
if [[ -d "$SRC" ]]; then
  for TARGET in "${BUILT[@]}"; do
    RESTORED=""
    for F in tokenizer_config.json special_tokens_map.json; do
      if [[ -f "$SRC/$F" ]]; then
        cp "$SRC/$F" "$TARGET/$F"
        RESTORED="$RESTORED $F"
      fi
    done
    echo ">> [2/3] Restored source tokenizer files in $TARGET:${RESTORED:- <none found>}"
  done
else
  echo ">> [2/3] $SRC is not a local directory — keeping the tokenizer as written."
fi

# ---- 3) Sanitize the output config.json -----------------------------------
# The Nemotron-H Mamba-2 `time_step_limit = (0.0,
# inf)` round-trips through Python's json as the bare literal `Infinity`, which
# loads fine locally but is not strict JSON, so the HF Hub rejects the upload
# ("Invalid JSON: Unexpected token 'I'"), and strict JSON parsers choke on it.
# Harmless for local serving, but it costs nothing to keep the config valid.
# Idempotent — a no-op on a config without non-finite floats.
for TARGET in "${BUILT[@]}"; do
  echo ">> [3/3] Sanitizing $TARGET/config.json"
  python3 "$SCRIPT_DIR/sanitize_config_json.py" "$TARGET"
done

echo ">> Done."
du -sh "${BUILT[@]}"

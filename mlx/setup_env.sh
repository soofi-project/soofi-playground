#!/usr/bin/env bash
set -euo pipefail

# ---------------------------------------------------------------------------
# Creates the host Python environment the MLX path needs (mlx-lm on Metal).
#
# HOST script, like mlx_convert.sh and for the same reason: there is no Docker
# image for this path, because Docker on macOS does not expose Metal and
# mlx-lm's dependency spec pulls `mlx` only on Darwin. The GGUF path gets its
# environment from a Docker image; this one has to build it here.
#
# Idempotent: an existing venv is reused, and a satisfied install is a no-op.
#
#   VENV            venv directory                    Default: <repo>/.venv
#   PYTHON          interpreter used to create it     Default: python3
#   MLX_LM_VERSION  pin, e.g. "0.31.3"                Default: (empty) = latest
#   UPGRADE         1 = force `pip install -U`        Default: 0
#   EVAL_DEPS       1 = also install `datasets`       Default: 1
#                   mlx-lm does not depend on it, but `mlx_lm.perplexity` —
#                   the tool that compares two quantizations — imports it and
#                   dies with a bare ModuleNotFoundError otherwise. Set to 0
#                   for a conversion-only environment.
#
# Verified working: mlx-lm 0.31.3 / mlx 0.32.0 / transformers 5.15.0 /
# datasets 5.0.1 on macOS 26.5, converting and evaluating the nemotron_h
# checkpoints.
#
# Usage:
#   mlx/setup_env.sh
#   source .venv/bin/activate     # then mlx_convert.sh finds mlx_lm.convert
#
# Or without activating, by putting the venv on PATH for one command:
#   PATH="$PWD/.venv/bin:$PATH" SRC=/path/to/model mlx/mlx_convert.sh
# ---------------------------------------------------------------------------

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

VENV="${VENV:-$REPO_DIR/.venv}"
PYTHON="${PYTHON:-python3}"
MLX_LM_VERSION="${MLX_LM_VERSION:-}"
UPGRADE="${UPGRADE:-0}"
EVAL_DEPS="${EVAL_DEPS:-1}"

# ---- 0) Platform check ----------------------------------------------------
# mlx-lm installs on other platforms, but without `mlx` there is nothing to run
# on, so fail loudly here rather than at convert time.
OS="$(uname -s)"
ARCH="$(uname -m)"
echo ">> [0/3] Platform: $OS/$ARCH"
if [[ "$OS" != "Darwin" || "$ARCH" != "arm64" ]]; then
  echo "!! This path needs Apple Silicon (Darwin/arm64) — MLX runs on Metal." >&2
  echo "   On other hardware use the GGUF path (gguf/), or serve one of the" >&2
  echo "   published variants with vLLM. See the README." >&2
  exit 1
fi

# ---- 1) Create or reuse the venv ------------------------------------------
if [[ -x "$VENV/bin/python" ]]; then
  echo ">> [1/3] Reusing existing venv: $VENV"
else
  echo ">> [1/3] Creating venv: $VENV"
  "$PYTHON" -m venv "$VENV"
fi
PIP="$VENV/bin/pip"
PY="$VENV/bin/python"

# ---- 2) Install mlx-lm ----------------------------------------------------
# mlx-lm pulls mlx, mlx-metal, transformers and tokenizers as dependencies.
SPEC="mlx-lm"
if [[ -n "$MLX_LM_VERSION" ]]; then SPEC="mlx-lm==$MLX_LM_VERSION"; fi

PIP_FLAGS=()
if [[ "$UPGRADE" == "1" ]]; then PIP_FLAGS=(-U); fi

SPECS=("$SPEC")
if [[ "$EVAL_DEPS" == "1" ]]; then SPECS+=("datasets"); fi

echo ">> [2/3] Installing ${SPECS[*]}"
"$PIP" install -q -U pip
"$PIP" install -q "${PIP_FLAGS[@]+"${PIP_FLAGS[@]}"}" "${SPECS[@]}"

# ---- 3) Verify ------------------------------------------------------------
# Importing mlx_lm is not enough: the conversion goes through the console
# script mlx_lm.convert, and a Metal-less install would only fail later.
echo ">> [3/3] Verifying"
"$PY" - <<'PY'
import importlib.metadata as md
import mlx.core as mx

for pkg in ("mlx-lm", "mlx", "mlx-metal", "transformers", "tokenizers", "datasets"):
    try:
        print(f"   {pkg:<14} {md.version(pkg)}")
    except md.PackageNotFoundError:
        print(f"   {pkg:<14} <not installed>")

# Touch the Metal device so a broken GPU backend surfaces here, not mid-convert.
mx.eval(mx.ones((8, 8), dtype=mx.bfloat16) @ mx.ones((8, 8), dtype=mx.bfloat16))
print(f"   Metal device   {mx.default_device()}")
PY

CLIS="mlx_lm.convert mlx_lm.generate"
if [[ "$EVAL_DEPS" == "1" ]]; then CLIS="$CLIS mlx_lm.perplexity"; fi
for CLI in $CLIS; do
  if [[ ! -x "$VENV/bin/$CLI" ]]; then
    echo "!! $CLI missing from $VENV/bin — the install did not complete." >&2
    exit 1
  fi
done
echo "   console scripts $(echo "$CLIS" | tr ' ' ',') OK"

cat <<EOF

>> Done. Use it either way:

   source "$VENV/bin/activate"
   SRC=files/Soofi-S-FP16 mlx/mlx_convert.sh

   # or, without activating:
   PATH="$VENV/bin:\$PATH" SRC=files/Soofi-S-FP16 mlx/mlx_convert.sh

   # compare two builds (needs HF_TOKEN for the eval dataset):
   mlx_lm.perplexity --model /path/to/model-MLX-4bit --num-samples 1024 --seed 123
EOF

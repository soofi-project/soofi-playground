#!/usr/bin/env python3
"""
Rewrite non-finite floats in a converted checkpoint's JSON config so the file
stays valid strict JSON *and* stays readable by runtimes that parse it with a
plain `json.load`.

Problem: SOOFI-S is a Nemotron-H hybrid whose Mamba-2 mixer has
`time_step_limit = (0.0, inf)` — no upper clamp on the discretization step dt.
There are two ways that reaches a config file, depending on which transformers
wrote it, and both are a problem for a different consumer:

1. transformers 4.x serializes the tuple through Python's `json.dump`, which
   emits the bare literal `Infinity`:

       "time_step_limit": [
         0.0,
         Infinity
       ],

   Python's `json` reads that back fine, so mlx-lm, vLLM and transformers all
   load such a checkpoint — but it is NOT valid strict JSON. Anything with a
   stricter parser rejects it, most visibly the Hugging Face Hub if you ever
   push your own build:

       Invalid JSON: Unexpected token 'I', ..." 0.0, Infinity "... is not valid JSON

2. transformers 5.x fixed that on its own side, by tagging the value instead
   (`_encode_special_floats`, configuration_utils.py):

       "time_step_limit": [
         0.0,
         { "__float__": "Infinity" }
       ],

   That IS strict JSON, but only transformers knows to decode it back to a
   float (`_decode_special_floats`, on load). mlx-lm reads config.json with a
   plain `json.load` and hands the value straight to `mx.clip`, which dies with

       ValueError: Invalid type dict received in array initialization.

   in mlx_lm/models/ssm.py's `compute_dt` — i.e. the converted model is
   strict-JSON-clean and completely unloadable. Note this arrives via the
   *source* checkpoint: NVIDIA's own Nemotron-H configs omit `time_step_limit`
   entirely and mlx-lm then defaults it to `(0.0, inf)` itself, so only a
   checkpoint whose config was re-saved through transformers 5.x is affected.

Fix, for both forms: rewrite every non-finite float to a finite proxy. For the
dt upper bound the proxy is a large finite value (`1e38`, within float32 range
and >> any real dt ~1e-3), so `clamp(dt, 0, 1e38)` is numerically identical to
the inf bound — no behavioural change for any runtime, just a config that every
parser both accepts and understands. NaN -> 0.0.

Runs two ways:
  - standalone on the host, to patch a checkpoint that was converted before
    this step existed:
        python mlx/sanitize_config_json.py /path/to/Soofi-S-FP16-MLX-4bit
  - called by mlx_convert.sh (step 3) and imported by mlx_mixed_quant.py, so
    fresh conversions are clean.

Pure stdlib (json + math) and architecture-agnostic; idempotent — re-running on
a clean file is a no-op.
"""
import json
import math
import os
import sys

# Largest dt upper bound we emit in place of +inf. Within float32 range
# (max ~3.4e38) and orders of magnitude above any real discretization step, so
# clamping to it matches the original (0.0, inf) semantics exactly.
_FINITE = 1e38

# transformers 5.x's tagged encoding of a non-finite float: a dict whose *only*
# key is this one, mapping to one of the tag strings below. Kept in sync with
# transformers' `_FLOAT_TAG_KEY` / `_FLOAT_TAG_VALUES` (configuration_utils.py).
_FLOAT_TAG_KEY = "__float__"
_FLOAT_TAGS = {"Infinity": _FINITE, "-Infinity": -_FINITE, "NaN": 0.0}

# Config files that may carry the non-finite Mamba-2 fields.
_TARGETS = ("config.json", "generation_config.json")


def _replace_non_finite(obj, counter):
    """Recursively map +/-inf -> +/-_FINITE and NaN -> 0.0; count replacements.

    Handles both encodings: a real Python float (from a bare `Infinity`/`NaN`
    literal, which json.load accepts) and transformers 5.x's `{"__float__":
    "Infinity"}` sentinel dict.
    """
    if isinstance(obj, float):
        if math.isinf(obj):
            counter[0] += 1
            return math.copysign(_FINITE, obj)
        if math.isnan(obj):
            counter[0] += 1
            return 0.0
        return obj
    if isinstance(obj, list):
        return [_replace_non_finite(v, counter) for v in obj]
    if isinstance(obj, dict):
        # Match the tag exactly the way transformers decodes it: sole key, and
        # a string value it recognizes. Anything else is an ordinary dict.
        if set(obj) == {_FLOAT_TAG_KEY} and obj[_FLOAT_TAG_KEY] in _FLOAT_TAGS:
            counter[0] += 1
            return _FLOAT_TAGS[obj[_FLOAT_TAG_KEY]]
        return {k: _replace_non_finite(v, counter) for k, v in obj.items()}
    return obj


def sanitize_file(path):
    """Sanitize one JSON file in place. Returns the number of values rewritten."""
    if not os.path.isfile(path):
        return 0
    with open(path) as f:
        data = json.load(f)  # Python's json accepts Infinity / NaN on read
    counter = [0]
    data = _replace_non_finite(data, counter)
    if counter[0]:
        with open(path, "w") as f:
            # Match transformers' to_json_string formatting (indent=2, sorted)
            # so the only change is the sanitized values. allow_nan=False makes
            # a stray non-finite a hard error instead of re-introducing one.
            json.dump(data, f, indent=2, sort_keys=True, allow_nan=False)
            f.write("\n")
        print(f">> sanitized {counter[0]} non-finite float(s) in {path}")
    return counter[0]


def sanitize_dir(path):
    """Sanitize the known config files inside a checkpoint directory."""
    return sum(sanitize_file(os.path.join(path, name)) for name in _TARGETS)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(f"usage: {sys.argv[0]} <checkpoint-dir>")
    target = sys.argv[1]
    if not os.path.isdir(target):
        sys.exit(f"not a directory: {target}")
    n = sanitize_dir(target)
    print(f">> done; {n} value(s) rewritten in {target}")

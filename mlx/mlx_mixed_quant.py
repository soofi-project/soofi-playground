#!/usr/bin/env python3
"""
Architecture-aware mixed-precision MLX quantization for Apple Silicon.

The plain `mlx_lm.convert -q --q-bits N` path applies one bit width to every
quantizable module. This script instead assigns bit widths *per module*, so the
quantization-sensitive parts of the hybrid keep more precision than the bulk.

Why this exists: in this Nemotron-H-style hybrid the **MoE experts hold nearly
all of the parameters** (128 routed + 1 shared expert across 23 MoE layers),
while the parts that hurt most under aggressive quantization are comparatively
tiny — the 6 attention layers, the Mamba-2 `in_proj`/`out_proj` (the recurrent
SSM path, where error accumulates over the sequence), the embeddings and the
output head. Raising *those* to 8 bit while the experts stay at 4 costs little
size and buys back most of the quality. It uses the familiar quantizer
ignore-list `re:` syntax — but here a module can be moved to a *higher* bit
width instead of only being skipped.

mlx-lm exposes this only through the Python API: `convert(quant_predicate=...)`
accepts a callable, whereas the CLI's `--quant-predicate` takes just four
position-based recipes (mixed_2_6/3_4/3_6/4_6) that know nothing about the
architecture. Hence this entrypoint rather than a flag on mlx_convert.sh.

Env vars:
  SRC         source HF directory or hub id (fp16/bf16)   Default: ./model
  DST         output directory                            Default: ${SRC}-MLX-mixed
  BITS        bit width for the bulk (the MoE experts)     Default: 4
  GROUP       group size for the bulk                      Default: 64
  HIGH_BITS   bit width for the sensitive modules          Default: 8
  HIGH_GROUP  group size for the sensitive modules         Default: 64
  HIGH        comma-separated module names / `re:` patterns to quantize at
              HIGH_BITS instead of BITS.
              Default: lm_head,re:.*\\.in_proj$,re:.*\\.out_proj$,re:.*embed.*,
                       re:.*\\.(q|k|v|o)_proj$
              - `lm_head` / `re:.*embed.*`: output head and token embeddings.
              - `in_proj`/`out_proj`: the Mamba-2 mixer projections; in_proj
                packs dt/B/C/x/z for the recurrent scan, the most sensitive path.
              - `q|k|v|o_proj`: attention — only 6 layers, so cheap to keep high.
              The MoE expert projections are intentionally NOT listed: they are
              the bulk and stay at BITS.
  SKIP        comma-separated names / `re:` patterns to leave unquantized
              (full precision). Default: empty.
  LIST_MODULES  if "1", print every quantizable module path with its shape and
                the bit width it would receive, then exit without converting.
                Use this first to confirm the patterns against the checkpoint,
                before spending an hour on a 30B conversion.

Usage (on an Apple Silicon host, needs `pip install -U mlx-lm`):
  SRC=files/Soofi-S-FP16 LIST_MODULES=1 python3 mlx/mlx_mixed_quant.py
  SRC=files/Soofi-S-FP16 BITS=4 python3 mlx/mlx_mixed_quant.py
"""
import os
import re
import sys

# Pure-stdlib, architecture-agnostic; lives next to this script so a plain
# `python3 mlx/mlx_mixed_quant.py` resolves it (Python puts the script's own
# directory on sys.path). mlx_convert.sh calls the same file directly.
from sanitize_config_json import sanitize_dir

DEFAULT_HIGH = (
    "lm_head,"
    r"re:.*\.in_proj$,"
    r"re:.*\.out_proj$,"
    "re:.*embed.*,"
    r"re:.*\.(q|k|v|o)_proj$"
)


def _compile(spec):
    """Turn the comma-separated name/`re:` spec into a list of predicates.

    Same syntax as fp8_quantize.py's IGNORE: a bare name matches the *last*
    path component exactly, `re:` prefixes a regex matched against the full
    module path.
    """
    matchers = []
    for item in (s.strip() for s in spec.split(",")):
        if not item:
            continue
        if item.startswith("re:"):
            rx = re.compile(item[3:])
            matchers.append((item, lambda p, rx=rx: rx.search(p) is not None))
        else:
            matchers.append((item, lambda p, name=item: p.split(".")[-1] == name))
    return matchers


def build_predicate(bits, group, high_bits, high_group, high_spec, skip_spec, log=None):
    """Build the callable mlx-lm calls for every quantizable module.

    mlx-lm invokes the predicate as (path, module) and, in some versions, with a
    trailing config argument — accept extras so both call shapes work. Returning
    False leaves the module in full precision; a dict overrides bits/group_size.
    """
    high = _compile(high_spec)
    skip = _compile(skip_spec)

    def predicate(path, module, *_extra):
        for pattern, matches in skip:
            if matches(path):
                if log is not None:
                    log.append((path, module, "full precision", pattern))
                return False
        for pattern, matches in high:
            if matches(path):
                if log is not None:
                    log.append((path, module, f"{high_bits} bit", pattern))
                return {"bits": high_bits, "group_size": high_group}
        if log is not None:
            log.append((path, module, f"{bits} bit", "(default)"))
        return {"bits": bits, "group_size": group}

    return predicate


def main():
    src = os.environ.get("SRC", "./model")
    dst = os.environ.get("DST") or f"{src.rstrip('/')}-MLX-mixed"
    # `or` rather than a dict default: mlx_convert.sh may pass an empty GROUP
    # through (its own "let mlx-lm decide" sentinel), and int("") would raise.
    bits = int(os.environ.get("BITS") or 4)
    group = int(os.environ.get("GROUP") or 64)
    high_bits = int(os.environ.get("HIGH_BITS") or 8)
    high_group = int(os.environ.get("HIGH_GROUP") or 64)
    high_spec = os.environ.get("HIGH", DEFAULT_HIGH)
    skip_spec = os.environ.get("SKIP", "")
    list_only = os.environ.get("LIST_MODULES") == "1"

    if high_bits < bits:
        sys.exit(f"!! HIGH_BITS ({high_bits}) is below BITS ({bits}) — that inverts the intent.")

    print(f">> src={src}")
    print(f">> bulk={bits} bit (group {group})   sensitive={high_bits} bit (group {high_group})")
    print(f">> HIGH={high_spec}")
    if skip_spec:
        print(f">> SKIP={skip_spec}")

    if list_only:
        # Load the model only to enumerate what *would* be quantized. This
        # mirrors fp8_quantize.py's LIST_MODULES: verify the patterns against
        # the real checkpoint before spending an hour on a 30B conversion.
        from mlx_lm.utils import load

        model, _ = load(src)
        log = []
        predicate = build_predicate(
            bits, group, high_bits, high_group, high_spec, skip_spec, log=log
        )
        for path, module in model.named_modules():
            if hasattr(module, "to_quantized"):
                predicate(path, module)
        width = max((len(p) for p, _, _, _ in log), default=0)
        for path, module, decision, pattern in sorted(log):
            shape = getattr(getattr(module, "weight", None), "shape", "?")
            print(f"   {path:<{width}}  {str(shape):<18} -> {decision:<14} {pattern}")
        counts = {}
        for _, _, decision, _ in log:
            counts[decision] = counts.get(decision, 0) + 1
        print(f">> {len(log)} quantizable modules: " + ", ".join(
            f"{n}x {d}" for d, n in sorted(counts.items())))
        return

    from mlx_lm.convert import convert

    predicate = build_predicate(bits, group, high_bits, high_group, high_spec, skip_spec)
    print(f">> converting -> {dst}")
    convert(
        hf_path=src,
        mlx_path=dst,
        quantize=True,
        q_bits=bits,
        q_group_size=group,
        q_mode="affine",  # per-layer dicts are an affine-only feature
        quant_predicate=predicate,
    )

    # Same Infinity trap as the plain-MLX path.
    print(f">> sanitizing {dst}/config.json")
    sanitize_dir(dst)
    print(">> done.")


if __name__ == "__main__":
    main()

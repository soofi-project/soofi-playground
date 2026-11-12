#!/usr/bin/env python3
"""Rewrite a GGUF's embedded chat template so llama.cpp/Ollama can parse it.

The Soofi chat templates bake the full system prompt (with € / ü etc.) into the
template as JSON unicode escapes — `\\u20ac`, `\\u00fc`. llama.cpp's Jinja engine
(minja) does not understand `\\u` escapes in string literals and aborts loading
with: `lexer: unknown escape character \\u`. Ollama (via hf.co) hits the same
embedded template. Variants whose template has no such characters (e.g. the
Instruct prompt, which is ASCII-only) load fine — which is exactly the symptom.

Fix: replace every `\\uXXXX` sequence in `tokenizer.chat_template` with the real
UTF-8 character and write the GGUF back, so the published quants are clean and
need no `--chat-template-file` workaround at runtime.

Idempotent: if the template is absent or already free of `\\u` escapes, the file
is left untouched (exit 0). Targeted regex only — NOT codecs `unicode_escape`,
which would reinterpret the whole string as latin-1 and corrupt real multi-byte
UTF-8 already present in the template.

Usage: sanitize_chat_template.py <model.gguf>
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import sys

import gguf

KEY = "tokenizer.chat_template"
# \uXXXX -> the character with that code point; nothing else is touched.
ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})")


def read_chat_template(path: str) -> str | None:
    reader = gguf.GGUFReader(path)
    field = reader.get_field(KEY)
    if field is None:
        return None
    # gguf-py exposes .contents() on recent versions; fall back to raw parts.
    try:
        return field.contents()
    except AttributeError:
        return str(bytes(field.parts[field.data[-1]]), "utf-8")


def new_metadata_cmd() -> list[str]:
    """Build the argv prefix for gguf's metadata-rewrite tool.

    Reusing it avoids re-implementing a full GGUF rewrite (all KV types and
    tensors) by hand, which is easy to get subtly wrong. Works both in the
    container (llama.cpp checkout under /opt) and on the host (pip-installed
    `gguf` entry point), so already-built GGUFs can be patched in place too.
    """
    entry = shutil.which("gguf-new-metadata")
    if entry:
        return [entry]
    search = os.environ.get("LLAMA_CPP_DIR", "/opt/llama.cpp")
    hits = glob.glob(f"{search}/**/gguf_new_metadata.py", recursive=True)
    if hits:
        return [sys.executable, hits[0]]
    sys.exit(
        "error: need either the `gguf-new-metadata` command on PATH or "
        "gguf_new_metadata.py under $LLAMA_CPP_DIR (default /opt/llama.cpp)"
    )


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: sanitize_chat_template.py <model.gguf>")
    path = sys.argv[1]

    template = read_chat_template(path)
    if template is None:
        print(f">> no {KEY} in {path}; nothing to sanitize")
        return
    before = template.count("\\u")
    if before == 0:
        print(f">> {KEY} already clean (no \\u escapes); skipping")
        return

    cleaned = ESCAPE_RE.sub(lambda m: chr(int(m.group(1), 16)), template)
    after = cleaned.count("\\u")
    print(f">> sanitizing {KEY}: \\u escapes {before} -> {after}")

    tmp = path + ".sanitized"
    # subprocess with an argv list passes the (multi-line, quote-heavy) template
    # verbatim — no shell quoting involved.
    subprocess.run(
        [*new_metadata_cmd(), "--chat-template", cleaned, path, tmp],
        check=True,
    )
    os.replace(tmp, path)
    print(f">> wrote sanitized chat template into {path}")


if __name__ == "__main__":
    main()

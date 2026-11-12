# CPU-only – conversion & quantization do not need a GPU.
FROM python:3.12-slim

# Build tools for llama.cpp; libcurl for LLAMA_CURL=ON
RUN apt-get update && apt-get install -y --no-install-recommends \
        git build-essential cmake libcurl4-openssl-dev ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Always a fresh clone -> important for up-to-date Nemotron/Mamba support
WORKDIR /opt
RUN git clone --depth 1 https://github.com/ggml-org/llama.cpp.git

WORKDIR /opt/llama.cpp
# Build only the needed binaries (faster than the whole repo): llama-quantize
# for the conversion pipeline, llama-perplexity for the quality measurement
# (perplexity_compare.sh).
# imatrix is intentionally not used for now; if K-quant quality on the MoE
# needs improving, add the llama-imatrix target and an imatrix step — it scores
# the same kind of text corpus perplexity_compare.sh already needs.
RUN cmake -B build -DLLAMA_CURL=ON \
    && cmake --build build --config Release -j \
        --target llama-quantize llama-perplexity

# Python dependencies for the conversion script. Install CPU-only torch first
# from the PyTorch CPU index, so the requirements file does not pull the large
# CUDA torch wheel onto this CPU-only image. (If the requirements ever pin a
# specific torch version, pin the matching CPU build here too.)
# Nothing is uploaded from here: the GGUF is served locally (Ollama or the
# llama.cpp server). Downloads run on the host via the `hf` CLI.
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r requirements/requirements-convert_hf_to_gguf.txt

COPY convert_quantize.sh /usr/local/bin/cqu
COPY perplexity_compare.sh /usr/local/bin/ppl
COPY sanitize_chat_template.py /usr/local/bin/sanitize_chat_template.py
RUN chmod +x /usr/local/bin/cqu /usr/local/bin/ppl

# The container runs under an arbitrary host UID (docker run --user), which has
# no /etc/passwd entry. During conversion torch calls getpass.getuser(), which
# would fall back to pwd.getpwuid() and crash with "uid not found". getuser()
# checks USER/LOGNAME first, so a fixed name plus a world-writable HOME (for the
# torch/HF caches) keeps it working for any UID.
ENV USER=builder HOME=/tmp

WORKDIR /work
ENTRYPOINT ["/usr/local/bin/cqu"]
